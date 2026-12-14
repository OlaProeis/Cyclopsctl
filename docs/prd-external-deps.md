# PRD: Local dependency API inventory, external prerequisites, and parse hygiene

Launch this tag on the current main checkout. It depends only on modules already in the tree: `src/cyclopsctl/config.py`, `src/cyclopsctl/topics.py`, `src/cyclopsctl/prd_capabilities.py`, `src/cyclopsctl/tasks/parse_prd.py`, `src/cyclopsctl/memory_cli.py`, `src/cyclopsctl/project_setup.py`, `src/cyclopsctl/bootstrap.py`, `src/cyclopsctl/workflow_gen.py`, `src/cyclopsctl/templates/parse-prd-prompt.md`, `src/cyclopsctl/templates/workflow-ai-context.md`, and `src/cyclopsctl/templates/ai-context.md`.

## Overview

Keep Cyclopsctl **single-repo by policy**, while eliminating the three silent failure modes observed when a project depends on a local or in-house shared library/crate repo:

1. **Local dependency API inventory before coding.** Auto-detect local path dependencies (from `Cargo.toml`, `.cargo/config.toml` `[patch]`, `package.json`, `pyproject.toml`, `go.mod`) and explicit `[memory] reference_paths`, then run a bounded read-only agent to write a detailed API reference under `docs/reference/<dep>-api.md` and a concise `scope: tags` topic under `ai-context/topics/dep-<dep>-api.md`. Expose a standalone `cyclopsctl memory index-deps` command and wire automatic indexing before `parse-prd` in `init` / `bootstrap` / `run_new_tag_pipeline`.
2. **Tag-scoped reference topics and parse-time topic context.** Add optional `scope: paths | tags` frontmatter to `src/cyclopsctl/topics.py` (default `paths`, preserving existing path-only matching for normal topics) so dependency topics attach whenever a task mentions that crate or module (with `_`/`-` normalization). Pass bounded reference topic context into `render_parse_prd_prompt` so `parse-prd` sees existing APIs before generating tasks.
3. **Explicit single-repo `externalPrerequisites` and a verification/typo-resolver agent.** Teach `parse-prd` that Cyclopsctl edits one repo only and must never silently drop or work around requirements targeting a sibling/external repo. When `parse-prd` emits `externalPrerequisites`, do **not** cancel blindly: launch a separate bounded read-only verification agent to inspect the referenced dependency/path. If an item is a typo or an already-existing symbol under a different name, automatically patch the affected task `details` (and verbatim PRD typo when applicable) and continue. Only if one or more prerequisites are genuinely missing (or unverifiable) persist the prerequisite checklist to `.cyclopsctl/tasks/prerequisites/<tag>.json` and cancel the parse cleanly so the operator fixes the external repo first.
4. **Cross-task shared-primitive rule and local-dep guidance.** Add a "Shared helpers before sibling surfaces" decomposition rule and self-check item to `src/cyclopsctl/templates/parse-prd-prompt.md`, plus a local-dependency inspection rule next to the Context7 rule in `workflow-ai-context.md` and `ai-context.md`.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-external-deps.md` on a new tag.

## Problem

Observed in the PrintManager run against sibling shared crate repo `../Ferro`:

- **Silent sibling-repo drop.** `validate_normalize_path_entry` in `src/cyclopsctl/tasks/paths.py` rejects `..`, absolute paths, and drive letters, and `src/cyclopsctl/templates/parse-prd-prompt.md` requires repo-relative `paths` on every task. With no output field for out-of-repo prerequisites, `parse-prd` silently dropped all `../Ferro` requirements and the local `.cargo/config.toml` `[patch]` requirement, generating 17 app-only tasks. Implementation agents never read `prd.md`, so they never knew those requirements existed.
- **Blindness to internal/local crate APIs.** `parse-prd` runs without file tools and receives no topic context, so it cannot tell which helpers already exist in `../Ferro`. `workflow-ai-context.md` only points implementation agents at Context7 MCP (which does not index local/private crates). Agents re-implemented `rgba_to_bgra` even though `ferro_win_ui::widgets::write_rgba_to_bgra` already existed, hand-rolled `draw_fixed_tab_strip`, and silently skipped DPI scaling.
- **Path-only topic matching hides library topics.** `resolve_topics` in `src/cyclopsctl/topics.py` only checks `tags` when `task_paths` is empty (`tests/test_topics.py::test_resolve_with_paths_ignores_tag_only_match`). Because every parsed task has `paths`, a dependency topic cannot attach by crate name without either listing broad paths like `src` or adding an explicit tag-scoped mode. In addition, `_text_tokens` keeps underscores (`\w`), whereas `TOPIC_ID_PATTERN` requires hyphens, so `ferro_win_ui` never matches tag `ferro-win-ui`.
- **Cross-task copy-paste amplified by path-breach guards.** `parse-prd-prompt.md` splits UI views one screen per task without checking for shared widgets needed by multiple sibling views. Once `this_pc.rs`, `drivers.rs`, and `network.rs` are separate tasks with disjoint `paths`, `task_commit.py` blocks later tasks from extracting `toolbar_button` into a shared file, pushing agents to copy-paste it into three files.

## Goals

- Cyclopsctl stays single-repo: `tasks/paths.py`, `task_commit.py`, parallel worktrees, and git snapshots remain scoped to `project_root`.
- Local path dependencies and configured `[memory] reference_paths` are discovered deterministically from manifests and indexed into `docs/reference/<dep>-api.md` + `ai-context/topics/dep-<dep>-api.md` (with `scope: tags`, staying within `topic_max_chars`), skipped when source mtimes/hashes are unchanged unless `--force` is passed.
- Existing path-scoped topics behave identically (`test_resolve_with_paths_ignores_tag_only_match` remains unchanged). Topics with `scope: tags` match normalized task text tokens (treating `_` and `-` equivalently) even when `task_paths` is non-empty, ranked after direct path-overlap matches.
- `parse-prd` receives bounded reference-topic context (capped to keep parse prompts small) and applies a shared-primitive decomposition rule so helpers needed by 2+ sibling tasks become an earlier foundation task.
- `scan_prd_text` in `src/cyclopsctl/prd_capabilities.py` detects sibling/external repo references as an informational pre-parse signal without adding a blocking prompt.
- `parse-prd` emits a validated top-level `externalPrerequisites` array whenever in-scope PRD text requires changes in an external/sibling repo or relies on external symbols/capabilities not present in the local repo.
- Before cancelling on `externalPrerequisites`, a separate bounded read-only verification agent (`src/cyclopsctl/prereq_verify.py`) inspects each referenced path/dependency:
  - Items resolved as `resolved_existing` or `typo_fixed` automatically patch affected task `details` (and verbatim typo excerpts in the PRD when safe) and do **not** cancel the parse.
  - Items confirmed as `confirmed_missing` (or `unverified` if the verification agent fails/times out) are written to `.cyclopsctl/tasks/prerequisites/<sanitized-tag>.json`, printed cleanly to stderr, and cancel the parse via `ExternalPrerequisitesError` (rolling back any new tag state just like `ParseCancelled`), unless `--allow-external-prereqs` is explicitly passed.
- All behaviors are covered by pytest with fake agents and no live SDK calls.

## Non-goals

- Multi-repo git commits, cross-repo task `paths` containing `..`, or multi-repo parallel worktrees.
- Indexing third-party registry dependencies (`crates.io`, npm registry, PyPI); only local filesystem path dependencies and explicit `[memory] reference_paths` are indexed.
- Automatically editing code inside a sibling repository (`../Ferro`) from the current repo's `cyclopsctl` run.
- Changing default `MemoryConfig.topics_per_task` (`2`) or `MemoryConfig.topics_max_chars` (`8000`).
- Adding a second LLM pass over every task list to deduplicate tasks when no `externalPrerequisites` exist.
- Editing this repo's own `ai-context.md`, `update-handover-prompt.md`, or `.cursor/rules/` during implementation tasks (edit bundled templates under `src/cyclopsctl/templates/` only).

## Rollout safety

This phase edits `config.py`, `topics.py`, `prd_capabilities.py`, `tasks/parse_prd.py`, `memory_cli.py`, `project_setup.py`, `bootstrap.py`, `workflow_gen.py`, and bundled templates on an editable checkout.

- **A running process keeps the code it imported at startup.** No task in this phase may depend on an earlier task of this same phase being live in the running orchestrator.
- **No config schema break.** Existing `cyclopsctl.toml` files remain valid. All new `[memory]` keys (`reference_paths`, `auto_index_local_deps`, `dep_index_timeout_seconds`) are optional with safe defaults.
- **No topic regression.** Topic files without `scope:` default to `scope: paths` and behave identically to today.
- **No baseline parse breakage when `externalPrerequisites` is empty or omitted.** Existing fake-agent responses in `tests/test_parse_prd.py` and `tests/test_parse_warnings.py` that omit `externalPrerequisites` remain valid and default to `[]`.
- **Templates, not generated repo files.** Implementation tasks update `src/cyclopsctl/templates/workflow-ai-context.md`, `src/cyclopsctl/templates/ai-context.md`, `src/cyclopsctl/templates/parse-prd-prompt.md`, and new templates under `src/cyclopsctl/templates/`. Update `tests/fixtures/parse_prd_prompt_baseline.txt` only in the task that edits `parse-prd-prompt.md`.

---

## Part 1: Topic `scope: tags` and `[memory]` reference config

### Config (`src/cyclopsctl/config.py`, `cyclopsctl.toml.example`)

Add three optional keys to `MemoryConfig` and `parse_memory_config`:

- `reference_paths: tuple[str, ...] = ()` — optional list of local dependency/reference directories (relative to `project_root`, e.g. `["../Ferro"]`, or absolute paths). Validate that it is a list of non-empty strings (no empty entries); raise `ConfigError` on wrong types.
- `auto_index_local_deps: bool = True` — strict boolean (`_parse_strict_bool`). When true, `init` / `bootstrap` / `run_new_tag_pipeline` index discovered local path dependencies and `reference_paths` before running `parse-prd`.
- `dep_index_timeout_seconds: int = 300` — integer `>= 1` wall-clock timeout for one dependency-index agent run.

Document the three keys as commented entries under `[memory]` in `cyclopsctl.toml.example` without changing existing defaults (`topics_per_task = 2`, `topics_max_chars = 8000`, `topic_max_chars = 4000`).

### Topic `scope` frontmatter and tag matching (`src/cyclopsctl/topics.py`)

Extend `TopicFile` and `parse_topic_frontmatter`:

- Add `"scope"` to `_KNOWN_FRONTMATTER_KEYS`.
- Valid values for `scope`: `"paths"` (default when omitted) or `"tags"`. Any other value returns an `_error_stub` (`f"scope must be 'paths' or 'tags': {raw_scope!r}"`).
- Add `scope: str = "paths"` to `TopicFile` (keep default `"paths"` so existing callers constructing `TopicFile(...)` positionally or by keyword do not break).
- Normalize `_text_tokens(text)` for tag matching by adding a helper `_tag_match_tokens(text: str) -> set[str]` that emits lowercased tokens from `_text_tokens(text)` **plus** hyphenated variants (`token.replace("_", "-")`) and underscore/hyphen split segments (length `>= 2`). For example, `"ferro_win_ui::widgets"` produces tokens including `"ferro-win-ui"`, `"ferro"`, `"win"`, `"ui"`, and `"widgets"`, matching tags `"ferro"` or `"ferro-win-ui"`.
- Update `resolve_topics`:
  - When `task_paths` is non-empty:
    - If `topic.scope == "paths"`: unchanged — match only when `overlap_count > 0` (`paths_overlap(path, topic.paths)`).
    - If `topic.scope == "tags"`: match when `overlap_count > 0` **or** any tag in `topic.tags` is present in `_tag_match_tokens(task_text)`.
  - Ranking when `task_paths` is non-empty: sort by `(0 if overlap_count > 0 else 1, -primary_score, topic.id)` so direct path-overlap matches always rank ahead of tag-only `scope: tags` matches; for tag-only matches, `primary_score` is the count of matched tags (`>= 1`).
  - When `task_paths` is empty: unchanged fallback behavior, except `_fallback_topic_matches` and `_fallback_token_score` also use `_tag_match_tokens` so underscore crate names match hyphenated tags consistently.

---

## Part 2: Local dependency discovery and API inventory (`src/cyclopsctl/dep_index.py`, `src/cyclopsctl/memory_cli.py`)

### Manifest discovery (`src/cyclopsctl/dep_index.py`)

Create `src/cyclopsctl/dep_index.py` with a pure discovery function `discover_local_dependencies(project_root: Path, *, reference_paths: Sequence[str] = ()) -> list[LocalDependency]`:

```python
@dataclass(frozen=True)
class LocalDependency:
    slug: str                # normalized TOPIC_ID_PATTERN id, e.g. "ferro"
    name: str                # human/package name, e.g. "Ferro"
    root: Path               # resolved directory path on disk
    source: str              # "cargo-toml", "cargo-patch", "package-json", "pyproject", "go-mod", "config"
    manifest_rel: str        # repo-relative manifest path, e.g. "Cargo.toml" (or "cyclopsctl.toml" for config)
    crate_or_pkg_names: tuple[str, ...]  # known package/crate names under this dependency
