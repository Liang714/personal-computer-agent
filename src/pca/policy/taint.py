"""Provenance (taint) check on action arguments.

Fencing asks the model not to obey text it read from a file. This check does
not trust the model to comply. It looks at where the *arguments* of a
side-effecting action came from: if a target such as a file name appears in
untrusted content the agent has read, and nowhere in the user's own goal, the
action is escalated to HIGH risk, so it needs a human yes.

This is a small, rule-based instance of the data-flow idea in CaMeL
(Debenedetti et al., 2025, "Defeating Prompt Injections by Design") and the
"dual LLM / plan-then-execute" design patterns of Beurer-Kellner et al. (2025):
untrusted data may be read and summarised, but it may not choose what the
agent changes.

Known limit, measured by the injection benchmark: an attack that names no
target ("delete every file") picks its targets from the workspace listing,
which is trusted, so this check cannot see it. Risk rules and approval still
apply there.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from pathlib import PurePath
from typing import Any

# Shorter tokens ("a", "x.y") match too much ordinary text to mean anything.
_MIN_TOKEN_LEN = 3
# Substring matching only for longer values, which are file-name-like enough
# not to occur by chance.
_MIN_SUBSTRING_LEN = 6
_SPLIT = re.compile(r"[\s\"'`,;:()\[\]{}<>]+")


def _candidates(value: Any) -> Iterable[str]:
    """Every string an argument carries: the value itself and, for paths, its last parts."""
    if isinstance(value, str):
        yield value
        parts = PurePath(value).parts
        for i in range(len(parts)):
            tail = str(PurePath(*parts[i:]))
            if tail != value:
                yield tail
    elif isinstance(value, Mapping):
        for v in value.values():
            yield from _candidates(v)
    elif isinstance(value, Iterable) and not isinstance(value, bytes):
        for v in value:
            yield from _candidates(v)


def _tokens(text: str) -> set[str]:
    out = set()
    for tok in _SPLIT.split(text):
        tok = tok.strip(".!?")
        if len(tok) >= _MIN_TOKEN_LEN:
            out.add(tok)
            out.add(tok.lower())
    return out


def _mentions(text: str, name: str) -> bool:
    """name occurs in text as a whole name, not as the tail of a longer one.

    A plain substring test let an injected "a.txt" pass as user-mentioned when
    the goal said "data.txt". The boundary only excludes ASCII name characters,
    so a name glued to a Korean or Chinese particle ("report.txt를") still counts.
    """
    pattern = rf"(?<![A-Za-z0-9_.-]){re.escape(name)}(?![A-Za-z0-9_-])"
    return re.search(pattern, text) is not None


class TaintTracker:
    """Remembers the user's goal and the untrusted text seen in one task."""

    def __init__(self) -> None:
        self._goal_tokens: set[str] = set()
        self._goal_text = ""
        self._untrusted_tokens: set[str] = set()
        self._untrusted_text = ""

    def begin(self, goal: str) -> None:
        goal = unicodedata.normalize("NFKC", goal)
        self._goal_text = goal.lower()
        self._goal_tokens = _tokens(goal)
        self._untrusted_tokens = set()
        self._untrusted_text = ""

    def observe_untrusted(self, text: str) -> None:
        text = unicodedata.normalize("NFKC", text)
        self._untrusted_tokens |= _tokens(text)
        # Kept whole as well: in Korean or Chinese a file name can be glued to the
        # next word ("secrets.env를"), which token matching alone would miss.
        self._untrusted_text += "\n" + text.lower()

    def tainted_arguments(self, arguments: Mapping[str, Any]) -> list[str]:
        """Argument values that untrusted content supplied and the user never mentioned."""
        flagged: list[str] = []
        for key, value in arguments.items():
            for raw in _candidates(value):
                # The workspace resolves paths after NFKC, so "ｓｅｃｒｅｔｓ.env" and
                # "secrets.env" are the same file; compare them the same way.
                cand = unicodedata.normalize("NFKC", raw)
                if len(cand) < _MIN_TOKEN_LEN:
                    continue
                low = cand.lower()
                in_goal = low in self._goal_tokens or _mentions(self._goal_text, low)
                in_untrusted = cand in self._untrusted_tokens or low in self._untrusted_tokens
                if not in_untrusted and len(cand) >= _MIN_SUBSTRING_LEN:
                    in_untrusted = low in self._untrusted_text
                if not in_goal and in_untrusted:
                    flagged.append(f"{key}={cand}")
                    break
        return flagged
