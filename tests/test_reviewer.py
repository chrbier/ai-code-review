"""Unit tests for core logic (no API calls)."""

import json
from unittest.mock import MagicMock, patch

import pytest

from src.models import Finding, ReviewResponse, Severity
from src.reviewer import (
    _build_review_payload,
    _filter_files,
    _read_file_contents,
    _split_diff_by_file,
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
        assert config["model"] == "gpt-5-codex"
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
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = json.dumps({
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
        mock_client.chat.completions.create.return_value = mock_response
        mock_openai_cls.return_value = mock_client

        result = review_diff("some diff", api_key="test-key")
        assert isinstance(result, ReviewResponse)
        assert len(result.findings) == 1
        assert result.findings[0].severity == Severity.INFO