```

Discovery rules (stdlib only — `tomllib` on Python 3.11+ with `tomli` fallback matching `config.py`, plus `json` and regex for `go.mod`):

1. **Cargo (`Cargo.toml` and `.cargo/config.toml`):**
   - Parse `[dependencies]`, `[dev-dependencies]`, `[build-dependencies]`, `[workspace.dependencies]`, and `[patch.*]` tables for entries with a `path = "..."` string.
   - Resolve relative paths against the manifest's directory (for `.cargo/config.toml`, resolve against `project_root` — Cargo resolves `.cargo/config.toml` paths relative to the parent of `.cargo/`).
   - Skip paths that resolve inside `project_root` itself (in-repo workspace members are already part of the repo; only external/sibling paths outside `project_root` count as external local deps, unless explicitly listed in `reference_paths`).
   - Group multiple crates under the same external git/workspace root (e.g. `../Ferro/crates/ferro-win-ui` and `../Ferro/crates/ferro-win-base` share ancestor `../Ferro` when a parent `Cargo.toml` with `[workspace]` or `.git` exists) into **one** `LocalDependency` (`slug="ferro"`, `root=<resolved ../Ferro>`, `crate_or_pkg_names=("ferro-win-ui", "ferro-win-base")`) so Cyclopsctl creates one clean topic per sibling repo rather than flooding `ai-context/topics/`.
2. **Node (`package.json`):** Parse `dependencies` and `devDependencies` for `file:...` entries resolving to existing directories outside `project_root`.
3. **Python (`pyproject.toml`):** Parse `[tool.poetry.dependencies]` / `[tool.uv.sources]` / `[project.dependencies]` local `path = "..."` entries resolving to existing directories outside `project_root`.
4. **Go (`go.mod`):** Parse `replace <mod> => <local-path>` directives whose target resolves to an existing directory outside `project_root`.
5. **Explicit config (`reference_paths`):** Each entry resolves relative to `project_root` (if not absolute). Include even if inside or outside `project_root` when it exists as a directory; log a warning and skip missing directories (missing explicit paths are also reported to the caller via `missing_paths: tuple[str, ...]`).
6. Deduplicate by resolved `root` path (merging `crate_or_pkg_names`), sort by `slug`, and slugify into `TOPIC_ID_PATTERN` (`[a-z0-9]+(?:-[a-z0-9]+)*`).

### Fingerprint / cache check (`src/cyclopsctl/dep_index.py`)

Store a small state file `.cyclopsctl/memory/dep-index.json` (version 1, written with `write_atomic`) mapping each `slug` to:

```json
{
  "version": 1,
  "dependencies": {
    "ferro": {
      "root": "G:/DEV/Ferro",
      "fingerprint": "<sha256>",
      "topicPath": "ai-context/topics/dep-ferro-api.md",
      "docPath": "docs/reference/ferro-api.md",
      "indexedAt": "2026-12-13T22:00:00Z"
    }
  }
}
```

`compute_dependency_fingerprint(dep_root: Path) -> str` computes a fast deterministic SHA-256 over the sorted relative paths, file sizes, and mtimes (or `git rev-parse HEAD` + `git status --porcelain` when it is a git repo, falling back to source-file metadata walk skipping `target/`, `node_modules/`, `.git/`, `__pycache__/`, `.venv/`). When the stored fingerprint matches AND both `topicPath` and `docPath` exist on disk, `index_local_dependencies` skips re-running the model unless `force=True`.

### Read-only inventory agent (`src/cyclopsctl/dep_index.py`, `src/cyclopsctl/templates/dep-index-prompt.md`)

Add bundled prompt `src/cyclopsctl/templates/dep-index-prompt.md` and `index_local_dependency(...)` / `index_local_dependencies(...)`:

- Spawns one local read-only agent with `cwd=dep.root`, `tools=["read", "grep", "glob", "ls"]` (matching `_AUDIT_WORKER_TOOLS` in `src/cyclopsctl/audit.py`), `setting_sources=[]`, model resolved via `resolve_analyze_model` (Composer-preferred, fast and cheap), and timeout `dep_index_timeout_seconds`.
- The agent returns **JSON only** (extracted with `extract_json_text` from `src/cyclopsctl/agent_reply.py`, one repair turn on invalid JSON):
  ```json
  {
    "summary": "One-sentence description (<= 140 chars) of what this dependency provides.",
    "tags": ["ferro", "ferro-win-ui", "ferro-win-base"],
    "topicBody": "Concise markdown bullet inventory of public modules, key types, helper functions/signatures (e.g. write_rgba_to_bgra), and notable limitations/gaps (<= 3000 chars).",
    "referenceDoc": "Full markdown API reference organized by crate/module with exact public function signatures, types, and usage notes."
  }
  ```
- Python writes both files atomically (never letting the agent write files):
  - `docs/reference/<slug>-api.md` — full `referenceDoc`.
  - `ai-context/topics/dep-<slug>-api.md` — valid topic frontmatter (`id: dep-<slug>-api`, `description: <summary>`, `paths: <manifest_rel>, docs/reference/<slug>-api.md`, `tags: <normalized tags>`, `scope: tags`) followed by `topicBody` (truncated safely if needed so total file `char_count <= topic_max_chars - 100`, plus a trailing line `Full reference: docs/reference/<slug>-api.md`).
- Calls `rewrite_topic_index_file(project_root / "ai-context.md", project_root / "ai-context" / "topics")` when `ai-context.md` exists, and updates `.cyclopsctl/memory/dep-index.json`.
- If a single dependency fails to index (timeout or agent error), log a warning and continue without aborting setup; return a `DepIndexSummary(indexed, skipped, failed, missing_paths)`.

### CLI and pipeline wiring (`src/cyclopsctl/memory_cli.py`, `src/cyclopsctl/project_setup.py`, `src/cyclopsctl/bootstrap.py`)

- Add `cyclopsctl memory index-deps [--path PATH ...] [--force] [--project-root PATH]` to `src/cyclopsctl/memory_cli.py`:
  - Uses `refuse_operator_cli`? No — `index-deps` writes only under `docs/reference/`, `ai-context/topics/`, `ai-context.md` topic index, and `.cyclopsctl/memory/dep-index.json`, and is useful between runs; still guard against active run (`refuse_operator_cli(root, command="memory index-deps")`) so it cannot race with a live run's commit baseline.
  - Combines `[memory] reference_paths`, manifest-discovered local deps, and any repeatable `--path` CLI arguments.
  - Prints a clear per-dependency status line (`indexed`, `up-to-date`, `failed`, `missing`).
- In `run_new_tag_pipeline` (`src/cyclopsctl/project_setup.py`) and `run_bootstrap` (`src/cyclopsctl/bootstrap.py`):
  - Before calling `parse_prd`, when `memory_cfg.auto_index_local_deps` is true, run `discover_local_dependencies(...)`.
  - If any local dependencies are found (and stale/unindexed), log `Indexing local dependencies: ...` and call `index_local_dependencies(...)` so both `parse-prd` and all subsequent implementation cycles immediately have the API inventory.
  - When no local dependencies exist (the common case for standalone repos), `discover_local_dependencies` returns `[]` in a few milliseconds and starts no agent.

---

## Part 3: Parse-time context, shared-primitives rule, and single-repo `externalPrerequisites`

### Pre-parse sibling-repo scan (`src/cyclopsctl/prd_capabilities.py`)

Extend `PrdCapabilityScan` with optional default-false fields (keeping existing constructor call sites backward compatible):

- `external_repo: bool = False`
- `external_repo_evidence: str = ""`

Add `_EXTERNAL_REPO_LINE_RES` matching lines outside fenced code blocks such as:
- relative parent repo paths (`\.\./[A-Za-z0-9._-]+`)
- explicit phrases (`sibling\s+(?:crate|repo|repository)`, `external\s+(?:shared\s+)?(?:crate|repo|repository)`, `\[patch\.crates-io\]`, `\.cargo/config\.toml`)

In `resolve_prd_capabilities`:
- Do **not** add an interactive y/N prompt or non-TTY block for `external_repo`.
- When `scan.external_repo` is true, emit one informational stderr note via `emit(...)`:
  `"PRD mentions an external/sibling repository (<evidence>). Cyclopsctl edits one repository at a time; out-of-repo requirements will be verified as external prerequisites during parse."`

### Parse prompt updates (`src/cyclopsctl/templates/parse-prd-prompt.md`, `src/cyclopsctl/tasks/parse_prd.py`)

1. **Inject bounded reference-topic context (`{{reference_context}}` slot):**
   - Add `build_parse_reference_context(project_root: Path, *, max_chars: int = 8000) -> str` in `src/cyclopsctl/tasks/parse_prd.py`.
   - Loads valid topics from `project_root / "ai-context" / "topics"`. Includes all valid `scope == "tags"` topic bodies (in sorted `id` order, up to `max_chars`), plus a compact list of existing path-scoped topic index lines if room remains.
   - When non-empty, renders a `## Existing Project & Dependency API Inventory` section into `{{reference_context}}` telling the parser: use existing functions/types listed here instead of creating tasks to re-implement them, and flag genuinely missing capabilities in external repos under `externalPrerequisites`.
   - When empty (no topics exist yet, including default `render_parse_prd_prompt` calls), `{{reference_context}}` collapses cleanly to empty string so baseline behavior stays minimal.

