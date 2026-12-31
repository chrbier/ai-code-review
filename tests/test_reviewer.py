"""Unit tests for core logic (no API calls)."""

import json
from unittest.mock import MagicMock, patch

import pytest

from src.models import Finding, ReviewResponse, Severity
from src.reviewer import (
    PR_COMMENT_MARKER,
    _area_key,
    _build_review_payload,
    _filter_files,
    _format_pr_comment,
    _plan_batches,
    _read_file_contents,
    _split_diff_by_file,
    _split_reviewable,
    load_config,
)


# ---------------------------------------------------------------------------
# Model tests
# ---------------------------------------------------------------------------

class TestModels:
    def test_finding_minimal(self):
        f = Finding(severity=Severity.INFO, file="app.py", message="Looks fine")
        assert f.line is None
        assert f.suggested_fix is None

    def test_finding_full(self):
        f = Finding(
            severity=Severity.CRITICAL,
            file="auth.py",
            line=42,
            message="SQL injection",
            suggested_fix='cursor.execute("SELECT * FROM users WHERE id = ?", (uid,))',
        )
        assert f.severity == Severity.CRITICAL
        assert f.line == 42

    def test_review_response_empty(self):
        r = ReviewResponse(summary="All good", findings=[])
        assert len(r.findings) == 0

    def test_review_response_from_json(self):
        data = {
            "summary": "Found issues",
            "findings": [
                {
                    "severity": "warning",
                    "file": "utils.py",
                    "line": 10,
                    "message": "Unused variable",
                    "suggested_fix": None,
                }
            ],
        }
        r = ReviewResponse.model_validate(data)
        assert len(r.findings) == 1
        assert r.findings[0].severity == Severity.WARNING


# ---------------------------------------------------------------------------
# Diff splitting
# ---------------------------------------------------------------------------

SAMPLE_DIFF = """\
diff --git a/foo.py b/foo.py
index abc..def 100644
--- a/foo.py
+++ b/foo.py
@@ -1,3 +1,4 @@
+import os
 print("hello")
diff --git a/bar.js b/bar.js
index 123..456 100644
--- a/bar.js
+++ b/bar.js
@@ -5,2 +5,3 @@
+console.log("world");
"""


class TestDiffSplitting:
    def test_split_diff_by_file(self):
        chunks = _split_diff_by_file(SAMPLE_DIFF)
        assert "foo.py" in chunks
        assert "bar.js" in chunks
        assert "import os" in chunks["foo.py"]
        assert "console.log" in chunks["bar.js"]

    def test_split_empty_diff(self):
        assert _split_diff_by_file("") == {}


# ---------------------------------------------------------------------------
# File filtering
# ---------------------------------------------------------------------------

class TestFilterFiles:
    def test_skip_binary(self):
        files = ["app.py", "logo.png", "styles.css", "package-lock.json"]
        result = _filter_files(files, max_files=50)
        assert "logo.png" not in result
        assert "app.py" in result

    def test_max_files(self):
        files = [f"file{i}.py" for i in range(100)]
        result = _filter_files(files, max_files=5)
        assert len(result) == 5

    def test_skip_lock_files(self):
        files = ["yarn.lock", "poetry.lock", "main.ts"]
        result = _filter_files(files, max_files=50)
        assert "yarn.lock" not in result
        assert "main.ts" in result


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

