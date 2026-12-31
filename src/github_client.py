from __future__ import annotations

import json
import os
import subprocess
import uuid

from github import Github, GithubException

from .models import Finding, Severity


def get_commit_diff(base_ref: str = "HEAD~1") -> str:
    """Return the unified diff between *base_ref* and HEAD."""
    result = subprocess.run(
        ["git", "diff", base_ref, "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def get_changed_files() -> list[str]:
    """Return a list of files changed in the last commit."""
    result = subprocess.run(
        ["git", "diff", "--name-only", "HEAD~1", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    return [f for f in result.stdout.strip().splitlines() if f]


def get_pr_number() -> int | None:
    """Number of the pull request this run belongs to, or None.

    Read from the event payload GitHub Actions provides in GITHUB_EVENT_PATH.
    """
    if not os.environ.get("GITHUB_EVENT_NAME", "").startswith("pull_request"):
        return None
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if not event_path:
        return None
    try:
        with open(event_path, encoding="utf-8") as f:
            event = json.load(f)
    except (OSError, ValueError):
        return None
    number = (event.get("pull_request") or {}).get("number")
    return int(number) if number else None


def upsert_pr_comment(
    pr_number: int,
    body: str,
    marker: str,
    token: str | None = None,
) -> str:
    """Create the review comment on the PR, or update the previous one.

    The comment carrying *marker* is reused, so each push updates one comment
    instead of adding a new one. Only comments written by the review's own
    identity are reused: github-actions[bot] for GITHUB_TOKEN, or the login
    in AI_REVIEW_COMMENT_AUTHOR when the action runs with another token.
    Needs `pull-requests: write`.
    """
    allowed = {"github-actions[bot]"}
    if os.environ.get("AI_REVIEW_COMMENT_AUTHOR"):
        allowed.add(os.environ["AI_REVIEW_COMMENT_AUTHOR"])

    repo = _get_repo(token)
    issue = repo.get_issue(pr_number)
    for comment in issue.get_comments():
        if marker not in (comment.body or ""):
            continue
        if not comment.user or comment.user.login not in allowed:
            continue
        try:
            comment.edit(body)
        except GithubException as exc:
            # Deleted in the meantime: look further / create a new one.
            # Anything else is raised, so no second comment is created.
            if exc.status != 404:
                raise
            print(f"  Comment {comment.html_url} is gone, continuing")
            continue
        print(f"  Updated PR comment: {comment.html_url}")
        return comment.html_url
    comment = issue.create_comment(body)
    print(f"  Created PR comment: {comment.html_url}")
    return comment.html_url


def _get_github_client(token: str | None = None) -> Github:
    return Github(token or os.environ["GITHUB_TOKEN"])


def _get_repo(token: str | None = None):
    gh = _get_github_client(token)
    repo_name = os.environ["GITHUB_REPOSITORY"]  # e.g. "owner/repo"
    return gh.get_repo(repo_name)


def create_issue(
    title: str,
    body: str,
    labels: list[str] | None = None,
    token: str | None = None,
) -> str:
    """Create a GitHub issue and return its URL."""
    repo = _get_repo(token)
    issue = repo.create_issue(
        title=title,
        body=body,
        labels=labels or [],
    )
    print(f"  Created issue #{issue.number}: {issue.html_url}")
    return issue.html_url


def create_fix_pr(
    finding: Finding,
    branch_base: str,
    token: str | None = None,
) -> str | None:
    """Create a branch with the suggested fix and open a PR. Returns PR URL or None."""
    if not finding.suggested_fix:
        return None

    repo = _get_repo(token)
    short_id = uuid.uuid4().hex[:8]
    fix_branch = f"ai-fix/{short_id}"

    # Get the base branch ref
    base_ref = repo.get_git_ref(f"heads/{branch_base}")
    base_sha = base_ref.object.sha

    # Create the new branch
    repo.create_git_ref(ref=f"refs/heads/{fix_branch}", sha=base_sha)

    # Read current file content
    try:
        file_content = repo.get_contents(finding.file, ref=fix_branch)
    except Exception as exc:
        print(f"  Could not read {finding.file}: {exc}")
        return None

    # Apply the suggested fix by replacing the file content
    commit_message = f"fix: {finding.message[:72]}\n\nAI-suggested fix for {finding.severity.value} finding."
    repo.update_file(
        path=finding.file,
        message=commit_message,
        content=finding.suggested_fix,
        sha=file_content.sha,
        branch=fix_branch,
    )

    # Create PR
    pr = repo.create_pull(
        title=f"AI Fix: {finding.message[:80]}",
        body=(
            f"## AI Code Review Finding\n\n"
            f"**Severity:** `{finding.severity.value}`\n"
            f"**File:** `{finding.file}`"
            + (f" (line {finding.line})" if finding.line else "")
            + f"\n\n**Issue:**\n{finding.message}\n\n"
            f"**Suggested fix applied automatically.**\n\n"
            f"---\n_This PR was created automatically by the AI Code Review action._"
        ),
        head=fix_branch,
        base=branch_base,
    )
    print(f"  Created fix PR #{pr.number}: {pr.html_url}")
    return pr.html_url


def post_summary_issue(
    findings: list[Finding],
    summary: str,
    commit_sha: str,
    token: str | None = None,
) -> str | None:
    """Create a summary issue for critical findings. Returns issue URL or None."""
    critical = [f for f in findings if f.severity == Severity.CRITICAL]
    if not critical:
        return None

    body_parts = [
        f"## AI Code Review – Critical Findings\n",
        f"**Commit:** `{commit_sha[:10]}`\n",
        f"**Summary:** {summary}\n\n---\n",
    ]

    for i, f in enumerate(critical, 1):
        body_parts.append(
            f"### {i}. `{f.file}`"
            + (f" (line {f.line})" if f.line else "")
            + f"\n\n{f.message}\n"
        )
        if f.suggested_fix:
            body_parts.append(f"\n```suggestion\n{f.suggested_fix}\n```\n")
        body_parts.append("")

    body_parts.append(
        "_This issue was created automatically by the AI Code Review action._"
    )

    return create_issue(
        title=f"🚨 AI Review: {len(critical)} critical finding(s) in {commit_sha[:10]}",
        body="\n".join(body_parts),
        labels=["ai-review", "critical"],
        token=token,
    )