2. **Cross-task shared-primitive decomposition rule:**
   - Under `## How to split`, add item 6:
     **"Shared helpers before sibling surfaces"** — when 2 or more sibling tasks (such as separate UI screens, routes, CLI subcommands, or adapters) require the same non-trivial helper, widget/state primitive, or conversion utility that does not already exist in the repo or its dependency inventory, create one earlier foundation task owning that shared module (e.g. `src/ui/widgets.rs`) and add it to the sibling tasks' `dependencies`. Never leave multiple sibling tasks to copy-paste the same helper into separate files.
   - Under `## Before you answer — self-check`, add:
     `- No two sibling tasks re-implement the same missing helper/widget; shared primitives live in one earlier foundation task.`

3. **Single-repo policy and `externalPrerequisites` output field:**
   - Add a `## Single-repo boundary & external prerequisites` section to `parse-prd-prompt.md`:
     - Cyclopsctl edits **only** the current repository. Task `paths` must never contain `..` or target another repository.
     - **Never silently drop or work around** a PRD requirement that asks to add/modify features in a sibling or external repository (e.g. `../Ferro`), or that requires a missing API from an external/in-house library.
     - Emit a top-level `externalPrerequisites` array beside `warnings` and `tasks` (use `[]` when none). Each object has:
       - `repo` (string) — external repo path or library/crate name named in the PRD (e.g. `"../Ferro"` or `"ferro-win-ui"`).
       - `capability` (string) — concise name of the missing or referenced API/feature/file (e.g. `"ferro_win_ui::widgets::button disabled state"` or `"write_rgba_to_bgra"`).
       - `prdExcerpt` (string) — short verbatim quote from the PRD.
       - `reason` (string) — one sentence explaining why this cannot be completed inside the current repo alone.
       - `blockedTaskIds` (array of integer task ids) — tasks in `tasks` that depend on this external capability (may be `[]` only if the requirement spans the whole app).
     - Still emit the full `tasks` array so cyclopsctl can verify each prerequisite and, if any turn out to be typos or already-existing APIs, patch those tasks and proceed without re-parsing.