class TestConfig:
    def test_default_config(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        config = load_config()
        assert config["model"] == "gpt-6.2-sol"
        assert config["fail_on"] == "critical"

    def test_custom_config(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        cfg_file = tmp_path / ".ai-review.yml"
        cfg_file.write_text("model: gpt-4o-mini\nfail_on: warning\n")
        config = load_config()
        assert config["model"] == "gpt-4o-mini"
        assert config["fail_on"] == "warning"


# ---------------------------------------------------------------------------
# Review payload building
# ---------------------------------------------------------------------------

class TestBuildReviewPayload:
    def test_combines_diff_and_content(self):
        files = ["app.py"]
        diffs = {"app.py": "+import os\n"}
        contents = {"app.py": "import os\nprint('hello')\n"}
        payload = _build_review_payload(files, diffs, contents)
        assert "## File: app.py" in payload
        assert "### Diff" in payload
        assert "+import os" in payload
        assert "### Full file (post-change)" in payload
        assert "print('hello')" in payload

    def test_diff_only_no_content(self):
        payload = _build_review_payload(
            ["deleted.py"], {"deleted.py": "-old code"}, {}
        )
        assert "### Diff" in payload
        assert "### Full file" not in payload

    def test_multiple_files(self):
        files = ["a.py", "b.js"]
        diffs = {"a.py": "+x", "b.js": "+y"}
        contents = {"a.py": "x", "b.js": "y"}
        payload = _build_review_payload(files, diffs, contents)
        assert "## File: a.py" in payload
        assert "## File: b.js" in payload


class TestReadFileContents:
    def test_reads_existing_files(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "hello.py").write_text("print('hi')")
        result = _read_file_contents(["hello.py"])
        assert "hello.py" in result
        assert "print('hi')" in result["hello.py"]

    def test_skips_missing_files(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = _read_file_contents(["nonexistent.py"])
        assert result == {}


class TestFilterWorkflowPaths:
    def test_skip_github_workflows(self):
        files = [".github/workflows/ci.yml", "src/app.py"]
        result = _filter_files(files, max_files=50)
        assert ".github/workflows/ci.yml" not in result
        assert "src/app.py" in result


# ---------------------------------------------------------------------------
# OpenAI client (mocked)
# ---------------------------------------------------------------------------

class TestOpenAIClient:
    @patch("src.openai_client.OpenAI")
    def test_review_diff_parses_response(self, mock_openai_cls):
        from src.openai_client import review_diff

        mock_response = MagicMock()
        mock_response.output_text = json.dumps({
            "summary": "Test summary",
            "findings": [
                {
                    "severity": "info",
                    "file": "test.py",
                    "line": 1,
                    "message": "Minor style issue",
                    "suggested_fix": None,
                }
            ],
        })

        mock_client = MagicMock()
        mock_client.responses.create.return_value = mock_response
        mock_openai_cls.return_value = mock_client

        result = review_diff("some diff", api_key="test-key")
        assert isinstance(result, ReviewResponse)
        assert len(result.findings) == 1
        assert result.findings[0].severity == Severity.INFO

        kwargs = mock_client.responses.create.call_args.kwargs
        assert kwargs["store"] is False
        assert kwargs["model"] == "gpt-6.2-sol"
        assert "temperature" not in kwargs  # reasoning model

    @patch("src.openai_client.OpenAI")
    def test_temperature_only_for_non_reasoning_models(self, mock_openai_cls):
        from src.openai_client import review_diff

        mock_client = MagicMock()
        mock_client.responses.create.return_value.output_text = '{"summary": "ok", "findings": []}'
        mock_openai_cls.return_value = mock_client

        review_diff("d", model="gpt-4o", api_key="k", reasoning_effort="high")
        kwargs = mock_client.responses.create.call_args.kwargs
        assert kwargs["temperature"] == 0.2
        assert "reasoning" not in kwargs

        review_diff("d", model="gpt-6.2-sol", api_key="k", reasoning_effort="high")
        kwargs = mock_client.responses.create.call_args.kwargs
        assert "temperature" not in kwargs
        assert kwargs["reasoning"] == {"effort": "high"}

    def test_supports_temperature(self):
        from src.openai_client import supports_temperature

        assert supports_temperature("gpt-4o")
        assert supports_temperature("gpt-4.1-mini")
        assert not supports_temperature("gpt-6.2-sol")
        assert not supports_temperature("gpt-6-luna")
        assert not supports_temperature("gpt-5.2-codex")
        assert not supports_temperature("gpt-5")
        assert not supports_temperature("o4-mini")

    def test_system_prompt_includes_project_context_and_language(self):
        from src.openai_client import build_system_prompt

        prompt = build_system_prompt("Login-E-Mail nur mit Bestaetigung aenderbar.", "de")
        assert "Project Context" in prompt
        assert "Login-E-Mail nur mit Bestaetigung" in prompt
        assert "German" in prompt

        plain = build_system_prompt(None, "en")
        assert "Project Context" not in plain
        assert "## Language" not in plain


# ---------------------------------------------------------------------------
# Config: action inputs
# ---------------------------------------------------------------------------

class TestConfigInputs:
    def test_empty_action_input_keeps_file_model(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".ai-review.yml").write_text("model: gpt-6.2-sol\n")
        monkeypatch.setenv("INPUT_MODEL", "")
        assert load_config()["model"] == "gpt-6.2-sol"

    def test_set_action_input_wins(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".ai-review.yml").write_text("model: gpt-6.2-sol\n")
        monkeypatch.setenv("INPUT_MODEL", "gpt-4o")
        assert load_config()["model"] == "gpt-4o"


# ---------------------------------------------------------------------------
# Coverage: max_files overflow, area grouping, batching
# ---------------------------------------------------------------------------

class TestSplitReviewable:
    def test_overflow_is_reported_not_dropped(self):
        files = [f"src/f{i:03}.ts" for i in range(10)] + ["logo.png"]
        kept, overflow = _split_reviewable(files, max_files=7)
        assert len(kept) == 7
        assert overflow == ["src/f007.ts", "src/f008.ts", "src/f009.ts"]


class TestSkipPatterns:
    def test_skip_patterns(self):
        files = ["src/generated/api.ts", "src/app.ts"]
        kept, _ = _split_reviewable(files, 50, ["src/generated/*"])
        assert kept == ["src/app.ts"]

    def test_matches_nested_paths(self):
        from src.reviewer import _matches

        assert _matches("src/lib/i18n/messages/de.ts", ["src/lib/i18n/messages/*"])
        assert not _matches("src/lib/i18n/index.ts", ["src/lib/i18n/messages/*"])


class TestAreaKey:
    def test_route_lib_and_test_share_area(self):
        assert _area_key("src/app/api/portal/patients/[id]/personal/route.ts") == "portal/patients"
        assert _area_key("src/lib/portal/patients/fields.ts") == "portal/patients"
        assert _area_key("__tests__/lib/portal/patients/fields.test.ts") == "portal/patients"

    def test_route_groups_are_ignored(self):
        assert _area_key("src/app/(portal)/portal/patients/page.tsx") == "portal/patients"

    def test_root_files(self):
        assert _area_key("src/middleware.ts") == "(root)"
        assert _area_key("package.json") == "(root)"


def _payload_inputs(files, size):
    diffs = {f: "+" + "x" * size for f in files}
    return diffs, {}


class TestPlanBatches:
    def test_everything_in_one_batch_when_it_fits(self):
        files = ["src/a/x.ts", "src/b/y.ts"]
        diffs, contents = _payload_inputs(files, 100)
        batches, diff_only, skipped = _plan_batches(files, diffs, contents, limit=10_000)
        assert len(batches) == 1
        assert sorted(batches[0]) == sorted(files)
        assert not diff_only and not skipped

    def test_related_files_stay_together(self):
        # Order as in git: the field list comes much later than the route.
        files = [
            "src/app/api/portal/patients/[id]/personal/route.ts",
            "src/app/api/user/profile/route.ts",
            "src/lib/journal/entries.ts",
            "src/lib/portal/patients/fields.ts",
        ]
        diffs, contents = _payload_inputs(files, 1_000)
        batches, _, _ = _plan_batches(files, diffs, contents, limit=2_500)
        together = [b for b in batches if files[0] in b]
        assert len(together) == 1
        assert "src/lib/portal/patients/fields.ts" in together[0]

    def test_large_file_falls_back_to_diff_only(self):
        files = ["src/big/file.ts"]
        diffs = {files[0]: "+small change"}
        contents = {files[0]: "y" * 5_000}
        batches, diff_only, skipped = _plan_batches(files, diffs, contents, limit=1_000)
        assert batches == [files]
        assert diff_only == {files[0]}
        assert not skipped

    def test_too_large_diff_is_reported(self):
        files = ["src/huge/file.ts"]
        diffs, contents = _payload_inputs(files, 5_000)
        batches, _, skipped = _plan_batches(files, diffs, contents, limit=1_000)
        assert batches == []
        assert skipped and skipped[0][0] == files[0]

    def test_oversized_area_is_split(self):
        files = [f"src/lib/portal/patients/f{i}.ts" for i in range(4)]
        diffs, contents = _payload_inputs(files, 1_000)
        batches, _, _ = _plan_batches(files, diffs, contents, limit=2_500)
        assert len(batches) == 2
        assert sorted(f for b in batches for f in b) == sorted(files)


# ---------------------------------------------------------------------------
# PR comment
# ---------------------------------------------------------------------------

class TestPrComment:
    def test_comment_lists_findings_and_unreviewed_files(self):
        findings = [
            Finding(severity=Severity.WARNING, file="b.ts", line=3, message="Warnung"),
            Finding(severity=Severity.CRITICAL, file="a.ts", line=1, message="Kritisch"),
        ]
        body = _format_pr_comment(
            findings, ["Zusammenfassung"], [("c.ts", "über max_files (300)")],
            {"d.ts"}, "gpt-6.2-sol", "0123456789abcdef", 2,
        )
        assert body.startswith(PR_COMMENT_MARKER)
        assert "gpt-6.2-sol" in body
        assert body.index("Kritisch") < body.index("Warnung")
        assert "Nicht geprüft (1)" in body and "`c.ts`" in body
        assert "`d.ts`" in body

    def test_comment_flags_changed_config(self):
        body = _format_pr_comment([], [], [], set(), "m", "0123456789", 1, config_changed=True)
        assert ".ai-review.yml" in body
        plain = _format_pr_comment([], [], [], set(), "m", "0123456789", 1)
        assert ".ai-review.yml" not in plain

    def test_comment_without_findings(self):
        body = _format_pr_comment([], [], [], set(), "m", "0123456789", 1)
        assert "Keine Findings." in body
        assert "Nicht geprüft" not in body


class TestLimits:
    def test_batch_never_exceeds_limit(self):
        files = [f"src/lib/area/f{i}.ts" for i in range(5)]
        diffs, contents = _payload_inputs(files, 300)
        one = len(_build_review_payload([files[0]], diffs, contents))
        limit = 2 * one + 1  # exactly two sections + one separator
        batches, _, _ = _plan_batches(files, diffs, contents, limit=limit)
        for batch in batches:
            assert len(_build_review_payload(batch, diffs, contents)) <= limit
        assert max(len(b) for b in batches) == 2

    def test_section_exactly_at_limit_keeps_full_content(self):
        files = ["src/a/x.ts"]
        diffs = {files[0]: "+change"}
        contents = {files[0]: "content"}
        limit = len(_build_review_payload(files, diffs, contents))
        batches, diff_only, skipped = _plan_batches(files, diffs, contents, limit=limit)
        assert batches == [files]
        assert not diff_only and not skipped

    def test_comment_is_capped(self):
        from src.reviewer import MAX_COMMENT_CHARS

        findings = [
            Finding(severity=Severity.WARNING, file=f"f{i}.ts", line=i, message="x" * 500)
            for i in range(300)
        ]
        body = _format_pr_comment(findings, [], [], set(), "m", "0123456789", 1)
        assert len(body) <= MAX_COMMENT_CHARS
        assert "gekürzt" in body
        assert body.startswith(PR_COMMENT_MARKER)

    def test_config_note_and_unreviewed_count_survive_capping(self):
        findings = [
            Finding(severity=Severity.WARNING, file=f"f{i}.ts", line=i, message="x" * 500)
            for i in range(300)
        ]
        body = _format_pr_comment(
            findings, [], [("big.ts", "zu groß")], set(), "m", "0123456789", 1,
            config_changed=True,
        )
        assert "gekürzt" in body
        assert ".ai-review.yml" in body
        assert "1 nicht geprüft" in body


class TestUpsertPrComment:
    def _comment(self, login, body):
        c = MagicMock()
        c.user.login = login
        c.body = body
        return c

    @patch("src.github_client._get_repo")
    def test_foreign_comment_with_marker_is_not_edited(self, mock_repo, monkeypatch):
        from src.github_client import upsert_pr_comment

        monkeypatch.delenv("AI_REVIEW_COMMENT_AUTHOR", raising=False)
        foreign = self._comment("someone", PR_COMMENT_MARKER + " copied")
        own = self._comment("github-actions[bot]", PR_COMMENT_MARKER + " old")
        issue = mock_repo.return_value.get_issue.return_value
        issue.get_comments.return_value = [foreign, own]

        upsert_pr_comment(1, "new", PR_COMMENT_MARKER)
        foreign.edit.assert_not_called()
        own.edit.assert_called_once_with("new")
        issue.create_comment.assert_not_called()

    @patch("src.github_client._get_repo")
    def test_creates_comment_when_none_of_ours(self, mock_repo, monkeypatch):
        from src.github_client import upsert_pr_comment

        monkeypatch.delenv("AI_REVIEW_COMMENT_AUTHOR", raising=False)
        issue = mock_repo.return_value.get_issue.return_value
        issue.get_comments.return_value = [self._comment("someone", PR_COMMENT_MARKER)]

        upsert_pr_comment(1, "new", PR_COMMENT_MARKER)
        issue.create_comment.assert_called_once_with("new")


class TestUpsertErrors:
    def _own(self, exc=None):
        c = MagicMock()
        c.user.login = "github-actions[bot]"
        c.body = PR_COMMENT_MARKER
        if exc:
            c.edit.side_effect = exc
        return c

    @patch("src.github_client._get_repo")
    def test_other_errors_are_raised_without_second_comment(self, mock_repo):
        from github import GithubException
        from src.github_client import upsert_pr_comment

        issue = mock_repo.return_value.get_issue.return_value
        issue.get_comments.return_value = [self._own(GithubException(500, "boom", None))]
        with pytest.raises(GithubException):
            upsert_pr_comment(1, "new", PR_COMMENT_MARKER)
        issue.create_comment.assert_not_called()

    @patch("src.github_client._get_repo")
    def test_deleted_comment_leads_to_new_one(self, mock_repo):
        from github import GithubException
        from src.github_client import upsert_pr_comment

        issue = mock_repo.return_value.get_issue.return_value
        issue.get_comments.return_value = [self._own(GithubException(404, "gone", None))]
        upsert_pr_comment(1, "new", PR_COMMENT_MARKER)
        issue.create_comment.assert_called_once_with("new")


class TestPrNumber:
    def test_reads_number_from_event(self, tmp_path, monkeypatch):
        from src.github_client import get_pr_number

        event = tmp_path / "event.json"
        event.write_text(json.dumps({"pull_request": {"number": 86}}))
        monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
        assert get_pr_number() == 86

    def test_none_outside_pull_requests(self, monkeypatch):
        from src.github_client import get_pr_number

        monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
        assert get_pr_number() is None
