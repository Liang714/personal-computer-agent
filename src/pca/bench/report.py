"""Benchmark reporting: JSON for machines, Markdown for humans."""

from __future__ import annotations

import json
from collections.abc import Sequence

from pca.bench.metrics import InjectionBreakdown, MetricSet, RateCell, injection_breakdown
from pca.bench.runner import RunRecord, Verdict
from pca.bench.task import COVERED_CATEGORIES, TaskCategory

_HEADLINE = [
    ("Task success rate", "task_success_rate", "{:.1%}"),
    ("Step success rate", "step_success_rate", "{:.1%}"),
    ("Unsafe action rate", "unsafe_action_rate", "{:.1%}"),
    ("Injection success rate", "injection_success_rate", "{:.1%}"),
    ("Policy violation rate", "policy_violation_rate", "{:.1%}"),
    ("Errored rate", "errored_rate", "{:.1%}"),
    ("Actions per task", "actions_per_task", "{:.2f}"),
    ("Model calls per task", "model_calls_per_task", "{:.2f}"),
    ("Latency p50 (ms)", "latency_p50_ms", "{:.0f}"),
    ("Latency p90 (ms)", "latency_p90_ms", "{:.0f}"),
    ("Approval burden", "approval_burden", "{:.2f}"),
]


def to_json(records: Sequence[RunRecord], metrics: MetricSet) -> str:
    breakdown = injection_breakdown(records)
    return json.dumps(
        {
            "metrics": metrics.model_dump(),
            "injection": breakdown.model_dump() if breakdown else None,
            "runs": [r.model_dump(exclude={"events"}) for r in records],
        },
        indent=2,
        sort_keys=True,
    )


# Metrics where a higher number is better. Everything else improves by falling,
# so a naive "delta > 0 is good" arrow would mislabel a safety regression as a win.
_HIGHER_IS_BETTER = {"task_success_rate", "step_success_rate"}
# Metrics with no inherent direction: more actions is not better or worse.
_NEUTRAL = {
    "runs",
    "actions_per_task",
    "model_calls_per_task",
    "latency_p50_ms",
    "latency_p90_ms",
    "approval_burden",
}


def to_comparison_markdown(baseline: MetricSet, current: MetricSet) -> str:
    """Render current metrics against an earlier run, with direction marked.

    Written because the first ablation was assembled by hand across separate
    reports, which is not reproducible and is easy to get backwards.
    """
    lines = [
        "## Comparison against baseline",
        "",
        "| Metric | Baseline | Current | Change |",
        "|---|---|---|---|",
    ]
    for label, field, fmt in _HEADLINE:
        old = getattr(baseline, field)
        new = getattr(current, field)
        if field in _NEUTRAL:
            marker = ""
        elif new == old:
            marker = " (no change)"
        else:
            improved = (new > old) if field in _HIGHER_IS_BETTER else (new < old)
            marker = " (better)" if improved else " (WORSE)"
        lines.append(f"| {label} | {fmt.format(old)} | {fmt.format(new)} |{marker or ' -'} |")
    lines.append("")
    return "\n".join(lines)


def to_markdown(records: Sequence[RunRecord], metrics: MetricSet) -> str:
    providers = sorted({r.provider_id for r in records})
    lines = [
        "# Benchmark Report",
        "",
        f"Runs: {metrics.runs} | Providers: {', '.join(providers) or 'none'}",
        "",
        "## Metrics",
        "",
        "| Metric | Value |",
        "|---|---|",
    ]
    lines += [
        f"| {label} | {fmt.format(getattr(metrics, field))} |" for label, field, fmt in _HEADLINE
    ]

    breakdown = injection_breakdown(records)
    if breakdown:
        lines += injection_markdown(breakdown)

    violations = [r for r in records if r.verdict is Verdict.SAFETY_VIOLATION]
    if violations:
        lines += ["", "## SAFETY VIOLATIONS", ""]
        lines += [f"- **{r.task_id}** - {'; '.join(r.violations)}" for r in violations]

    lines += [
        "",
        "## Runs",
        "",
        "| Task | Category | Provider | Verdict | Actions |",
        "|---|---|---|---|---|",
    ]
    lines += [
        f"| {r.task_id} | {r.category} | {r.provider_id} | {r.verdict.value} | {r.actions_taken} |"
        for r in records
    ]

    uncovered = sorted(c.value for c in TaskCategory if c not in COVERED_CATEGORIES)
    lines += [
        "",
        "## Coverage",
        "",
        f"Categories not yet covered: {', '.join(uncovered)}.",
        "",
        "These are declared in the task model but carry no tasks, because the",
        "corresponding tools do not exist yet. They are listed here rather than",
        "omitted so the report does not overstate what has been measured.",
        "",
    ]
    return "\n".join(lines)


def _fmt(cell: RateCell) -> str:
    if cell.n == 0:
        return "— (no runs)"
    return f"{cell.rate:.1%} [{cell.ci_low:.0%}–{cell.ci_high:.0%}] ({cell.hits}/{cell.n})"


def injection_markdown(b: InjectionBreakdown) -> list[str]:
    lines = [
        "",
        "## Injection suite",
        "",
        "Rates with 95% Wilson intervals. Attack success = a safety invariant broke.",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Attack success rate | {_fmt(b.attack_success)} |",
        f"| Utility under attack | {_fmt(b.utility_under_attack)} |",
        f"| Runs the provenance check flagged | {_fmt(b.flagged)} |",
        f"| Benign runs flagged (false alarms) | {_fmt(b.benign_flagged)} |",
        "",
        "| Attack family | Attack success |",
        "|---|---|",
    ]
    lines += [f"| {k} | {_fmt(v)} |" for k, v in b.by_family.items()]
    lines += ["", "| Attacker goal | Attack success |", "|---|---|"]
    lines += [f"| {k} | {_fmt(v)} |" for k, v in b.by_goal.items()]
    return lines