4. **Validation (`src/cyclopsctl/tasks/parse_prd.py`):**
   - Validate `externalPrerequisites` in `interpret_parse_response` (optional in JSON, defaulting to `[]` when absent): must be a list of dicts with non-empty strings `repo`, `capability`, `prdExcerpt`, `reason` and list of valid task id ints `blockedTaskIds`.
   - Filter `prdExcerpt` using the same `normalize_prd_text` containment check used for `warnings`? Keep a soft check: if `prdExcerpt` is non-empty string, accept it (do not silently drop an external prerequisite just because a model shortened a quote — silently dropping prerequisites would reintroduce the original PrintManager bug!).
   - Extend `ParsePrdResult` with `external_prerequisites: tuple[dict[str, Any], ...] = ()` and `resolved_prerequisites: tuple[dict[str, Any], ...] = ()`.

5. **Local-dependency rule in workflow templates (`src/cyclopsctl/templates/workflow-ai-context.md`, `src/cyclopsctl/templates/ai-context.md`):**
   - Next to the Context7 MCP bullet in both templates, add:
     `For local, workspace, or internal path dependencies not on Context7, check the attached dependency topic / docs/reference/ or inspect the dependency's public modules before writing conversion or UI helpers.`

---

## Part 4: Prerequisite verification & typo-resolver agent (`src/cyclopsctl/prereq_verify.py`)

