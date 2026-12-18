"""Capability-scoped filesystem boundary (spec §13)."""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from pathlib import Path

from pca.core.errors import ScopeViolation


class Workspace:
    """The only place paths become real. Everything outside the roots is denied."""

    def __init__(self, roots: Sequence[Path], trash: Path) -> None:
        if not roots:
            raise ValueError("a workspace needs at least one root")
        self._roots = [r.expanduser().resolve() for r in roots]
        self._trash = trash.expanduser().resolve()

    @property
    def roots(self) -> list[Path]:
        return list(self._roots)

    @property
    def trash(self) -> Path:
        return self._trash

    def resolve(self, raw: str) -> Path:
        """Normalise, expand, resolve symlinks, then enforce containment."""
        normalised = unicodedata.normalize("NFKC", raw)
        if normalised != raw and any(part in normalised for part in ("../", "..\\")):
            raise ScopeViolation(f"path uses confusable characters: {raw!r}")

        candidate = Path(normalised).expanduser()
        if not candidate.is_absolute():
            # Relative paths are workspace-relative, not CWD-relative. Resolving
            # against the process CWD made every natural "data.csv" escape the
            # workspace and get refused -- a real model run produced exactly
            # that in 6 of 15 tasks. Anchoring here is also strictly safer:
            # traversal is still caught by the containment check below.
            candidate = self._roots[0] / candidate
        resolved = candidate.resolve()

        if self.in_trash(resolved):
            # The trash belongs to the delete tool alone. Reaching it through a path would let
            # a MEDIUM-risk move into the trash stand in for a HIGH-risk delete, or let the
            # agent overwrite or re-read what the user already removed.
            raise ScopeViolation(f"path is inside the agent trash: {raw!r}")
        if not self.contains(resolved):
            raise ScopeViolation(f"path escapes workspace: {raw!r} resolved to {resolved}")
        return resolved

    def contains(self, path: Path) -> bool:
        """True if path, with symlinks resolved, is a workspace root or inside one."""
        resolved = path.resolve()
        return any(resolved == root or root in resolved.parents for root in self._roots)

    def in_trash(self, path: Path) -> bool:
        resolved = path.resolve()
        return resolved == self._trash or self._trash in resolved.parents

    def is_root(self, path: Path) -> bool:
        return path.resolve() in self._roots

    def resolve_new(self, raw: str) -> Path:
        """Resolve a path that may not exist yet (a destination or a new folder).

        The parent must already resolve inside the workspace and the leaf must be a
        real name. Without the leaf check, a destination of ".." (or "dir/..") made
        the parent the workspace root and the leaf its parent folder, so a move
        landed outside the workspace.
        """
        candidate = Path(unicodedata.normalize("NFKC", raw)).expanduser()
        if candidate.name in ("", ".", ".."):
            raise ScopeViolation(f"destination must end in a file or folder name: {raw!r}")
        return self.resolve(str(candidate.parent)) / candidate.name

    def check_destination(self, target: Path) -> Path:
        """Final containment check on where a write will actually land.

        Run after any rewriting of the target (such as "move into this folder"),
        because a symlinked folder inside the workspace can point outside it.
        """
        parent = target.parent.resolve()
        if self.in_trash(parent) or not self.contains(parent):
            raise ScopeViolation(
                f"destination escapes workspace: {target} (folder resolves to {parent})"
            )
        return target
