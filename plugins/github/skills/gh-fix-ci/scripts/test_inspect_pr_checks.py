import importlib.util
import unittest
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
SCRIPT_PATH = SCRIPT_DIR / "inspect_pr_checks.py"


def load_module():
    spec = importlib.util.spec_from_file_location("inspect_pr_checks", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# A `gh run view <run_id> --log` dump concatenates every job. Here the failing
# check is "Unit Tests" (a real AssertionError), while "Integration Tests"
# passes but has an unrelated "error" word in its teardown tail that appears
# LAST in the run log.
MIXED_RUN_LOG = "\n".join(
    [
        "Unit Tests\tRun pytest\t2024-01-01T00:00:01Z ===== test session starts =====",
        "Unit Tests\tRun pytest\t2024-01-01T00:00:02Z tests/test_widget.py::test_add FAILED",
        "Unit Tests\tRun pytest\t2024-01-01T00:00:03Z E   AssertionError: assert 1 == 2",
        "Unit Tests\tRun pytest\t2024-01-01T00:00:04Z ===== 1 failed, 3 passed =====",
        "Integration Tests\tRun pytest\t2024-01-01T00:05:01Z ===== test session starts =====",
        "Integration Tests\tRun pytest\t2024-01-01T00:05:02Z tests/test_api.py::test_health PASSED",
        "Integration Tests\tRun pytest\t2024-01-01T00:05:03Z Teardown: error closing fixture (ignored)",
        "Integration Tests\tRun pytest\t2024-01-01T00:05:04Z ===== 4 passed =====",
    ]
)


class FilterRunLogByJobTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_module()

    def test_isolates_failing_job_lines(self):
        filtered, matched = self.mod.filter_run_log_by_job(MIXED_RUN_LOG, "Unit Tests")
        self.assertTrue(matched)
        self.assertIn("AssertionError: assert 1 == 2", filtered)
        self.assertNotIn("Integration Tests", filtered)
        self.assertNotIn("error closing fixture", filtered)

    def test_match_is_case_insensitive(self):
        _, matched = self.mod.filter_run_log_by_job(MIXED_RUN_LOG, "unit tests")
        self.assertTrue(matched)

    def test_unknown_job_reports_no_match(self):
        filtered, matched = self.mod.filter_run_log_by_job(MIXED_RUN_LOG, "Lint")
        self.assertFalse(matched)
        # Falls back to the full text so the caller can flag ambiguity.
        self.assertEqual(filtered, MIXED_RUN_LOG)


class RegressionWrongJobSnippetTests(unittest.TestCase):
    """Regression for the wrong-failing-job snippet bug.

    Unit Tests is the failing check, but Integration Tests has unrelated
    "error" tail output that sorts last in the run log. Extracting a snippet
    from the whole run log surfaces the Integration tail; scoping to the
    failing job first surfaces the real Unit Tests failure.
    """

    def setUp(self):
        self.mod = load_module()

    def test_whole_run_log_surfaces_wrong_job(self):
        # Demonstrates the original bug: bottom-up marker search lands on the
        # Integration Tests teardown line, not the Unit Tests failure.
        snippet = self.mod.extract_failure_snippet(
            MIXED_RUN_LOG, max_lines=160, context=30
        )
        self.assertIn("error closing fixture", snippet)

    def test_job_scoped_snippet_surfaces_real_failure(self):
        filtered, matched = self.mod.filter_run_log_by_job(MIXED_RUN_LOG, "Unit Tests")
        self.assertTrue(matched)
        snippet = self.mod.extract_failure_snippet(filtered, max_lines=160, context=30)
        self.assertIn("AssertionError: assert 1 == 2", snippet)
        self.assertNotIn("error closing fixture", snippet)


class FetchCheckLogScopeTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_module()
        self._orig_run = self.mod.fetch_run_log
        self._orig_job = self.mod.fetch_job_log

    def tearDown(self):
        self.mod.fetch_run_log = self._orig_run
        self.mod.fetch_job_log = self._orig_job

    def test_prefers_job_scoped_log(self):
        self.mod.fetch_job_log = lambda job_id, repo_root: ("job-only log\nFAILED here", "")
        self.mod.fetch_run_log = lambda run_id, repo_root: (_ for _ in ()).throw(
            AssertionError("run log should not be consulted when job log succeeds")
        )
        log_text, error, status, scope = self.mod.fetch_check_log(
            run_id="1", job_id="99", check_name="Unit Tests", repo_root=Path(".")
        )
        self.assertEqual(status, "ok")
        self.assertEqual(error, "")
        self.assertEqual(scope["mode"], "job")
        self.assertEqual(scope["jobId"], "99")
        self.assertIn("job-only log", log_text)

    def test_falls_back_to_filtered_run_log(self):
        self.mod.fetch_job_log = lambda job_id, repo_root: ("", "")
        self.mod.fetch_run_log = lambda run_id, repo_root: (MIXED_RUN_LOG, "")
        log_text, error, status, scope = self.mod.fetch_check_log(
            run_id="1", job_id="99", check_name="Unit Tests", repo_root=Path(".")
        )
        self.assertEqual(status, "ok")
        self.assertEqual(scope["mode"], "run-filtered")
        self.assertEqual(scope["jobName"], "Unit Tests")
        self.assertIn("AssertionError: assert 1 == 2", log_text)
        self.assertNotIn("error closing fixture", log_text)

    def test_flags_ambiguous_when_job_not_isolatable(self):
        self.mod.fetch_job_log = lambda job_id, repo_root: ("", "")
        self.mod.fetch_run_log = lambda run_id, repo_root: (MIXED_RUN_LOG, "")
        _, _, status, scope = self.mod.fetch_check_log(
            run_id="1", job_id=None, check_name="Lint", repo_root=Path(".")
        )
        self.assertEqual(status, "ok")
        self.assertTrue(scope.get("ambiguous"))
        self.assertEqual(scope["mode"], "run-unfiltered")


if __name__ == "__main__":
    unittest.main()