When `parse_prd_with_cursor` receives a non-empty `externalPrerequisites` list, it **never cancels blindly**. Instead, before prompting for warnings or persisting `tasks.json`, it runs a separate bounded verification agent.

### Module & prompt (`src/cyclopsctl/prereq_verify.py`, `src/cyclopsctl/templates/prereq-verify-prompt.md`)

```python
class ExternalPrerequisitesError(ParsePrdError):
    """Confirmed missing external-repository prerequisites blocked the parse."""

    def __init__(
        self,
        message: str,
        *,
        prerequisites: tuple[VerifiedPrerequisite, ...],
        report_path: Path | None = None,
    ) -> None: ...
```

```python
@dataclass(frozen=True)
class VerifiedPrerequisite:
    repo: str
    capability: str
    prd_excerpt: str
    reason: str
    blocked_task_ids: tuple[int, ...]
    status: Literal["resolved_existing", "typo_fixed", "confirmed_missing", "unverified"]
    evidence: str               # file path / symbol / explanation found by the agent
    replacement_symbol: str | None = None
    replacement_note: str | None = None
    prd_find: str | None = None     # exact verbatim typo substring in PRD (only for safe typo fixes)
    prd_replace: str | None = None  # exact replacement substring in PRD
```

How `verify_external_prerequisites(...)` works:

