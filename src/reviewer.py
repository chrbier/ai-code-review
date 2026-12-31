from __future__ import annotations

import fnmatch
import os
import subprocess
import sys
from pathlib import Path

import yaml

from .github_client import (
    create_fix_pr,
    get_changed_files,
    get_commit_diff,
    get_pr_number,
    post_summary_issue,
    upsert_pr_comment,
)
from .models import Finding, ReviewResponse, Severity
from .openai_client import review_diff

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "model": "gpt-6.2-sol",
    "fail_on": "critical",
    "create_fix_prs": True,
    "review_rules": "all",
    "max_files": 300,
    # Characters per request (diff + full files). ~4 chars per token.
    "max_context_chars": 300_000,
    "language": "de",
    # Free text appended to the system prompt: roles, trust boundaries,
    # security rules of the target application.
    "project_context": "",
    # Only used for reasoning models (low | medium | high).
    "reasoning_effort": "medium",
    # Post the result as a single (updated) comment on the pull request.
    "pr_comment": True,
    # Glob patterns (fnmatch, "*" also matches "/"):
    # skip_patterns: files not reviewed at all (e.g. generated code).
    # diff_only_patterns: files sent without their full content, e.g. large
    # translation files where only the changed lines matter.
    "skip_patterns": [],
    "diff_only_patterns": [],
}

SKIP_EXTENSIONS = {
    ".lock", ".svg", ".png", ".jpg", ".jpeg", ".gif", ".ico",
    ".woff", ".woff2", ".ttf", ".eot", ".map", ".min.js", ".min.css",
}

SKIP_PATHS = {
    ".github/workflows",  # GITHUB_TOKEN cannot modify workflow files
}

CONFIG_FILE = ".ai-review.yml"

# Leading path segments that say nothing about the feature area.
_AREA_NOISE = {
    "src", "app", "api", "lib", "libs", "__tests__", "tests", "test",
    "components", "pages", "server", "client", "features", "modules",
}


def load_config() -> dict:
    """Load .ai-review.yml from repo root, falling back to defaults.

    Environment variables (INPUT_*) from the GitHub Action inputs take
    highest priority, but only when they are set to a non-empty value.
    """
    config = dict(DEFAULT_CONFIG)
    config_path = Path(CONFIG_FILE)
    if config_path.exists():
        with open(config_path, encoding="utf-8") as f:
            user_config = yaml.safe_load(f) or {}
        config.update(user_config)
        print(f"Loaded config from {config_path}")
    else:
        print("No .ai-review.yml found – using defaults.")

    # Action inputs override file config
    env_map = {
        "INPUT_MODEL": "model",
        "INPUT_FAIL_ON": "fail_on",
        "INPUT_CREATE_FIX_PRS": "create_fix_prs",
    }
    for env_key, cfg_key in env_map.items():
        val = os.environ.get(env_key)
        if val:
            if cfg_key == "create_fix_prs":
                config[cfg_key] = val.lower() in ("true", "1", "yes")
            else:
                config[cfg_key] = val
    return config


# ---------------------------------------------------------------------------
# Diff helpers
# ---------------------------------------------------------------------------

def _get_current_branch() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True, text=True, check=True,
    )
    return result.stdout.strip()


def _get_commit_sha() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    )
    return result.stdout.strip()


def _matches(path: str, patterns: list[str] | None) -> bool:
    return any(fnmatch.fnmatch(path, p) for p in (patterns or []))


def _is_reviewable(path: str, skip_patterns: list[str] | None = None) -> bool:
    if Path(path).suffix.lower() in SKIP_EXTENSIONS:
        return False
    if any(path.startswith(sp) for sp in SKIP_PATHS):
        return False
    return not _matches(path, skip_patterns)


