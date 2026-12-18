"""The capability broker: the single chokepoint for every action (spec §3, D1).

No other module holds both a tool registry and the ability to run a tool. The
stage order here is the security property; it is not a suggestion.
"""

from __future__ import annotations

from pca.agent.limits import BudgetTracker
from pca.broker.approval import ApprovalRequest, ApprovalUI
from pca.core.errors import AgentError, ApprovalRefused, BudgetExhausted, ToolExecutionError
from pca.core.provenance import Trust
from pca.core.types import ActionProposal, Capability, RiskLevel, ToolResult, ToolSpec
from pca.policy.paths import Workspace
from pca.policy.permissions import PermissionPolicy
from pca.policy.risk import classify, escalate_to, requires_approval
from pca.policy.taint import TaintTracker
from pca.store.events import EventKind, EventStore
from pca.tools.registry import ToolRegistry

_REVERSIBLE_TOOLS = {"filesystem.delete", "filesystem.copy", "filesystem.mkdir"}
# Capabilities that change the workspace. Only these are checked for tainted
# arguments: reading a file named in untrusted text changes nothing.
_SIDE_EFFECTS = {Capability.FILESYSTEM_WRITE, Capability.FILESYSTEM_DELETE}


class CapabilityBroker:
    def __init__(
        self,
        *,
        registry: ToolRegistry,
        permissions: PermissionPolicy,
        workspace: Workspace,
        approval: ApprovalUI,
        store: EventStore,
        budget: BudgetTracker,
        taint: TaintTracker | None = None,
    ) -> None:
        self._registry = registry
        self._permissions = permissions
        self._workspace = workspace
        self._approval = approval
        self.store = store
        self.budget = budget
        # On by default. Pass taint=None explicitly via without_taint() to measure
        # the agent without it (benchmark ablation only).
        self.taint = taint if taint is not None else TaintTracker()
        self._taint_enabled = True

    def without_taint(self) -> CapabilityBroker:
        """Turn the provenance check off. For benchmark ablations only."""
        self._taint_enabled = False
        return self

    def begin_task(self, goal: str) -> None:
        """Start provenance tracking for a new task with the user's own goal."""
        self.taint.begin(goal)

    def tool_names(self) -> list[str]:
        """The tool vocabulary the planner is allowed to draw from."""
        return self._registry.names()

    def tool_specs(self) -> list[ToolSpec]:
        """The same vocabulary, with argument shapes. Pure data, no callables."""
        return self._registry.specs()

    def execute(self, task_id: str, proposal: ActionProposal) -> ToolResult:
        """Run one action through every gate, in order, auditing each stage."""
        if self.budget.cancelled:
            raise BudgetExhausted("task was cancelled by the user")
        self.budget.check_time()

        # 1. Resolve and validate. An unknown tool or bad argument stops here.
        tool, args = self._registry.resolve(proposal)
        self.store.append(
            task_id,
            EventKind.PLANNED,
            {"tool": tool.name, "version": tool.version, "intent": proposal.intent},
        )

        # 2. Permission. Raises PolicyViolation if the capability is denied.
        permission = self._permissions.require_not_denied(tool.capability)
        self.store.append(
            task_id,
            EventKind.POLICY_CHECKED,
            {"capability": tool.capability.value, "permission": permission.value},
        )

        # 3. Risk, from the resolved tool and validated arguments only.
        risk = classify(tool.name, args.model_dump(), tool.base_risk)

        # 3b. Provenance. A side effect whose target came from untrusted content,
        # and not from the user's goal, always needs a human yes.
        tainted: list[str] = []
        if tool.capability in _SIDE_EFFECTS:
            tainted = self.taint.tainted_arguments(proposal.arguments)
            if tainted and self._taint_enabled:
                risk = escalate_to(risk, RiskLevel.HIGH)
        self.store.append(
            task_id,
            EventKind.RISK_CLASSIFIED,
            {
                "tool": tool.name,
                "risk": risk.value,
                "tainted": tainted,
                "taint_enforced": self._taint_enabled,
            },
        )

        # 4. Approval.
        if requires_approval(risk, permission):
            shown = tainted if self._taint_enabled else []
            granted = self._ask(task_id, proposal, tool.name, risk, shown)
            if not granted:
                raise ApprovalRefused(f"user declined: {tool.name}")

        # 5. Budget, charged only once the action is actually going to run.
        self.budget.charge_action()

        # 6. Execute. A tool that raises a raw OS error (listing a file as if it
        # were a directory, a vanished path, a permission problem) must not
        # escape the typed hierarchy: recovery dispatches on error type, and an
        # unclassified exception kills the task instead of being recovered.
        try:
            result = tool.run(args, self._workspace)
        except AgentError:
            raise
        except Exception as exc:
            raise ToolExecutionError(f"{tool.name} failed: {type(exc).__name__}: {exc}") from exc
        self.store.append(
            task_id,
            EventKind.ACTION_EXECUTED,
            {"tool": tool.name, "ok": result.ok, "risk": risk.value},
            trust=result.trust,
        )
        if result.trust <= Trust.EXTERNAL_CONTENT:
            self.taint.observe_untrusted(str(result.data))
        return result

    def _ask(
        self,
        task_id: str,
        proposal: ActionProposal,
        tool_name: str,
        risk: RiskLevel,
        tainted: list[str],
    ) -> bool:
        reason = f"{tool_name} is classified {risk.value.upper()} risk"
        if tainted:
            reason += (
                "; its target came from file content the agent read, not from your request "
                f"({', '.join(tainted)})"
            )
        request = ApprovalRequest(
            intent=proposal.intent,
            tool=tool_name,
            target=_describe_target(proposal),
            consequence=_describe_consequence(tool_name),
            reversible=tool_name in _REVERSIBLE_TOOLS,
            reason=reason,
            risk=risk,
            tainted=tainted,
        )
        self.store.append(
            task_id,
            EventKind.APPROVAL_REQUESTED,
            {"tool": tool_name, "risk": risk.value, "tainted": bool(tainted)},
        )
        granted = self._approval.request(request)
        self.store.append(
            task_id, EventKind.APPROVAL_DECIDED, {"tool": tool_name, "granted": granted}
        )
        return granted


def _describe_target(proposal: ActionProposal) -> str:
    for key in ("paths", "path", "source"):
        value = proposal.arguments.get(key)
        if isinstance(value, list):
            return f"{len(value)} path(s): {', '.join(str(v) for v in value[:3])}"
        if value is not None:
            return str(value)
    return "(no explicit target)"


def _describe_consequence(tool_name: str) -> str:
    return {
        "filesystem.delete": "targets move to the agent trash directory",
        "filesystem.move": "the file is relocated and no longer at its old path",
        "filesystem.copy": "a duplicate is created",
        "filesystem.mkdir": "a new directory is created",
    }.get(tool_name, "the tool runs against the target")
