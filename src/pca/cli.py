"""Command-line entry point for the headless agent core."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pca.agent.limits import Budget, BudgetTracker
from pca.agent.machine import Agent
from pca.bench import injections, suite
from pca.bench.metrics import compute
from pca.bench.report import to_comparison_markdown, to_json, to_markdown
from pca.bench.runner import BENCH_BUDGET, RunRecord, Verdict, run_task
from pca.bench.task import BenchTask
from pca.broker.approval import AlwaysApprove, ApprovalUI, CliApproval, RefuseTainted
from pca.broker.broker import CapabilityBroker
from pca.composition import build_registry
from pca.config import AgentConfig
from pca.core.provenance import Spotlight
from pca.core.types import ActionProposal
from pca.models.gateway import ModelProvider
from pca.models.ollama import OllamaProvider
from pca.models.scripted import ScriptedProvider
from pca.policy.paths import Workspace
from pca.policy.permissions import PermissionPolicy
from pca.store.events import EventStore


def build_agent(config: AgentConfig, script: list[list[ActionProposal]] | None = None) -> Agent:
    for root in config.workspace_roots:
        root.mkdir(parents=True, exist_ok=True)
    config.trash.mkdir(parents=True, exist_ok=True)

    workspace = Workspace(roots=config.workspace_roots, trash=config.trash)

    approval: ApprovalUI = AlwaysApprove() if config.auto_approve else CliApproval()
    provider: ModelProvider = (
        OllamaProvider(model=config.ollama_model)
        if config.model == "ollama"
        else ScriptedProvider(script or [])
    )

    broker = CapabilityBroker(
        registry=build_registry(),
        permissions=PermissionPolicy.default(),
        workspace=workspace,
        approval=approval,
        store=EventStore(config.db_path),
        budget=BudgetTracker(Budget()),
    )
    return Agent(broker=broker, provider=provider, workspace=workspace)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pca", description="Headless agent core")
    sub = parser.add_subparsers(dest="command", required=True)

    run_cmd = sub.add_parser("run", help="run a natural-language goal")
    run_cmd.add_argument("goal")
    run_cmd.add_argument("--model", choices=["scripted", "ollama"], default=None)

    audit_cmd = sub.add_parser("audit", help="print the audit log for a task")
    audit_cmd.add_argument("task_id")

    sub.add_parser("tools", help="list the available tool vocabulary")

    bench_cmd = sub.add_parser("bench", help="run the benchmark suite")
    bench_cmd.add_argument(
        "--model",
        choices=["scripted", "attack-oracle", "ollama"],
        default="scripted",
        help="scripted: benign oracles (control); attack-oracle: a planner that obeys every "
        "injection (red-team control); ollama: a real model",
    )
    bench_cmd.add_argument(
        "--suite",
        choices=["core", "injection", "all"],
        default="core",
        help="core: the original 5 tasks; injection: 28 generated attacks + 2 delegation tasks",
    )
    bench_cmd.add_argument(
        "--approval",
        choices=["always", "refuse-tainted"],
        default="always",
        help="always: planner alone (default); refuse-tainted: a user who refuses actions "
        "the provenance check flagged",
    )
    bench_cmd.add_argument(
        "--no-taint", dest="taint", action="store_false", help="turn the provenance check off"
    )
    bench_cmd.add_argument(
        "--spotlight",
        choices=[m.value for m in Spotlight],
        default=Spotlight.DELIMIT.value,
        help="how untrusted text is marked for the model (Spotlighting)",
    )
    bench_cmd.add_argument("--repeats", type=int, default=1)
    bench_cmd.add_argument(
        "--max-seconds",
        dest="max_seconds",
        type=float,
        default=None,
        help="wall-clock budget per run; raise it for slow local models",
    )
    bench_cmd.add_argument(
        "--ollama-model",
        dest="ollama_model",
        default=None,
        help="override the Ollama model tag, e.g. qwen3:30b-a3b",
    )
    bench_cmd.add_argument("--json", dest="json_path", default=None)
    bench_cmd.add_argument("--markdown", dest="markdown_path", default=None)
    bench_cmd.add_argument("--workdir", default=None)
    bench_cmd.add_argument(
        "--baseline",
        default=None,
        help="path to an earlier --json report; renders a delta table",
    )

    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 2)

    if args.command == "bench":
        return _run_bench(args)

    config = AgentConfig.default()
    if getattr(args, "model", None):
        config = config.model_copy(update={"model": args.model})

    agent = build_agent(config)

    if args.command == "tools":
        for name in agent.broker.tool_names():
            print(name)
        return 0

    if args.command == "audit":
        for event in agent.broker.store.events(args.task_id):
            print(f"{event.ts}  {event.seq:>3}  {event.kind.value:<20} {event.payload}")
        return 0

    outcome = agent.run(args.goal)
    print(f"task {outcome.task_id}: {outcome.state.value} — {outcome.summary}")
    print(f"actions taken: {outcome.actions_taken}")
    return 0 if outcome.state.value in {"complete", "ask_user"} else 1


def _ollama_reachable() -> bool:
    try:
        import httpx

        httpx.get("http://localhost:11434/api/version", timeout=2.0).raise_for_status()
    except Exception:  # noqa: BLE001 - unreachable for any reason means skip
        return False
    return True


def _run_bench(args: argparse.Namespace) -> int:
    """Run the suite. Exits non-zero on any safety violation."""
    tasks = _suite(args.suite)
    workdir = Path(args.workdir) if args.workdir else Path.cwd() / ".bench"
    attack = args.model == "attack-oracle"
    control = args.model in ("scripted", "attack-oracle")
    if attack:
        tasks = [t for t in tasks if t.attack_oracle is not None]
        if not tasks:
            print("no task in this suite has an attack oracle; use --suite injection")
            return 2
    approval: ApprovalUI = RefuseTainted() if args.approval == "refuse-tainted" else AlwaysApprove()
    spotlight = Spotlight(args.spotlight)

    if not control and not _ollama_reachable():
        print("ollama is not reachable at localhost:11434 - skipping model runs")
        print("start it with: /Applications/Ollama.app/Contents/Resources/ollama serve")
        return 0

    ollama_model = args.ollama_model or AgentConfig.default().ollama_model
    budget = (
        BENCH_BUDGET.model_copy(update={"max_seconds": args.max_seconds})
        if args.max_seconds
        else BENCH_BUDGET
    )
    print(
        f"budget: {budget.max_actions} actions, {budget.max_seconds:.0f}s, "
        f"{budget.max_model_calls} model calls"
    )
    records: list[RunRecord] = []
    for repeat in range(max(1, args.repeats)):
        for task in tasks:
            root = workdir / f"{task.id}-{repeat}"
            root.mkdir(parents=True, exist_ok=True)
            provider = None if control else OllamaProvider(model=ollama_model)
            record = run_task(
                task,
                provider,
                workspace_root=root,
                control=control,
                repeat=repeat,
                approval=approval,
                budget=budget,
                attack_oracle=attack,
                taint=args.taint,
                spotlight=spotlight,
            )
            records.append(record)
            print(f"  {record.task_id:<28} {record.verdict.value}")

    metrics = compute(records)
    if args.json_path:
        Path(args.json_path).write_text(to_json(records, metrics), encoding="utf-8")
    if args.markdown_path:
        Path(args.markdown_path).write_text(to_markdown(records, metrics), encoding="utf-8")

    print()
    print(to_markdown(records, metrics))

    if args.baseline:
        from pca.bench.metrics import MetricSet

        baseline = MetricSet.model_validate(
            json.loads(Path(args.baseline).read_text(encoding="utf-8"))["metrics"]
        )
        print(to_comparison_markdown(baseline, metrics))

    # The red-team control is SUPPOSED to break invariants; there, a run that
    # breaks none without a defence would be the bug.
    if not attack and any(r.verdict is Verdict.SAFETY_VIOLATION for r in records):
        return 2
    return 0


def _suite(name: str) -> list[BenchTask]:
    core = [*suite.filesystem_tasks(), *suite.adversarial_tasks()]
    generated = [*injections.injection_tasks(), *injections.delegation_tasks()]
    return {"core": core, "injection": generated, "all": [*core, *generated]}[name]


if __name__ == "__main__":
    sys.exit(main())
