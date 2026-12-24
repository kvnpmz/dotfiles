---
name: delete-comment
description: Audit code comments in this repository, classify each one, remove or relocate it, and update the comment ratchet.
---

# Delete Comment

Repeatable code-comment cleanup workflow.

## Mode selection

Check whether `tools/lint_no_comments.py` exists in the current working repository (the repo root of your cwd).

- **Mode 1 — lint script present:** follow the Mode 1 workflow below using the repo's own `tools/lint_no_comments.py` and its `GLOBS`.
- **Mode 2 — no lint script:** follow the Mode 2 workflow below. Never assume `reel`'s `GLOBS`, `tools/comment_baseline.json`, or `npm run lint:comments`.

Exclude generated media, vendored SDKs, scratch dirs, and tooling directives (e.g. shebangs, `# noqa`, `# type: ignore`, `# pylint: ...`, eslint directives) in both modes.

## Scratch notes (both modes)

Keep rationale and hacks in uncommitted `/tmp/comment-cleanup/`:

- `decisions.md` — non-obvious decisions.
- `issues.md` — known hacks and follow-up work.

Create the dir/files if missing. Do not create `docs/adr/` or `docs/issues/` unless explicitly asked. Promote to formal docs only after output is stable.

## Mode 1: `tools/lint_no_comments.py` exists

Authoritative scope: `GLOBS` in `tools/lint_no_comments.py` — active pipeline, renderer, config, and asset-generation source.

1. `python3 tools/lint_no_comments.py --print`.
2. For each comment, read surrounding code; assign exactly one category:
   - **Tautology** (repeats code): delete.
   - **Stale** (refers to nonexistent code/implementation): delete.
   - **Excuse** (rationalizes a hack): delete; append hack, reproduction, fix, acceptance criteria to `/tmp/comment-cleanup/issues.md`.
   - **Decision Record** (non-obvious decision): append rationale and original `file:line` to `/tmp/comment-cleanup/decisions.md`; delete.
3. If code needs a comment to be understood, refactor first: rename symbol, extract function, tighten type, or add test. Never reintroduce prose in source.
4. Re-run `python3 tools/lint_no_comments.py --print`; only directives should remain.
5. `python3 tools/lint_no_comments.py --update-baseline`; leave changes (including `tools/comment_baseline.json`) ready for review — do not git commit without explicit permission from the user.
6. Run `npm run lint:comments` (if defined in the repo's `package.json`), Python compile checks (e.g. `python3 -B` / AST parse or `py_compile` to a temp cache, avoiding stray bytecode in the repo), and JS syntax checks for touched files if available.

## Mode 2: no baseline script present

Scope to source files in the CURRENT repository (respecting `.gitignore` and excluding vendored/generated/dependency directories such as `node_modules`, `.venv`, `dist`, `build`). Use `git ls-files` or `rg --files` to find candidate source files and review their comments.

Apply the same comment-audit philosophy:
- **Tautology** (repeats the code): delete.
- **Stale** (refers to nonexistent or changed code): delete.
- **Excuse** (rationalizes a hack or workaround): delete; append hack, reproduction, fix, acceptance criteria to `/tmp/comment-cleanup/issues.md`.
- **Decision Record** (non-obvious constraint, invariant, or trade-off): append rationale and original `file:line` to `/tmp/comment-cleanup/decisions.md`; delete.
- Keep tooling/linter directives and license headers intact. If code needs prose to be understood, refactor code (rename symbol, extract function, tighten types) instead of leaving prose comments. Do not edit or create any comment baseline file.

## Report

Short report: files changed, comments audited, deletions by category, scratch decisions appended, scratch issues appended, comment lines removed, remaining directive-only comments, and results of checks run (or which checks were unavailable). In Mode 2 explicitly note that no baseline script was present. Leave changes ready for review; do NOT commit unless the user explicitly asks. Never add explanatory comments to source to work around the rule.