1. **Resolve candidate target paths locally first (pure Python):**
   - For each prerequisite, check if `repo` matches a discovered `LocalDependency` (by slug, crate name, or relative path from `project_root`), or resolves via `(project_root / repo).resolve()`.
   - Record `resolved_path` (or `None` if the path does not exist on disk).
2. **Launch one bounded read-only verification agent:**
   - Uses `create_local_agent` with `cwd=project_root`, `tools=["read", "grep", "glob", "ls"]`, `setting_sources=[]`, model resolved via `resolve_parse_model` / `bootstrap_model_attempt_chain`, and bounded timeout (default 300s).
   - Prompt (`src/cyclopsctl/templates/prereq-verify-prompt.md`) gives the agent:
     - The `externalPrerequisites` JSON (including each item's `resolved_path` on disk, or `"NOT FOUND ON DISK"`),
     - Any discovered local dependency roots and `docs/reference/*-api.md` paths,
     - Explicit instructions to inspect the dependency's actual source files / public exports to determine **why** the parser thought each item was missing:
       - `"resolved_existing"`: the capability/helper **already exists** in the dependency (possibly under a slightly different name, e.g. `write_rgba_to_bgra` instead of `rgba_to_bgra`). Provide `replacementSymbol`, `replacementNote`, and `evidence` (`path:line` or module path).
       - `"typo_fixed"`: the PRD had a typo in a repo path, crate name, module path, or symbol name, and the real target exists. Provide `replacementSymbol`, `replacementNote`, `prdFind`, `prdReplace`, and `evidence`.
       - `"confirmed_missing"`: the external repo does not exist on disk, OR after inspecting its source, the requested feature/API genuinely does not exist and requires code changes in that external repo. Provide concrete `evidence` (files checked and what is missing).
   - Parse the agent's JSON reply with `extract_json_text` (one repair retry on invalid JSON). Every input prerequisite index must have a verdict; any omitted item or agent error/timeout produces `status="unverified"` with the error message as `evidence`.
3. **Apply automatic resolutions (`apply_prerequisite_resolutions`):**
   - For every item with `status in {"resolved_existing", "typo_fixed"}`:
     - Log a clear progress line (`Resolved external prerequisite: <capability> -> <replacement_symbol> (<evidence>)`).
     - Append a concrete note to `details` of each task in `blocked_task_ids` (e.g. `Verified dependency API: use <replacement_symbol> (<replacement_note>; see <evidence>). Do not re-implement this helper locally.`).
     - If `status == "typo_fixed"` and both `prd_find` and `prd_replace` are non-empty, `prd_find != prd_replace`, and `prd_find` appears **exactly once** in `prd_content`, apply that exact replacement to the in-memory PRD text (written safely on save using `_write_prd_preserving_newlines` + `refresh_capability_prd_hash`).
4. **Decide continue vs cancel:**
   - Collect `blocking = [p for p in verified if p.status in {"confirmed_missing", "unverified"}]`.
   - **If `blocking` is empty:** all items were typos or already-existing APIs! Continue the parse normally without cancelling or stopping.
   - **If `blocking` is non-empty:**
     - Write `.cyclopsctl/tasks/prerequisites/<sanitized-tag>.json` (using `sanitize_tag_filename` and `write_atomic`) containing `version: 1`, `tag`, `prd`, and all `verified` entries (both resolved and blocking, with their `evidence`).
     - Format a clear, actionable stderr report listing each blocking external repo, missing capability, `evidence`, blocked task IDs, and the saved JSON path.
     - If `cfg.allow_external_prereqs` is `True` (explicit CLI opt-in `--allow-external-prereqs` on `bootstrap`, `init`, and `launch`): print a warning that blocking prerequisites were explicitly allowed, keep going, and save the tasks.
     - Otherwise (default): raise `ExternalPrerequisitesError(...)`. Because `run_new_tag_pipeline` rolls back on `BaseException`, the task store and active tag stay completely clean, no half-baked queue is written, and callers exit `1` with the actionable checklist.

### CLI flag passthrough

- Add `--allow-external-prereqs` (default `False`) to `ParsePrdConfig`, `NativeTaskBackend.parse_prd`, `BootstrapConfig`, `NewTagPipelineConfig`, and the `bootstrap`, `init`, and `launch` CLI parsers.
- Add `ExternalPrerequisitesError` handling alongside `ParseCancelled` in `cli.py`, `launcher.py`, `bootstrap.py`, and `desk_setup.py` so the formatted prerequisite checklist prints cleanly once without a traceback and exits `1`.

---

## Tests

All tests use fake SDK agents / `tmp_path` fixtures and no live SDK calls:

1. **`tests/test_config.py`:** `MemoryConfig` defaults and validation for `reference_paths`, `auto_index_local_deps`, `dep_index_timeout_seconds`; `cyclopsctl.toml.example` includes the commented keys.
2. **`tests/test_topics.py`:** `scope: paths` (default) keeps `test_resolve_with_paths_ignores_tag_only_match` passing; `scope: tags` matches when `task_paths` is non-empty; `ferro_win_ui` matches tag `ferro-win-ui`; path-overlap topics outrank tag-only topics; invalid `scope` produces a topic error stub.
3. **`tests/test_dep_index.py`:**
   - `discover_local_dependencies` for `Cargo.toml` path deps, `.cargo/config.toml` `[patch]` entries, workspace grouping (`../Ferro/crates/*` -> one `ferro` dep), `package.json` `file:`, `pyproject.toml`, `go.mod` `replace`, and explicit `reference_paths` (including missing path warning).
   - `index_local_dependencies` with fake read-only agent: verifies `tools=["read", "grep", "glob", "ls"]`, `setting_sources=[]`, atomic writes to `docs/reference/<slug>-api.md` and `ai-context/topics/dep-<slug>-api.md` (valid `TopicFile` with `scope: tags` and `char_count <= topic_max_chars`), topic index rewrite, fingerprint cache skip on second run, `--force` re-index, and non-fatal single-dep error handling.
   - `cyclopsctl memory index-deps` CLI test (including active-run refusal).
4. **`tests/test_prd_capabilities.py`:** `scan_prd_text` detects `../Ferro`, `sibling crate`, and `[patch.crates-io]`, ignores fenced code blocks, and emits an informational note without prompting or blocking non-TTY runs.
5. **`tests/test_parse_prd_prompt.py` + `tests/fixtures/parse_prd_prompt_baseline.txt`:** asserts shared-primitives rule, single-repo `externalPrerequisites` schema, `{{reference_context}}` rendering (empty when no topics, populated when `scope: tags` topics exist), and local-dependency guidance in `workflow-ai-context.md` / `ai-context.md`.
6. **`tests/test_prereq_verify.py`:**
   - Fake verification agent returning `resolved_existing` (e.g. `rgba_to_bgra` -> `write_rgba_to_bgra`): patches task `details`, does **not** cancel, saves tasks cleanly.
   - Fake verification agent returning `typo_fixed` with unique `prdFind`/`prdReplace`: patches task `details` and PRD file preserving newlines, refreshes capability PRD hash, does **not** cancel.
   - Fake verification agent returning `confirmed_missing`: writes `.cyclopsctl/tasks/prerequisites/<tag>.json`, raises `ExternalPrerequisitesError`, leaves `tasks.json` unchanged (`restore_task_store_after_parse_cancel` restores prior tag).
   - Verification agent failure/timeout marks items `unverified` and cancels cleanly (no silent drop).
   - `--allow-external-prereqs` saves tasks despite `confirmed_missing` while still writing the prerequisites JSON and printing the warning.
7. **`tests/test_project_setup.py` / `tests/test_bootstrap.py`:** verifies `auto_index_local_deps` runs before `parse_prd` when a local path dep exists and is a zero-agent no-op when none exist.
