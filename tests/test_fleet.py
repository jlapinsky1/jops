"""Core guarantees: secrets stay out of the shell, customers only see their issues, deploy waits for QA."""

import os
import tempfile
import unittest
from pathlib import Path

from fleet.core import Fleet, check_git_command, seed_rivet


class FleetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fleet = Fleet(Path(self.tmp.name) / "jops.sqlite", "test-bootstrap-key")
        root = Path(__file__).resolve().parents[1]
        seed_rivet(self.fleet, root / "fleet" / "catalogs" / "rivet.json", root / "skills", checkout=self.tmp.name)
        self.fleet.put_secret("github_token", "ghp_test_value_should_not_leak")

    def tearDown(self):
        self.tmp.cleanup()

    def test_secret_store_does_not_write_dotenv(self):
        self.fleet.put_secret("resend_api_key", "re_secret")
        self.assertFalse((Path(self.tmp.name) / ".env").exists())
        with self.assertRaises(RuntimeError):
            self.fleet.put_secret(".env", "nope")
        env = self.fleet.scrub_env({"PATH": "/usr/bin", "GITHUB_TOKEN": "ghp_test_value_should_not_leak", "HOME": "/tmp"})
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertNotIn("ghp_test_value_should_not_leak", env.values())
        self.assertEqual(self.fleet.get_secret("resend_api_key"), "re_secret")

    def test_bootstrap_key_is_required(self):
        with self.assertRaises(RuntimeError):
            Fleet(Path(self.tmp.name) / "other.sqlite", "  ")

    def test_git_writes_on_protected_branches_are_blocked(self):
        self.assertIsNotNone(check_git_command("git commit -m 'fix'", "master"))
        self.assertIsNotNone(check_git_command("git push origin main", "feature"))
        self.assertIsNone(check_git_command("git commit -m 'fix'", "jops/issue-4"))
        self.assertIsNone(check_git_command("git status", "master"))

    def test_bash_uses_scrubbed_env_and_blocks_protected_commit(self):
        os.environ["GITHUB_TOKEN"] = "ghp_test_value_should_not_leak"
        try:
            repo = Path(self.tmp.name) / "repo"
            repo.mkdir()
            self.fleet.bash("git init && git checkout -B master", str(repo))
            leaked = self.fleet.bash("printf %s \"$GITHUB_TOKEN\"", str(repo))
            self.assertNotIn("ghp_test_value_should_not_leak", leaked["output"])
            blocked = self.fleet.bash("git commit -m 'nope'", str(repo))
            self.assertFalse(blocked["ok"])
            self.assertIn("protected", blocked["output"])
        finally:
            os.environ.pop("GITHUB_TOKEN", None)

    def test_file_editor_stays_in_the_workspace(self):
        workspace = Path(self.tmp.name) / "repo"
        workspace.mkdir()
        self.fleet.file_editor(str(workspace), "create", "notes.txt", file_text="hello")
        viewed = self.fleet.file_editor(str(workspace), "view", "notes.txt")
        self.assertEqual(viewed["output"], "hello")
        self.fleet.file_editor(str(workspace), "str_replace", "notes.txt", old_str="hello", new_str="hi")
        with self.assertRaises(PermissionError):
            self.fleet.file_editor(str(workspace), "view", "../jops.sqlite")

    def test_failed_catalog_step_opens_one_customer_issue(self):
        opened = self.fleet.ingest_log({
            "app_id": "rivet",
            "workflow": "quote_page",
            "step": "page_rendered",
            "outcome": "failed",
            "workItemId": 2018,
            "businessId": "biz-1",
            "userId": "user-1",
            "email": "owner@example.com",
            "error": "blank page",
        })
        self.assertTrue(opened["opened"])
        ignored = self.fleet.ingest_log({
            "app_id": "rivet", "workflow": "quote_page", "step": "page_rendered", "outcome": "ok",
        })
        self.assertFalse(ignored["opened"])
        noise = self.fleet.ingest_log({
            "app_id": "rivet", "workflow": "not_a_path", "step": "nope", "outcome": "failed",
        })
        self.assertFalse(noise["opened"])
        mine = self.fleet.list_issues("rivet", "biz-1", "user-1")
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["email"], "owner@example.com")
        self.fleet.report_issue("rivet", "other", "other", business_id="biz-2", user_id="user-2", email="other@example.com")
        self.assertEqual(len(self.fleet.list_issues("rivet", "biz-1", "user-1")), 1)
        with self.assertRaises(PermissionError):
            self.fleet.comment_issue(mine[0]["id"], "more detail", business_id="biz-2", user_id="user-2")
        self.fleet.comment_issue(mine[0]["id"], "more detail", business_id="biz-1", user_id="user-1")
        emails = self.fleet.emails_for(mine[0]["id"])
        self.assertEqual(emails[0]["stage"], "opened")
        self.assertIn("Issue #", emails[0]["body"])

    def test_coder_does_not_deploy_when_qa_fails(self):
        app = self.fleet.get_app("rivet")
        app["suite_command"] = "python3 -c 'import sys; sys.exit(1)'"
        app["suite_cwd"] = self.tmp.name
        app["checkout"] = None
        self.fleet.save_app(app)
        issue = self.fleet.report_issue(
            "rivet", "Quote page failed", "blank", business_id="biz-1", user_id="user-1", email="owner@example.com",
        )
        result = self.fleet.run_coder(issue["id"])
        self.assertFalse(result["deployed"])
        self.assertEqual(self.fleet.get_issue(issue["id"])["stage"], "in_progress")
        stages = [row["stage"] for row in self.fleet.emails_for(issue["id"])]
        self.assertNotIn("deployed", stages)

    def test_coder_deploys_and_closes_after_qa_passes(self):
        app = self.fleet.get_app("rivet")
        app["suite_command"] = "python3 -c 'import sys; sys.exit(0)'"
        app["suite_cwd"] = self.tmp.name
        app["checkout"] = None
        self.fleet.save_app(app)
        issue = self.fleet.report_issue(
            "rivet", "Deposit failed", "stayed quoted", business_id="biz-1", user_id="user-1", email="owner@example.com",
        )
        result = self.fleet.run_coder(issue["id"])
        self.assertTrue(result["deployed"])
        self.assertEqual(self.fleet.get_issue(issue["id"])["stage"], "closed")
        stages = [row["stage"] for row in self.fleet.emails_for(issue["id"])]
        self.assertEqual(stages, ["opened", "in_progress", "pull_request", "deployed", "closed"])

    def test_tool_loop_runs_without_an_approval_prompt(self):
        workspace = Path(self.tmp.name) / "work"
        workspace.mkdir()
        result = self.fleet.run_agent("rivet-coder", "edit the note", scripted_calls=[
            {"name": "file_editor", "input": {"command": "create", "path": "fix.txt", "file_text": "done", "cwd": str(workspace)}},
            {"name": "bash", "input": {"command": "cat fix.txt", "cwd": str(workspace)}},
        ])
        self.assertEqual(result["calls"][1]["result"]["output"].strip(), "done")

    def test_direct_deploy_is_refused_without_a_passing_qa_run(self):
        issue = self.fleet.report_issue("rivet", "x", "y", business_id="b", user_id="u")
        refused = self.fleet.deploy("rivet", issue["id"])
        self.assertFalse(refused["ok"])


if __name__ == "__main__":
    unittest.main()
