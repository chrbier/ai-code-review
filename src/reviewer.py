from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import yaml

from .github_client import (
    create_fix_pr,
    get_changed_files,
    get_commit_diff,
    post_summary_issue,
)
from .models import Finding, ReviewResponse, Severity
from .openai_client import review_diff

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "model": "gpt-4o",
    "fail_on": "critical",
    "create_fix_prs": True,
    "review_rules": "all",
    "max_files": 50,
    "language": "de",
}

SKIP_EXTENSIONS = {
    ".lock", ".svg", ".png", ".jpg", ".jpeg", ".gif", ".ico",
    ".woff", ".woff2", ".ttf", ".eot", ".map", ".min.js", ".min.css",
}

SKIP_PATHS = {
    ".github/workflows",  # GITHUB_TOKEN cannot modify workflow files
}


def load_config() -> dict:
    """Load .ai-review.yml from repo root, falling back to defaults.

    Environment variables (INPUT_*) from the GitHub Action inputs take
    highest priority.
    """
    config = dict(DEFAULT_CONFIG)
    config_path = Path(".ai-review.yml")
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


def _filter_files(files: list[str], max_files: int) -> list[str]:
    """Exclude binary / non-reviewable files and cap the count."""
    filtered = []
    for f in files:
        ext = Path(f).suffix.lower()
        if ext in SKIP_EXTENSIONS:
            continue
        if any(f.startswith(sp) for sp in SKIP_PATHS):
            continue
        filtered.append(f)
        if len(filtered) >= max_files:
            break
    return filtered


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


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

MAX_DIFF_CHARS = 80_000  # rough token budget (~20k tokens)


def run() -> None:
    """Execute a full AI code review and handle findings."""
    config = load_config()
    model = config["model"]
    fail_on = Severity(config["fail_on"])
    create_fix_prs = config["create_fix_prs"]
    max_files = int(config["max_files"])

    # Gather diff
    print("\n=== AI Code Review ===\n")
    commit_sha = _get_commit_sha()
    branch = _get_current_branch()
    print(f"Commit:  {commit_sha[:10]}")
    print(f"Branch:  {branch}")

    changed_files = get_changed_files()
    reviewable = _filter_files(changed_files, max_files)
    print(f"Changed: {len(changed_files)} files, reviewing: {len(reviewable)}")

    if not reviewable:
        print("No reviewable files changed – skipping review.")
        return

    full_diff = get_commit_diff()
    file_diffs = _split_diff_by_file(full_diff)

    # Review each file (or batch if small enough)
    all_findings: list[Finding] = []
    summaries: list[str] = []

    # Try to review as a single batch first
    relevant_diff = "\n".join(
        file_diffs[f] for f in reviewable if f in file_diffs
    )

    if len(relevant_diff) <= MAX_DIFF_CHARS:
        print(f"\nReviewing all files in a single batch ({len(relevant_diff)} chars)...")
        result = review_diff(relevant_diff, model=model)
        all_findings.extend(result.findings)
        summaries.append(result.summary)
    else:
        # Chunk per file
        for filename in reviewable:
            diff_chunk = file_diffs.get(filename)
            if not diff_chunk:
                continue
            if len(diff_chunk) > MAX_DIFF_CHARS:
                print(f"  Skipping {filename} (diff too large: {len(diff_chunk)} chars)")
                continue
            print(f"\nReviewing {filename} ({len(diff_chunk)} chars)...")
            result = review_diff(diff_chunk, model=model)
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
    print(f"{'=' * 50}\n")

    # Log all findings
    for f in all_findings:
        icon = {"critical": "🚨", "warning": "⚠️", "info": "ℹ️"}[f.severity.value]
        loc = f"{f.file}:{f.line}" if f.line else f.file
        print(f"  {icon} [{f.severity.value.upper()}] {loc}")
        print(f"    {f.message}")
        if f.suggested_fix:
            print(f"    Fix: {f.suggested_fix[:120]}...")
        print()

    # Create GitHub issue for critical findings
    if critical:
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
    should_fail = any(f.severity.value <= fail_on.value for f in critical)
    if fail_on == Severity.WARNING:
        should_fail = should_fail or bool(warnings)

    if should_fail:
        print("\n❌ Pipeline FAILED – critical findings detected.")
        sys.exit(1)
    else:
        print("\n✅ Review passed – no blocking findings.")


if __name__ == "__main__":
    run()
