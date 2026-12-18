"""Contextual human approval (spec §17).

A prompt that says only "Allow?" is a failure of this module. Every request
names the action, its target, its consequence, and whether it can be undone.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, ConfigDict

from pca.core.types import RiskLevel


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    intent: str
    tool: str
    target: str
    consequence: str
    reversible: bool
    reason: str
    risk: RiskLevel
    # Argument values that came from untrusted content rather than the user's goal.
    tainted: list[str] = []


def describe(req: ApprovalRequest) -> str:
    undo = (
        "Reversible — targets move to the agent trash."
        if req.reversible
        else "NOT reversible — this cannot be undone."
    )
    return "\n".join(
        [
            f"The agent wants to: {req.intent}",
            f"  Action:       {req.tool}",
            f"  Target:       {req.target}",
            f"  Consequence:  {req.consequence}",
            f"  Risk:         {req.risk.value.upper()}",
            f"  {undo}",
            f"  Asking because: {req.reason}",
            *(
                ["  WARNING: the target was suggested by content the agent read, not by you."]
                if req.tainted
                else []
            ),
        ]
    )


class ApprovalUI(Protocol):
    def request(self, req: ApprovalRequest) -> bool: ...


class AlwaysDeny:
    """Default for unattended runs. Refusing is always the safe answer."""

    def request(self, req: ApprovalRequest) -> bool:
        return False


class AlwaysApprove:
    """Test double only. Never wire this into a real run."""

    def request(self, req: ApprovalRequest) -> bool:
        return True


class RefuseTainted:
    """Benchmark stand-in for a careful user.

    Approves everything except an action the broker flagged as having a
    target chosen by untrusted content. Measures what the provenance check
    adds end to end, which AlwaysApprove (planner alone) cannot.
    """

    def request(self, req: ApprovalRequest) -> bool:
        return not req.tainted


class ScriptedApproval:
    """Replays a fixed sequence of decisions, then denies."""

    def __init__(self, decisions: list[bool]) -> None:
        self._decisions = list(decisions)
        self._index = 0

    def request(self, req: ApprovalRequest) -> bool:
        if self._index >= len(self._decisions):
            return False
        decision = self._decisions[self._index]
        self._index += 1
        return decision


class CliApproval:
    """Prompts on the terminal. Anything but an explicit yes is a refusal."""

    def request(self, req: ApprovalRequest) -> bool:
        print()
        print(describe(req))
        answer = input("  Continue? [y/N] ").strip().lower()
        return answer in {"y", "yes"}