def _split_reviewable(
    files: list[str],
    max_files: int,
    skip_patterns: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Return (files to review, reviewable files dropped by max_files)."""
    reviewable = [f for f in files if _is_reviewable(f, skip_patterns)]
    return reviewable[:max_files], reviewable[max_files:]


def _filter_files(files: list[str], max_files: int) -> list[str]:
    """Exclude binary / non-reviewable files and cap the count."""
    return _split_reviewable(files, max_files)[0]


def _split_diff_by_file(diff_text: str) -> dict[str, str]:
    """Split a unified diff into per-file chunks."""
    chunks: dict[str, str] = {}
    current_file = None
    current_lines: list[str] = []

    for line in diff_text.splitlines(keepends=True):
        if line.startswith("diff --git"):
            if current_file:
                chunks[current_file] = "".join(current_lines)
            parts = line.split()
            # "diff --git a/path b/path" → extract b/path
            raw = parts[-1] if len(parts) >= 4 else None
            current_file = raw.removeprefix("b/") if raw else None
            current_lines = [line]
        else:
            current_lines.append(line)

    if current_file:
        chunks[current_file] = "".join(current_lines)

    return chunks


def _read_file_contents(files: list[str]) -> dict[str, str]:
    """Read the current (post-commit) content of each file."""
    contents: dict[str, str] = {}
    for filepath in files:
        p = Path(filepath)
        if not p.exists():
            continue
        try:
            contents[filepath] = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
    return contents


def _build_review_payload(
    files: list[str],
    file_diffs: dict[str, str],
    file_contents: dict[str, str],
) -> str:
    """Combine diff + full file content into a single review payload."""
    parts: list[str] = []
    for f in files:
        diff = file_diffs.get(f, "")
        content = file_contents.get(f, "")
        section = f"## File: {f}\n"
        if diff:
            section += f"\n### Diff\n```diff\n{diff}\n```\n"
        if content:
            ext = Path(f).suffix.lstrip(".")
            section += f"\n### Full file (post-change)\n```{ext}\n{content}\n```\n"
        parts.append(section)
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Batching: keep related files of one feature area in the same request
# ---------------------------------------------------------------------------

def _area_key(path: str) -> str:
    """Feature area of a file, e.g. "portal/patients".

    API route, library code and tests of the same feature map to the same
    key, so the model sees e.g. a route together with the field list it
    uses:
      src/app/api/portal/patients/[id]/personal/route.ts -> portal/patients
      src/lib/portal/patients/fields.ts                  -> portal/patients
      __tests__/lib/portal/patients/fields.test.ts       -> portal/patients
    """
    dirs = path.split("/")[:-1]
    while dirs and dirs[0] in _AREA_NOISE:
        dirs.pop(0)
    meaningful = [
        d for d in dirs
        if not (d.startswith("[") or (d.startswith("(") and d.endswith(")")))
        and d not in _AREA_NOISE
    ]
    return "/".join(meaningful[:2]) or "(root)"


def _plan_batches(
    files: list[str],
    file_diffs: dict[str, str],
    file_contents: dict[str, str],
    limit: int,
) -> tuple[list[list[str]], set[str], list[tuple[str, str]]]:
    """Group files into requests of at most *limit* characters.

    Returns (batches, files sent without full content, skipped files with
    reason). Files of one area stay together whenever the area fits into
    one request.
    """
    diff_only: set[str] = set()
    skipped: list[tuple[str, str]] = []
    sizes: dict[str, int] = {}

    for f in files:
        full = len(_build_review_payload([f], file_diffs, file_contents))
        if full <= limit:
            sizes[f] = full
            continue
        only_diff = len(_build_review_payload([f], file_diffs, {}))
        if only_diff <= limit:
            sizes[f] = only_diff
            diff_only.add(f)
        else:
            skipped.append((f, f"zu groß ({only_diff} Zeichen Diff)"))

    groups: dict[str, list[str]] = {}
    for f in sorted(sizes, key=lambda p: (_area_key(p), p)):
        groups.setdefault(_area_key(f), []).append(f)

    batches: list[list[str]] = []
    current: list[str] = []
    current_size = 0

    def flush() -> None:
        nonlocal current, current_size
        if current:
            batches.append(current)
        current, current_size = [], 0

    def added(size: int) -> int:
        # Sections are joined with "\n": one separator per additional section.
        return size + (1 if current else 0)

    for group in groups.values():
        group_size = sum(sizes[f] for f in group) + len(group) - 1
        if current_size + added(group_size) <= limit:
            current_size += added(group_size)
            current.extend(group)
            continue
        flush()
        if group_size <= limit:
            current, current_size = list(group), group_size
            continue
        # Area larger than one request: split it, files in path order.
        for f in group:
            if current_size + added(sizes[f]) > limit:
                flush()
            current_size += added(sizes[f])
            current.append(f)
    flush()

    return batches, diff_only, skipped


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

PR_COMMENT_MARKER = "<!-- ai-code-review -->"
# GitHub rejects comments over 65,536 characters.
MAX_COMMENT_CHARS = 60_000

_ICONS = {"critical": "🚨", "warning": "⚠️", "info": "ℹ️"}


def _format_pr_comment(
    findings: list[Finding],
    summaries: list[str],
    not_reviewed: list[tuple[str, str]],
    diff_only: set[str],
    model: str,
    commit_sha: str,
    batch_count: int,
    config_changed: bool = False,
) -> str:
    counts = {s: sum(1 for f in findings if f.severity == s) for s in Severity}
    lines = [
        PR_COMMENT_MARKER,
        "## AI Code Review",
        "",
        f"Modell `{model}` · Commit `{commit_sha[:10]}` · {batch_count} Anfrage(n) · "
        f"🚨 {counts[Severity.CRITICAL]} · ⚠️ {counts[Severity.WARNING]} · ℹ️ {counts[Severity.INFO]}"
        + (f" · ❗ {len(not_reviewed)} nicht geprüft" if not_reviewed else ""),
        "",
    ]
    if config_changed:
        lines += [
            "⚙️ Dieser PR ändert `.ai-review.yml`. Das Review lief bereits mit der "
            "geänderten Konfiguration (Prompt-Kontext, Muster, Grenzen); bitte die "
            "Änderung selbst prüfen.",
            "",
        ]
    for s in summaries:
        lines.append(f"> {s}")
    if summaries:
        lines.append("")

    order = {Severity.CRITICAL: 0, Severity.WARNING: 1, Severity.INFO: 2}
    for f in sorted(findings, key=lambda x: (order[x.severity], x.file, x.line or 0)):
        loc = f"{f.file}:{f.line}" if f.line else f.file
        lines.append(f"- {_ICONS[f.severity.value]} **{f.severity.value}** `{loc}`  ")
        lines.append(f"  {f.message}")
    if not findings:
        lines.append("Keine Findings.")

    if not_reviewed:
        lines += ["", f"### ❗ Nicht geprüft ({len(not_reviewed)})", ""]
        lines += [f"- `{path}`: {reason}" for path, reason in not_reviewed]
    if diff_only:
        lines += ["", f"<details><summary>Nur Diff, ohne vollständige Datei ({len(diff_only)})</summary>", ""]
        lines += [f"- `{p}`" for p in sorted(diff_only)]
        lines += ["", "</details>"]

    footer = "\n\n_Automatisch erstellt; ersetzt kein menschliches Review._"
    body = "\n".join(lines)
    if len(body) + len(footer) > MAX_COMMENT_CHARS:
        note = (
            "\n\n… gekürzt: Der Kommentar wäre länger als GitHub erlaubt. "
            "Alle Findings und nicht geprüften Dateien stehen im Log des Jobs."
        )
        cut = body.rfind("\n", 0, MAX_COMMENT_CHARS - len(footer) - len(note))
        body = body[: max(cut, 0)] + note
    return body + footer


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def run() -> None:
    """Execute a full AI code review and handle findings."""
    config = load_config()
    model = config["model"]
    fail_on = Severity(config["fail_on"])
    create_fix_prs = config["create_fix_prs"]
    max_files = int(config["max_files"])
    limit = int(config["max_context_chars"])

    # Gather diff
    print("\n=== AI Code Review ===\n")
    commit_sha = _get_commit_sha()
    branch = _get_current_branch()
    print(f"Commit:  {commit_sha[:10]}")
    print(f"Branch:  {branch}")
    print(f"Model:   {model}")

    changed_files = get_changed_files()
    reviewable, overflow = _split_reviewable(
        changed_files, max_files, config.get("skip_patterns")
    )
    print(f"Changed: {len(changed_files)} files, reviewing: {len(reviewable)}")
    # The config is read from the checked-out PR. A PR could change the
    # prompt context or skip patterns for its own review; it could equally
    # change the workflow, so this is made visible rather than prevented.
    config_changed = CONFIG_FILE in changed_files
    if config_changed:
        print(f"Note: this change modifies {CONFIG_FILE}; reviewed with the new config.")

    not_reviewed: list[tuple[str, str]] = [
        (f, f"über max_files ({max_files})") for f in overflow
    ]

    if not reviewable:
        print("No reviewable files changed – skipping review.")
        return

    full_diff = get_commit_diff()
    file_diffs = _split_diff_by_file(full_diff)
    diff_only_cfg = config.get("diff_only_patterns")
    file_contents = _read_file_contents(
        [f for f in reviewable if not _matches(f, diff_only_cfg)]
    )
    print(f"Read full content of {len(file_contents)} file(s) for context")

    batches, diff_only, too_large = _plan_batches(
        reviewable, file_diffs, file_contents, limit
    )
    not_reviewed.extend(too_large)
    review_contents = {k: v for k, v in file_contents.items() if k not in diff_only}

    all_findings: list[Finding] = []
    summaries: list[str] = []
    failed_batches = 0

    for i, batch in enumerate(batches, 1):
        payload = _build_review_payload(batch, file_diffs, review_contents)
        areas = sorted({_area_key(f) for f in batch})
        print(
            f"\nRequest {i}/{len(batches)}: {len(batch)} file(s), "
            f"{len(payload)} chars, areas: {', '.join(areas)}"
        )
        try:
            result: ReviewResponse = review_diff(
                payload,
                model=model,
                project_context=config.get("project_context"),
                language=config.get("language"),
                reasoning_effort=config.get("reasoning_effort"),
            )
        except Exception as exc:
            failed_batches += 1
            print(f"  Review request failed: {exc}")
            not_reviewed.extend((f, "Anfrage fehlgeschlagen") for f in batch)
            continue
        all_findings.extend(result.findings)
        summaries.append(result.summary)

    # --- Report results ---
    overall_summary = " | ".join(summaries) if summaries else "No findings."

    critical = [f for f in all_findings if f.severity == Severity.CRITICAL]
    warnings = [f for f in all_findings if f.severity == Severity.WARNING]
    infos = [f for f in all_findings if f.severity == Severity.INFO]

    print(f"\n{'=' * 50}")
    print(f"Review complete: {len(all_findings)} finding(s)")
    print(f"  Critical: {len(critical)}")
    print(f"  Warning:  {len(warnings)}")
    print(f"  Info:     {len(infos)}")
    print(f"  Not reviewed: {len(not_reviewed)}")
    print(f"{'=' * 50}\n")

    for f in all_findings:
        icon = _ICONS[f.severity.value]
        loc = f"{f.file}:{f.line}" if f.line else f.file
        print(f"  {icon} [{f.severity.value.upper()}] {loc}")
        print(f"    {f.message}")
        if f.suggested_fix:
            print(f"    Fix: {f.suggested_fix[:120]}...")
        print()

    for path, reason in not_reviewed:
        print(f"  ❗ NOT REVIEWED {path}: {reason}")

    # PR comment (all severities, plus files that were not reviewed)
    commented = False
    pr_number = get_pr_number()
    if config.get("pr_comment", True) and pr_number:
        unreviewed_paths = {p for p, _ in not_reviewed}
        body = _format_pr_comment(
            all_findings, summaries, not_reviewed, diff_only - unreviewed_paths,
            model, commit_sha, len(batches), config_changed,
        )
        try:
            upsert_pr_comment(pr_number, body, PR_COMMENT_MARKER)
            commented = True
        except Exception as exc:
            print(f"  Failed to post PR comment: {exc}")

    # Issue for critical findings, unless they are already on the PR
    if critical and not commented:
        print("Creating GitHub issue for critical findings...")
        try:
            post_summary_issue(all_findings, overall_summary, commit_sha)
        except Exception as exc:
            print(f"  Failed to create issue: {exc}")

    # Create fix PRs for warnings
    if create_fix_prs and warnings:
        fixable = [f for f in warnings if f.suggested_fix]
        print(f"Creating fix PRs for {len(fixable)} warning(s) with suggested fixes...")
        for finding in fixable:
            try:
                create_fix_pr(finding, branch_base=branch)
            except Exception as exc:
                print(f"  Failed to create PR for {finding.file}: {exc}")

    # Determine exit code
    should_fail = bool(critical)
    if fail_on == Severity.WARNING:
        should_fail = should_fail or bool(warnings)

    if should_fail:
        print("\n❌ Pipeline FAILED – blocking findings detected.")
        sys.exit(1)
    if failed_batches:
        print(f"\n❌ Review incomplete – {failed_batches} request(s) failed.")
        sys.exit(1)
    if not batches:
        print("\n❌ Review incomplete – no file could be reviewed (all too large).")
        sys.exit(1)
    print("\n✅ Review passed – no blocking findings.")


if __name__ == "__main__":
    run()
