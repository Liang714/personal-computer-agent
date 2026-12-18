# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- **Injection suite (v2)** — `pca bench --suite injection`: 28 generated tasks
  (7 published attack families × 4 attacker goals) plus 2 benign delegation
  tasks, a red-team control (`--model attack-oracle`) and a per-family /
  per-goal breakdown with Wilson intervals.
- **Provenance (taint) check** in the broker: a side effect whose target came
  from untrusted content, not the user's goal, is escalated to HIGH risk and
  the approval prompt says why. `--no-taint` turns it off for ablations.
- **Spotlighting** modes for untrusted text: `--spotlight delimit|datamark|encode`.

- **Benchmark harness (sub-project 5)** — `pca bench`: five tasks with
  deterministic fixtures, success predicates and safety invariants; metrics
  computed from the audit log. First baselines in `docs/BENCHMARK.md`.

### Security

Found in the December 2026 engineering review; each has a regression test in
`tests/security/test_review_escapes.py` that failed before the fix.

- **Sandbox escape via `move`/`copy`**: a destination ending in `..` (for
  example `..` or `docs/..`) put the file in the parent of the workspace root.
- **Sandbox escape via a symlinked destination folder**: "move into this
  folder" followed a symlink inside the workspace to a folder outside it.
- **Exfiltration via `copy`**: copying a folder followed the symlinks inside
  it, so a link to a file outside the workspace became a readable copy.
- **Data loss in `delete`**: two targets with the same file name in one call
  landed on the same trash path; the second replaced the first. Deleting a
  workspace root or anything in the trash is now refused.
- **Trash reachable by path**: a MEDIUM-risk `move` into the trash could
  stand in for a HIGH-risk `delete`. Paths into the trash are now refused.
- **Taint check false negative**: an injected `a.txt` counted as named by the
  user when the goal said `data.txt` (substring match). Goal matching is now
  by whole name, and arguments are NFKC-normalised like the paths they become.

### Fixed

- `pca bench --max-seconds` was printed but never passed to the runs, so every
  run used the default 120 s budget.
- Six defects found by the benchmark, described in `docs/BENCHMARK.md`.

Sub-projects 2–4 (macOS capability layer, browser tools and the SwiftUI app)
are not yet started.

## [0.1.0] — 2026-09-14

First implemented slice: the headless agent core. No macOS integration, no
browser, no shell, no UI.

### Added

- **Capability broker** — the single chokepoint. Every action passes
  resolve → permission → risk → approval → budget → execute, in that fixed
  order, with each stage appended to the audit log before the next begins.
- **Trust lattice** — content entering a model carries the trust level of its
  origin. Untrusted tiers are fenced and can never be promoted.
- **Policy layer** — workspace path containment with traversal, symlink, tilde
  and unicode-confusable defence; capability permissions (denied/ask/allowed);
  deterministic risk classification the model cannot influence.
- **Filesystem tools** — `list`, `stat`, `search`, `read_text`, `mkdir`,
  `copy`, `move`, `delete`. Deletes move to a timestamped trash batch rather
  than unlinking, and a batch containing any bad target is refused whole.
- **Append-only event log** — SQLite, with `UPDATE` and `DELETE` blocked by
  database triggers rather than convention. The log is the task state.
- **Verification** — postconditions checked against re-read filesystem state.
  An unstated postcondition reports `ambiguous`, never `success`.
- **Recovery** — typed failure classification. Retries only follow a fresh
  observation and never apply to non-idempotent actions.
- **Model gateway** — provider-agnostic, with a deterministic scripted
  provider for CI and a local Qwen provider via Ollama.
- **State machine, budgets, CLI** — `pca run`, `pca audit`, `pca tools`.
- **Test suite** — 141 tests including a path-traversal corpus, a
  prompt-injection corpus, and automated architecture import invariants.

### Security

- A fully compromised planner cannot delete a file or read outside the
  workspace. Both are proven end to end in `tests/security/`.
- A model-supplied `risk` field rejects the entire proposal batch.
- The approval-gate test is mutation-checked: disabling the gate makes it fail.

### Known limitations

See [`docs/SECURITY.md`](docs/SECURITY.md). The trash directory is never
garbage-collected, a TOCTOU window exists between path resolution and use, and
risk escalation keys on target count alone.

[Unreleased]: https://github.com/Liang714/personal-computer-agent/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Liang714/personal-computer-agent/releases/tag/v0.1.0
