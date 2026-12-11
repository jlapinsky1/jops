"""Core guarantees: secrets stay out of the shell, customers only see their issues, deploy waits for QA."""

import base64
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from fleet.console import create_agent, create_chat_session, create_skill, post_session_message, set_session_agent, snapshot
from fleet.core import Fleet, MemoryGitHub, LiveGitHub, check_git_command, seed_rivet
from fleet.vault import upsert_variable
from fleet.webhooks import create_webhook, receive, render_message, rotate_token, update_webhook


class FleetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fleet = Fleet(Path(self.tmp.name) / "jops.sqlite", "test-bootstrap-key", github=MemoryGitHub())
        root = Path(__file__).resolve().parents[1]
        seed_rivet(self.fleet, root / "apps" / "rivet" / "app.json", root / "skills", checkout=self.tmp.name)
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
        (workspace / "notes.txt").write_text("one\ntwo\nthree\n")
        ranged = self.fleet.file_editor(str(workspace), "view", "notes.txt", view_start=2, view_end=2)
        self.assertEqual(ranged["output"], "2|two")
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

    def test_coder_merges_its_own_edit_before_deploy(self):
        app = self.fleet.get_app("rivet")
        app["coder_edits"] = True
        app["suite_command"] = "python3 -c 'import sys; sys.exit(0)'"
        app["suite_cwd"] = self.tmp.name
        app["checkout"] = None
        self.fleet.save_app(app)
        issue = self.fleet.report_issue("rivet", "Jarvis missed the job", "the thread")
        result = self.fleet.run_coder(issue["id"])
        self.assertTrue(result["deployed"])
        self.assertEqual(self.fleet._github_override.merges[0]["repo"], "jlapinsky1/rivet")
        self.assertEqual(
            self.fleet._github_override.deleted,
            [{"repo": "jlapinsky1/rivet", "branch": f"jops/issue-{issue['github_number']}"}],
        )
        self.assertFalse(self.fleet._github_override.delete_branch("jlapinsky1/rivet", "master")["deleted"])

    def test_tool_loop_runs_without_an_approval_prompt(self):
        workspace = Path(self.tmp.name) / "work"
        workspace.mkdir()
        result = self.fleet.run_agent("rivet-coder", "edit the note", scripted_calls=[
            {"name": "file_editor", "input": {"command": "create", "path": "fix.txt", "file_text": "done", "cwd": str(workspace)}},
            {"name": "bash", "input": {"command": "cat fix.txt", "cwd": str(workspace)}},
        ])
        self.assertEqual(result["calls"][1]["result"]["output"].strip(), "done")

    def test_console_snapshot_uses_records_and_hides_secrets(self):
        data = snapshot(self.fleet)
        self.assertEqual(data["counts"]["products"], 1)
        self.assertEqual(data["counts"]["agents"], 3)
        self.assertEqual(data["products"][0]["name"], "Rivet")
        self.assertEqual(data["products"][0]["health"], "healthy")
        blob = json.dumps(data)
        self.assertNotIn("ghp_test_value_should_not_leak", blob)
        self.assertIn("github_token", data["secret_names"])
        self.assertIn("tokens", [item["key"] for item in data["unavailable"]])
        tokens = next(item for item in data["unavailable"] if item["key"] == "tokens")
        self.assertIn("token usage", tokens["reason"].lower())

    def test_create_skill_and_agent_from_the_console(self):
        create_skill(self.fleet, "watch-logs", "---\nname: watch-logs\ndescription: Watch the catalog.\n---\n\n# Watch\n")
        with self.assertRaises(ValueError):
            create_skill(self.fleet, "watch-logs", "again")
        with self.assertRaises(ValueError):
            create_skill(self.fleet, "Bad Name", "nope")
        created = create_agent(self.fleet, {
            "id": "rivet-watch",
            "app_id": "rivet",
            "display_name": "Rivet Watch",
            "description": "Watch Rivet logs.",
            "instructions": "Watch Rivet.",
            "skills": ["watch-logs", "alert"],
            "tools": ["bash"],
        })
        self.assertEqual(created["skills"], ["watch-logs", "alert"])
        self.assertEqual(created["model"], "claude-sonnet-5-5")
        with self.assertRaises(ValueError):
            create_agent(self.fleet, {"id": "rivet-watch", "app_id": "rivet", "display_name": "Rivet Watch", "description": "Again.", "instructions": "Watch Rivet.", "skills": [], "tools": []})
        with self.assertRaises(ValueError):
            create_agent(self.fleet, {"id": "rivet-other", "app_id": "rivet", "display_name": "Other", "description": "Other.", "instructions": "Watch.", "skills": ["missing"], "tools": []})
        with self.assertRaises(ValueError):
            create_agent(self.fleet, {"id": "rivet-other", "app_id": "missing", "display_name": "Other", "description": "Other.", "instructions": "Watch.", "skills": [], "tools": []})
        names = [agent["id"] for agent in snapshot(self.fleet)["agents"]]
        self.assertIn("rivet-watch", names)

    def test_retired_sonnet_is_called_as_sonnet_5_5_without_temperature(self):
        import urllib.request
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"content":[{"type":"text","text":"ok"}],"stop_reason":"end_turn"}'

        def fake_urlopen(req, timeout=0):
            captured["body"] = json.loads(req.data.decode())
            captured["timeout"] = timeout
            return Response()

        original = urllib.request.urlopen
        urllib.request.urlopen = fake_urlopen
        try:
            self.fleet._anthropic("system", [], [{"role": "user", "content": "hi"}], "sk-test", model="claude-sonnet-4-5", max_tokens=128)
        finally:
            urllib.request.urlopen = original
        self.assertEqual(captured["body"]["model"], "claude-sonnet-5-5")
        self.assertNotIn("temperature", captured["body"])
        self.assertEqual(captured["body"]["output_config"], {"effort": "medium"})

    def test_skill_script_receives_only_its_declared_secret(self):
        import os
        from fleet.skill_runner import run_skill_script

        previous_boot = os.environ.get("JOPS_BOOTSTRAP_KEY")
        previous_git = os.environ.get("GIT_TOKEN")
        os.environ["JOPS_BOOTSTRAP_KEY"] = "bootstrap-should-not-appear"
        os.environ["GIT_TOKEN"] = "parent-should-not-appear"
        try:
            create_skill(
                self.fleet,
                "git-reader",
                "---\nname: git-reader\ndescription: Read a repository.\nsecrets:\n  - GIT_TOKEN\n---\n\n# Git reader\n",
                secrets={"GIT_TOKEN": "ghp_skill_secret"},
                script=(
                    "import os\n"
                    "print('git', 'present' if os.environ.get('GIT_TOKEN') == 'ghp_skill_secret' else 'missing')\n"
                    "print('boot', os.environ.get('JOPS_BOOTSTRAP_KEY', 'absent'))\n"
                    "print('other', 'present' if os.environ.get('OTHER_SECRET') == 'not-for-this-skill' else 'missing')\n"
                    "print('render', os.environ.get('render_token', 'absent'))\n"
                ),
            )
            self.fleet.put_secret("OTHER_SECRET", "not-for-this-skill")
            self.fleet.put_secret("render_token", "rnd_should_not_leak")
            result = run_skill_script(self.fleet, "git-reader")
        finally:
            if previous_boot is None:
                os.environ.pop("JOPS_BOOTSTRAP_KEY", None)
            else:
                os.environ["JOPS_BOOTSTRAP_KEY"] = previous_boot
            if previous_git is None:
                os.environ.pop("GIT_TOKEN", None)
            else:
                os.environ["GIT_TOKEN"] = previous_git
        self.assertTrue(result["ok"], result["output"])
        self.assertIn("git present", result["output"])
        self.assertNotIn("ghp_skill_secret", result["output"])
        self.assertIn("boot absent", result["output"])
        self.assertIn("other present", result["output"])
        self.assertIn("render absent", result["output"])
        self.assertNotIn("ghp_skill_secret", json.dumps(snapshot(self.fleet)))
        with self.assertRaises(ValueError):
            create_skill(
                self.fleet,
                "too-much",
                "---\nname: too-much\ndescription: Tries to take the bootstrap key.\nsecrets:\n  - JOPS_BOOTSTRAP_KEY\n---\n\n# No\n",
            )

    def test_qa_receives_every_saved_variable(self):
        import os
        from fleet.vault import upsert_variable

        self.fleet.put_secret("render_token", "rnd_should_not_leak")
        saved = upsert_variable(self.fleet, "STRIPE_SECRET_KEY", "sk_test_should_not_leak")
        upsert_variable(self.fleet, "RESEND_API_KEY", "re_should_not_leak")
        self.assertFalse(saved["conflict_warning"])
        self.assertNotIn("STRIPE_SECRET_KEY", os.environ)
        app = self.fleet.get_app("rivet")
        app["suite_command"] = (
            "python3 -c 'import os; "
            "print(os.environ.get(\"STRIPE_SECRET_KEY\", \"absent\")); "
            "print(\"resend\", \"present\" if os.environ.get(\"RESEND_API_KEY\") == \"re_should_not_leak\" else \"missing\"); "
            "print(\"render\", os.environ.get(\"render_token\", \"absent\"))'"
        )
        app["suite_cwd"] = self.tmp.name
        app.pop("qa_secrets", None)
        self.fleet.save_app(app)
        result = self.fleet.run_qa("rivet")
        self.assertTrue(result["passed"], result["output"])
        self.assertIn("[redacted]", result["output"])
        self.assertIn("resend present", result["output"])
        self.assertNotIn("sk_test_should_not_leak", result["output"])
        self.assertNotIn("re_should_not_leak", result["output"])
        self.assertIn("render absent", result["output"])
        self.assertNotIn("sk_test_should_not_leak", json.dumps(snapshot(self.fleet)))
        with self.assertRaises(ValueError):
            upsert_variable(self.fleet, "stripe_secret_key", "nope")

    def test_a_chat_keeps_the_transcript_across_turns(self):
        created = create_chat_session(self.fleet, "rivet-coder")
        post_session_message(self.fleet, created["id"], "The code word is apple.")
        post_session_message(self.fleet, created["id"], "What was the code word?")
        session = next(row for row in snapshot(self.fleet)["sessions"] if row["id"] == created["id"])
        shown = session["display_messages"]
        self.assertEqual([item["type"] for item in shown], ["user", "assistant", "user", "assistant"])
        self.assertIn("apple", shown[0]["text"])
        self.assertIn("What was the code word?", shown[2]["text"])

    def test_a_tool_round_stays_on_the_transcript(self):
        from fleet.turn import apply_model_turn, display_messages, messages_for_model

        transcript = [{"id": "u1", "role": "user", "content": "edit the note"}]

        def execute(name, tool_input):
            self.assertEqual(name, "file_editor")
            return {"ok": True, "output": "done"}

        transcript, again = apply_model_turn(
            transcript,
            [{"type": "tool_use", "id": "tool-1", "name": "file_editor", "input": {"path": "fix.txt"}}],
            "tool_use",
            execute,
        )
        self.assertTrue(again)
        sent = messages_for_model(transcript)
        self.assertEqual(sent[1]["content"][0]["type"], "tool_use")
        self.assertEqual(sent[2]["content"][0]["type"], "tool_result")
        self.assertIn("done", sent[2]["content"][0]["content"])
        transcript, again = apply_model_turn(
            transcript,
            [{"type": "text", "text": "Edited fix.txt."}],
            "end_turn",
            execute,
        )
        self.assertFalse(again)
        shown = display_messages(transcript)
        self.assertEqual([item["type"] for item in shown], ["user", "tool", "assistant"])
        self.assertEqual(shown[1]["title"], "file_editor")
        self.assertEqual(shown[1]["tool_input"]["path"], "fix.txt")
        self.assertIn("done", shown[1]["text"])
        followup = messages_for_model(transcript + [{"id": "u2", "role": "user", "content": "What file?"}])
        self.assertEqual(followup[0]["content"], "edit the note")
        self.assertEqual(followup[-1]["content"], "What file?")

    def test_a_session_uses_the_agent_you_pick(self):
        app = self.fleet.get_app("rivet")
        app["suite_command"] = "python3 -c 'print(\"suite-ok\")'"
        app["suite_cwd"] = self.tmp.name
        self.fleet.save_app(app)
        created = create_chat_session(self.fleet, "rivet-coder")
        reply = post_session_message(self.fleet, created["id"], "Run the regression suite for Rivet")
        self.assertNotIn("suite-ok", reply["answer"])
        self.assertEqual(snapshot(self.fleet)["qa_runs"], [])
        self.assertEqual(snapshot(self.fleet)["sessions"][0]["title"], "Run the regression suite for Rivet")
        moved = set_session_agent(self.fleet, created["id"], "rivet-qa")
        self.assertEqual(moved["agent_id"], "rivet-qa")
        from fleet.console import delete_chat_session
        delete_chat_session(self.fleet, created["id"])
        self.assertEqual(snapshot(self.fleet)["sessions"], [])
        self.assertFalse(any(row["scope"] == f"chat:{created['id']}" for row in snapshot(self.fleet)["messages"]))
        with self.assertRaises(ValueError):
            delete_chat_session(self.fleet, created["id"])

    def test_webhook_starts_a_session_for_the_chosen_agent(self):
        self.fleet.put_secret("STRIPE_SECRET_KEY", "sk_test_should_not_leak")
        created = create_webhook(
            self.fleet,
            "New Relic alerts",
            "rivet-qa",
            "Alert: {{ payload.condition_name }}\n{{ payload }}",
        )
        hook = created["webhook"]
        self.assertFalse(hook["enabled"])
        self.assertNotIn(created["token"], json.dumps(snapshot(self.fleet)))
        self.assertNotIn("token_hash", json.dumps(snapshot(self.fleet)["webhooks"]))
        off_status, off = receive(self.fleet, hook["id"], created["token"], {"condition_name": "error rate"})
        self.assertEqual(off_status, 410)
        self.assertEqual(snapshot(self.fleet)["sessions"], [])
        bad_status, _bad = receive(self.fleet, hook["id"], "wrong", {"condition_name": "error rate"})
        self.assertEqual(bad_status, 401)
        update_webhook(self.fleet, hook["id"], {"enabled": True})
        status, body = receive(
            self.fleet,
            hook["id"],
            created["token"],
            {"condition_name": "error rate", "note": "sk_test_should_not_leak"},
        )
        self.assertEqual(status, 202)
        snap = snapshot(self.fleet)
        session = snap["sessions"][0]
        self.assertEqual(session["agent_id"], "rivet-qa")
        self.assertEqual(session["title"], "New Relic alerts")
        user = next(row for row in snap["messages"] if row["scope"] == f"chat:{session['id']}" and row["role"] == "user")
        self.assertIn("Alert: error rate", user["body"])
        self.assertNotIn("sk_test_should_not_leak", user["body"])
        self.assertNotIn("sk_test_should_not_leak", snap["deliveries"][0]["body"])
        rotated = rotate_token(self.fleet, hook["id"])
        stale, _stale = receive(self.fleet, hook["id"], created["token"], {"condition_name": "again"})
        self.assertEqual(stale, 401)
        fresh, _fresh = receive(self.fleet, hook["id"], rotated["token"], {"condition_name": "again"})
        self.assertEqual(fresh, 202)
        rendered = render_message("{{ payload.items[0].id }}", {"items": [{"id": "abc"}]}, hook)
        self.assertEqual(rendered, "abc")

    def test_skills_are_tools_and_stay_out_of_the_prompt(self):
        from fleet.loop import build_turn
        marker = "REFERENCE_ONLY_MARKER"
        self.fleet.save_skill(
            "watch",
            "---\nname: watch\ndescription: Read one catalog step.\n---\n\n# Watch\n\n"
            "Open the reference file before deciding a step failed.\n\n"
            f"{marker}\n",
        )
        with self.fleet._conn() as conn:
            conn.execute(
                "INSERT INTO skill_files(skill_name, path, content) VALUES(?,?,?)",
                ("watch", "references/resource.md", "The long reference. " + marker),
            )
        agent = {"instructions": "Watch the app.", "skills": ["watch"], "tools": ["logs"], "app_id": "rivet"}
        system, tools = build_turn(self.fleet, agent)
        names = [item["name"] for item in tools]
        self.assertIn("skill_watch", names)
        self.assertIn("skill_resource", names)
        self.assertNotIn("bash", names)
        self.assertNotIn(marker, system)
        self.assertIn("Read one catalog step.", system)
        loaded = self.fleet.execute_tool("skill_watch", {}, agent)
        self.assertIn(marker, loaded["output"])
        self.assertIn("references/resource.md", loaded["output"])
        listed = self.fleet.execute_tool("skill_resource", {"skill_name": "watch", "action": "list"}, agent)
        self.assertIn("references/resource.md", listed["output"])
        opened = self.fleet.execute_tool(
            "skill_resource",
            {"skill_name": "watch", "action": "resource", "path": "references/resource.md"},
            agent,
        )
        self.assertIn(marker, opened["output"])

    def test_tools_come_from_one_registry(self):
        from fleet.tools import catalog, names, schemas_for
        self.assertEqual(names(), ("bash", "file_editor", "qa", "deploy", "github_issue", "logs", "agent_manager", "execute_sql", "slack"))
        offered = schemas_for({"qa", "bash"})
        self.assertEqual([item["name"] for item in offered], ["bash", "qa"])
        self.assertIn("description", offered[0]["input_schema"]["properties"]["command"])
        snap = snapshot(self.fleet)
        self.assertEqual([item["name"] for item in snap["tools"]], list(names()))
        self.assertEqual(snap["tool_choices"], list(names()))
        agent = self.fleet.get_agent("rivet-qa")
        with self.assertRaises(KeyError):
            self.fleet.execute_tool("not_a_tool", {}, agent)

    def test_checkout_logs_and_github_issues_are_agent_tools(self):
        from fleet.core import attach_checkout
        from fleet.logs import steps_from_text

        repo = Path(self.tmp.name) / "rivet"
        repo.mkdir()
        self.fleet.bash("git init && git checkout -B master", str(repo))
        attached = attach_checkout(self.fleet, "rivet", repo)
        self.assertTrue(attached["attached"])
        status = self.fleet.bash("git status --short", attached["path"])
        self.assertTrue(status["ok"], status["output"])
        self.assertEqual(self.fleet.get_app("rivet")["checkout"], attached["path"])

        counted = steps_from_text(
            [{"workflow": "quote_page", "step": "page_rendered", "owner": "get-work-item-quote", "failure": "blank"}],
            '{"workflow":"quote_page","step":"page_rendered","outcome":"failed","error":"blank page"}\n',
        )
        self.assertEqual(counted[0]["failed"], 1)
        self.assertEqual(counted[0]["last_error"], "blank page")
        agent = self.fleet.get_agent("rivet-coder")
        breakdown = self.fleet.execute_tool("logs", {}, agent)
        self.assertIn("quote_page", json.dumps(breakdown["steps"]))
        self.assertFalse(breakdown["ok"])
        self.assertTrue(any("NETLIFY_TOKEN" in note for note in breakdown["notes"]))
        self.assertTrue(any("RENDER_SERVICE" in note for note in breakdown["notes"]))
        from fleet import logs as logs_mod
        from fleet.credentials import classify_http, record
        self.assertEqual(classify_http(401), "rejected")
        self.fleet.put_secret("NETLIFY_TOKEN", "expired-token")
        self.fleet.put_secret("RENDER_TOKEN", "expired-token")
        self.fleet.put_secret("RENDER_SERVICE", "srv_expired")
        original = logs_mod._get
        logs_mod._get = lambda url, token: (401, "no")
        try:
            refused = logs_mod.breakdown(self.fleet, "rivet")
        finally:
            logs_mod._get = original
        self.assertFalse(refused["ok"])
        self.assertIn("rejected", refused["output"])
        self.assertEqual(refused["steps"][0]["ok"], 0)
        record(self.fleet, "github:rivet", "Rivet GitHub", "rejected", "GitHub rejected GITHUB_TOKEN (HTTP 401).")
        self.assertEqual(snapshot(self.fleet)["products"][0]["health"], "attention")
        from fleet.vault import platform_secret, user_variables
        self.fleet.put_secret("GITHUB_TOKEN", "ghp_upper")
        self.fleet.put_secret("NETLIFY_TOKEN", "nfp_upper")
        self.fleet.put_secret("RENDER_TOKEN", "rnd_upper")
        self.fleet.put_secret("RENDER_SERVICE", "srv_upper")
        self.assertEqual(platform_secret(self.fleet, "github_token"), "ghp_upper")
        self.assertEqual(platform_secret(self.fleet, "render_service"), "srv_upper")
        granted = user_variables(self.fleet)
        for name in ("GITHUB_TOKEN", "NETLIFY_TOKEN", "RENDER_TOKEN", "RENDER_SERVICE"):
            self.assertNotIn(name, granted)

        created = self.fleet.execute_tool("github_issue", {"action": "create", "title": "Deposit stayed quoted", "body": "card succeeded"}, agent)
        self.assertTrue(created["ok"])
        listed = self.fleet.execute_tool("github_issue", {"action": "list"}, agent)
        self.assertEqual(listed["issues"][0]["title"], "Deposit stayed quoted")
        self.assertIsInstance(self.fleet._github_for_app(self.fleet.get_app("rivet")), MemoryGitHub)

        bare = Fleet(Path(self.tmp.name) / "live.sqlite", "test-bootstrap-key")
        seed_rivet(bare, Path(__file__).resolve().parents[1] / "apps" / "rivet" / "app.json", Path(__file__).resolve().parents[1] / "skills")
        bare.put_secret("github_token", "ghp_test_value_should_not_leak")
        self.assertIsInstance(bare._github_for_app(bare.get_app("rivet")), LiveGitHub)

    def test_production_checkout_follows_the_remote_tip(self):
        from fleet.core import cut_issue_branch, sync_production_checkout

        def git(command: str, cwd: Path) -> str:
            proc = subprocess.run(["bash", "-lc", command], cwd=cwd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            return (proc.stdout + proc.stderr).strip()

        remote = Path(self.tmp.name) / "remote.git"
        seed = Path(self.tmp.name) / "seed"
        dirty = Path(self.tmp.name) / "dirty"
        remote.mkdir()
        seed.mkdir()
        dirty.mkdir()
        (dirty / "local-only.txt").write_text("not production")
        git("git init --bare -b master", remote)
        git(
            "git init && git checkout -B master && "
            "echo live > app.txt && git add app.txt && "
            "git -c user.email=t@example.com -c user.name=test commit -m live && "
            f"git remote add origin {remote} && git push origin master",
            seed,
        )
        app = self.fleet.get_app("rivet")
        app["git_remote"] = str(remote)
        app["default_branch"] = "master"
        app["checkout"] = str(dirty)
        self.fleet.save_app(app)
        checkouts = Path(self.tmp.name) / "checkouts"
        synced = sync_production_checkout(self.fleet, "rivet", checkouts)
        self.assertTrue(synced["aligned"], synced)
        self.assertEqual(Path(synced["path"]).resolve(), (checkouts / "rivet").resolve())
        self.assertEqual((Path(synced["path"]) / "app.txt").read_text().strip(), "live")
        self.assertEqual((dirty / "local-only.txt").read_text(), "not production")
        git(
            "echo shipped > app.txt && git add app.txt && "
            "git -c user.email=t@example.com -c user.name=test commit -m shipped && git push origin master",
            seed,
        )
        again = sync_production_checkout(self.fleet, "rivet", checkouts)
        self.assertEqual((Path(again["path"]) / "app.txt").read_text().strip(), "shipped")
        cut = cut_issue_branch(again["path"], "jops/issue-9", "master", None)
        self.assertTrue(cut["ok"], cut["output"])
        self.assertEqual(git("git rev-parse --abbrev-ref HEAD", Path(again["path"])), "jops/issue-9")
        self.assertEqual(git("git rev-parse HEAD", Path(again["path"])), git("git rev-parse master", seed))

    def test_database_read_is_select_only_and_hides_the_url(self):
        from fleet.loop import build_turn
        from fleet.sql_read import validate_sql
        refused, reason = validate_sql("DELETE FROM work_items")
        self.assertFalse(refused)
        self.assertIn("DELETE", reason)
        allowed, _ = validate_sql("SELECT id, op_status FROM work_items WHERE id = 2018")
        self.assertTrue(allowed)
        agent = self.fleet.get_agent("rivet-coder")
        missing = self.fleet.execute_tool("execute_sql", {"sql": "SELECT 1"}, agent)
        self.assertFalse(missing["ok"])
        self.assertIn("SUPABASE_DB_URL", missing["output"])
        self.fleet.put_secret("SUPABASE_DB_URL", "postgresql://user:secret-pass@db.example:5432/postgres")
        stacked = self.fleet.execute_tool("execute_sql", {"sql": "SELECT 1; DELETE FROM work_items"}, agent)
        self.assertFalse(stacked["ok"])
        self.assertNotIn("secret-pass", stacked["output"])
        system, tools = build_turn(self.fleet, agent)
        self.assertIn("skill_database_read", [item["name"] for item in tools])
        self.assertIn("execute_sql", [item["name"] for item in tools])
        self.assertNotIn("secret-pass", system)
        loaded = self.fleet.execute_tool("skill_database_read", {}, agent)
        self.assertIn("references/work-items.md", loaded["output"])

    def test_google_sign_in_accepts_only_the_allowed_account(self):
        import time

        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
        from fleet.google_auth import accept_claims, issue_session, read_session, safe_next, verify_id_token

        self.assertEqual(accept_claims({
            "iss": "https://accounts.google.com",
            "aud": "client",
            "exp": int(time.time()) + 60,
            "email": "Jonathanlapinsky1@gmail.com",
            "email_verified": True,
        }, "client", {"jonathanlapinsky1@gmail.com"}), "jonathanlapinsky1@gmail.com")
        with self.assertRaises(ValueError):
            accept_claims({
                "iss": "https://accounts.google.com", "aud": "client", "exp": int(time.time()) + 60,
                "email": "other@gmail.com", "email_verified": True,
            }, "client", {"jonathanlapinsky1@gmail.com"})
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        header = _b64(json.dumps({"alg": "RS256", "kid": "test"}).encode())
        body = _b64(json.dumps({
            "iss": "https://accounts.google.com", "aud": "client", "exp": int(time.time()) + 60,
            "email": "jonathanlapinsky1@gmail.com", "email_verified": True,
        }).encode())
        signing = f"{header}.{body}".encode()
        signature = key.sign(signing, padding.PKCS1v15(), hashes.SHA256())
        token = signing.decode() + "." + _b64(signature)
        numbers = key.public_key().public_numbers()
        jwks = {"keys": [{"kid": "test", "n": _b64(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")), "e": _b64(numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big"))}]}
        self.assertEqual(verify_id_token(token, jwks, "client", {"jonathanlapinsky1@gmail.com"}), "jonathanlapinsky1@gmail.com")
        session = issue_session(self.fleet, "jonathanlapinsky1@gmail.com")
        self.assertEqual(read_session(self.fleet, session), "jonathanlapinsky1@gmail.com")
        flipped = session[:-1] + ("A" if session[-1] != "A" else "B")
        self.assertIsNone(read_session(self.fleet, flipped))
        self.assertEqual(safe_next("https://evil.example"), "/")
        self.assertEqual(safe_next("/sessions"), "/sessions")

    def test_general_chat_creates_an_agent_and_the_product_agents_cannot(self):
        from fleet.loop import build_turn
        general = self.fleet.get_agent("general")
        coder = self.fleet.get_agent("rivet-coder")
        qa = self.fleet.get_agent("rivet-qa")
        self.assertEqual(general["skills"], ["agent-creator", "skill-creator"])
        self.assertEqual(general["tools"], ["agent_manager"])
        self.assertNotIn("agent_manager", coder["tools"])
        self.assertNotIn("agent-creator", coder["skills"])
        self.assertNotIn("agent_manager", qa["tools"])
        missing = self.fleet.execute_tool("agent_manager", {
            "action": "create",
            "name": "rivet-research",
            "instructions": "Research a failed Rivet step.",
        }, general)
        self.assertFalse(missing["ok"])
        self.assertIn("display_name", missing["output"])
        self.assertIn("description", missing["output"])
        created = self.fleet.execute_tool("agent_manager", {
            "action": "create",
            "name": "rivet-research",
            "display_name": "Rivet Research",
            "description": "Read logs and the database for a failed Rivet step.",
            "instructions": "Research a failed Rivet step. Read logs, then the database.",
            "skills": '["database-read"]',
            "tools": '["logs", "execute_sql"]',
        }, general)
        self.assertTrue(created["ok"], created["output"])
        self.assertEqual(created["output"]["skills"], ["database-read"])
        self.assertEqual(created["output"]["temperature"], 0.7)
        self.assertEqual(created["output"]["department"], "General")
        updated = self.fleet.execute_tool("agent_manager", {
            "action": "update",
            "agent_id": "rivet-research",
            "instructions": "Research a failed Rivet step. Open the database-read skill before writing SQL.",
        }, general)
        self.assertTrue(updated["ok"], updated["output"])
        self.assertEqual(updated["output"]["tools"], ["logs", "execute_sql"])
        self.assertEqual(updated["output"]["display_name"], "Rivet Research")
        self.assertIn("database-read skill", updated["output"]["instructions"])
        system, tools = build_turn(self.fleet, general)
        coder_system, coder_tools = build_turn(self.fleet, coder)
        self.assertIn("skill_agent_creator", [item["name"] for item in tools])
        self.assertIn("agent_manager", [item["name"] for item in tools])
        self.assertNotIn("agent_manager", [item["name"] for item in coder_tools])
        self.assertNotIn("skill_agent_creator", [item["name"] for item in coder_tools])
        self.assertNotIn("Grant the smallest set of tools", system)
        self.assertNotIn("Grant the smallest set of tools", coder_system)
        loaded = self.fleet.execute_tool("skill_agent_creator", {}, general)
        self.assertIn("references/prompt.md", loaded["output"])
        guide = self.fleet.execute_tool("skill_resource", {"skill_name": "agent-creator", "action": "resource", "path": "references/prompt.md"}, general)
        self.assertIn("Grant the smallest set of tools", guide["output"])
        self.assertIn("skill_skill_creator", [item["name"] for item in tools])
        created_skill = self.fleet.execute_tool("skill_resource", {
            "skill_name": "git-reader",
            "action": "create_skill",
            "content": "---\nname: git-reader\ndescription: Read git history.\n---\n\n# Git reader\n",
        }, general)
        self.assertTrue(created_skill["ok"], created_skill["output"])
        written = self.fleet.execute_tool("skill_resource", {
            "skill_name": "git-reader",
            "action": "write",
            "path": "references/notes.md",
            "content": "Read the log before the diff.",
        }, general)
        self.assertTrue(written["ok"], written["output"])
        refused = self.fleet.execute_tool("skill_resource", {
            "skill_name": "other",
            "action": "create_skill",
            "content": "---\nname: other\ndescription: No.\n---\n\n# No\n",
        }, coder)
        self.assertFalse(refused["ok"])
        self.assertIn("skill-creator", refused["output"])
        opened = self.fleet.execute_tool("skill_resource", {"skill_name": "git-reader", "action": "resource", "path": "SKILL.md"}, general)
        self.assertTrue(opened["ok"], opened["output"])
        self.assertNotIn("git-reader", general.get("skills") or [])
        self.fleet.execute_tool("agent_manager", {
            "action": "update",
            "agent_id": "general",
            "skills": '["agent-creator", "skill-creator", "database-read"]',
        }, general)
        self.assertIn("database-read", general["skills"])

    def test_jarvis_is_a_second_product_and_does_not_use_rivet_render(self):
        from fleet.core import seed_jarvis
        from fleet.credentials import render_service_id, slack_bot_token
        root = Path(__file__).resolve().parents[1]
        seed_jarvis(self.fleet, root / "apps" / "jarvis" / "app.json", root / "skills")
        app = self.fleet.get_app("jarvis")
        self.assertEqual(app["coder_agent"], "jarvis-coder")
        self.assertEqual(self.fleet.get_agent("jarvis-reviewer")["tools"], ["logs", "slack"])
        self.assertEqual(self.fleet.get_agent("jarvis-reviewer")["model"], "claude-haiku-5-5")
        self.assertEqual(self.fleet.get_agent("jarvis-coder")["model"], "claude-sonnet-5-5")
        self.assertIn("PYTHONPATH=jarvis-backend", app["suite_command"])
        self.assertIn("python3 -m pytest", app["suite_command"])
        self.fleet.put_secret("RENDER_SERVICE", "srv_rivet")
        self.fleet.put_secret("SLACK_USER_TOKEN", "xoxp-jonathan")
        self.assertEqual(render_service_id(self.fleet, app), "")
        self.assertEqual(slack_bot_token(self.fleet), "")
        opened = self.fleet.ingest_log({
            "app_id": "jarvis",
            "workflow": "operations",
            "step": "job_failed",
            "outcome": "failed",
            "error": "sync_team2_queue_to_board() got an unexpected keyword argument",
        })
        self.assertTrue(opened["opened"])
        self.assertIn("job_failed", opened["issue"]["title"])
        preflight = self.fleet.ingest_log({
            "app_id": "jarvis",
            "workflow": "operations",
            "step": "preflight_failed",
            "outcome": "failed",
            "error": "Pre-Flight Check: Google OAuth: refresh failed",
        })
        self.assertTrue(preflight["opened"])
        self.assertIn("preflight_failed", preflight["issue"]["title"])
        self.assertIn("renewed", preflight["issue"]["body"])
        refused = self.fleet.execute_tool("slack", {}, self.fleet.get_agent("jarvis-reviewer"))
        self.assertFalse(refused["ok"])
        self.assertIn("SLACK_BOT_TOKEN", refused["output"])

    def test_a_slack_thread_is_not_kept_on_the_issue(self):
        from fleet.watch import issue_summary, scrub_saved_threads
        summary = issue_summary(
            {"what_happened": "Jarvis asked the room what to do.", "what_the_job_required": "Hand off the decision."},
            "C0CGPR02SAF",
            "1.1",
        )
        self.assertNotIn("Thread:", summary)
        self.assertNotIn("customer", summary)
        opened = self.fleet.report_issue("rivet", "Jarvis missed", summary + "\n\nThread:\nAcme said the invoice is 4491")
        self.assertIn("4491", opened["body"])
        scrub_saved_threads(self.fleet)
        stored = self.fleet.get_issue(opened["id"])["body"]
        self.assertNotIn("4491", stored)
        self.assertNotIn("4491", snapshot(self.fleet)["issues"][0]["body"])
        remote = self.fleet._github_override.issues[0]["body"]
        self.assertNotIn("4491", remote)

    def test_an_existing_pull_is_reused_and_a_pytest_blocker_resumes(self):
        from fleet.core import MemoryGitHub, resume_pytest_blocked
        github = MemoryGitHub()
        first = github.open_pull("jlapinsky1/Jarvis", "Fix", "jops/issue-123", "master", "body")
        second = github.open_pull("jlapinsky1/Jarvis", "Fix again", "jops/issue-123", "master", "body")
        self.assertEqual(second["number"], first["number"])
        self.assertEqual(len(github.pulls), 1)
        app = self.fleet.get_app("rivet")
        app["suite_command"] = "python3 -c 'import sys; sys.exit(0)'"
        app["suite_cwd"] = self.tmp.name
        app["checkout"] = None
        app["coder_edits"] = False
        self.fleet.save_app(app)
        issue = self.fleet.report_issue("rivet", "Jarvis missed", "review")
        self.fleet.set_stage(issue["id"], "in_progress")
        with self.fleet._conn() as conn:
            conn.execute(
                "INSERT INTO qa_runs(app_id, issue_id, passed, output) VALUES(?,?,?,?)",
                ("rivet", issue["id"], 0, "/opt/render/project/src/.venv/bin/python3: No module named pytest"),
            )
        other = self.fleet.report_issue("rivet", "A real failure", "review")
        self.fleet.set_stage(other["id"], "in_progress")
        with self.fleet._conn() as conn:
            conn.execute(
                "INSERT INTO qa_runs(app_id, issue_id, passed, output) VALUES(?,?,?,?)",
                ("rivet", other["id"], 0, "AssertionError"),
            )
        missing = self.fleet.report_issue("rivet", "Suite path", "review")
        self.fleet.set_stage(missing["id"], "in_progress")
        with self.fleet._conn() as conn:
            conn.execute(
                "INSERT INTO qa_runs(app_id, issue_id, passed, output) VALUES(?,?,?,?)",
                ("rivet", missing["id"], 0, "ERROR: file or directory not found: jarvis-backend/tests/test_slack_identity.py"),
            )
        resume_pytest_blocked(self.fleet)
        self.assertEqual(self.fleet.get_issue(issue["id"])["stage"], "closed")
        self.assertEqual(self.fleet.get_issue(missing["id"])["stage"], "closed")
        self.assertEqual(self.fleet.get_issue(other["id"])["stage"], "in_progress")

    def test_qa_uses_the_checkout_when_the_catalog_cwd_is_dot(self):
        from fleet.core import seed_jarvis
        marker = Path(self.tmp.name) / "marker"
        marker.write_text("here")
        app = self.fleet.get_app("rivet")
        app["checkout"] = self.tmp.name
        app["suite_cwd"] = "."
        app["suite_command"] = "python3 -c 'import pathlib,sys; sys.exit(0 if pathlib.Path(\"marker\").exists() else 1)'"
        self.fleet.save_app(app)
        result = self.fleet.run_qa("rivet")
        self.assertTrue(result["passed"], result["output"])
        root = Path(__file__).resolve().parents[1]
        seed_jarvis(self.fleet, root / "apps" / "jarvis" / "app.json", root / "skills")
        jarvis = self.fleet.get_app("jarvis")
        jarvis["checkout"] = self.tmp.name
        jarvis["suite_cwd"] = "."
        self.fleet.save_app(jarvis)
        seed_jarvis(self.fleet, root / "apps" / "jarvis" / "app.json", root / "skills")
        kept = self.fleet.get_app("jarvis")
        self.assertEqual(kept["checkout"], self.tmp.name)
        self.assertEqual(kept["suite_cwd"], self.tmp.name)

    def test_a_failed_suite_is_handed_back_to_the_coder(self):
        prompts = []
        app = self.fleet.get_app("rivet")
        app["coder_edits"] = True
        app["checkout"] = None
        app["suite_cwd"] = self.tmp.name
        app["suite_command"] = "python3 -c 'import sys; sys.exit(1)'"
        self.fleet.save_app(app)
        self.fleet.put_secret("ANTHROPIC_API_KEY", "test-key")

        def run_agent(agent_id, message, scripted_calls=None):
            prompts.append(message)
            if len(prompts) > 1:
                current = self.fleet.get_app("rivet")
                current["suite_command"] = "python3 -c 'import sys; sys.exit(0)'"
                self.fleet.save_app(current)
            return {"message": "edited"}

        self.fleet.run_agent = run_agent
        issue = self.fleet.report_issue("rivet", "Jarvis missed", "review")
        result = self.fleet.run_coder(issue["id"])
        self.assertEqual(len(prompts), 2)
        self.assertIn("QA failed", prompts[1])
        self.assertTrue(result["deployed"], result)
        comments = [row["body"] for row in self.fleet._github_override.comments]
        self.assertIn("QA failed. The coder gets another pass.", comments)

    def test_a_clean_tree_closes_the_issue_instead_of_sitting_open(self):
        origin = Path(self.tmp.name) / "origin.git"
        work = Path(self.tmp.name) / "work"
        subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
        subprocess.run(["git", "init", "-b", "master", str(work)], check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=work, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=work, check=True)
        (work / "a.txt").write_text("a")
        subprocess.run(["git", "add", "a.txt"], cwd=work, check=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=work, check=True, capture_output=True)
        subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=work, check=True)
        subprocess.run(["git", "push", "-u", "origin", "master"], cwd=work, check=True, capture_output=True)
        app = self.fleet.get_app("rivet")
        app["coder_edits"] = True
        app["checkout"] = str(work)
        app["suite_cwd"] = str(work)
        app["suite_command"] = "python3 -c 'import sys; sys.exit(0)'"
        app["default_branch"] = "master"
        self.fleet.save_app(app)
        self.fleet.put_secret("ANTHROPIC_API_KEY", "test-key")
        self.fleet.run_agent = lambda agent_id, message, scripted_calls=None: {"message": "Already covered on master."}
        issue = self.fleet.report_issue("rivet", "Jarvis missed", "review")
        result = self.fleet.run_coder(issue["id"])
        self.assertTrue(result.get("closed"), result)
        self.assertFalse(result["deployed"])
        self.assertEqual(self.fleet.get_issue(issue["id"])["stage"], "closed")
        comments = [row["body"] for row in self.fleet._github_override.comments]
        self.assertTrue(any("already covers this issue" in body for body in comments))
        self.assertTrue(any("Already covered on master." in body for body in comments))
        closed = [row for row in self.fleet._github_override.issues if row["number"] == issue["github_number"]]
        self.assertEqual(closed[0]["state"], "closed")

    def test_a_merged_change_is_explained_on_the_issue(self):
        origin = Path(self.tmp.name) / "origin.git"
        work = Path(self.tmp.name) / "work"
        subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
        subprocess.run(["git", "init", "-b", "master", str(work)], check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=work, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=work, check=True)
        (work / "a.txt").write_text("a")
        subprocess.run(["git", "add", "a.txt"], cwd=work, check=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=work, check=True, capture_output=True)
        subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=work, check=True)
        subprocess.run(["git", "push", "-u", "origin", "master"], cwd=work, check=True, capture_output=True)
        app = self.fleet.get_app("rivet")
        app["coder_edits"] = True
        app["checkout"] = str(work)
        app["suite_cwd"] = str(work)
        app["suite_command"] = "python3 -c 'import sys; sys.exit(0)'"
        app["default_branch"] = "master"
        self.fleet.save_app(app)
        issue = self.fleet.report_issue("rivet", "Preflight missed the Jira URL", "Jira check failed")
        branch = f"jops/issue-{issue['github_number']}"
        subprocess.run(["git", "checkout", "-b", branch], cwd=work, check=True, capture_output=True)
        (work / "tasks.py").write_text("jira_url = JIRA_SERVER_URL\n")
        subprocess.run(["git", "add", "tasks.py"], cwd=work, check=True)
        subprocess.run(
            ["git", "commit", "-m", "Accept JIRA_SERVER_URL in the preflight check."],
            cwd=work, check=True, capture_output=True,
        )
        result = self.fleet.run_coder(issue["id"])
        self.assertTrue(result["deployed"], result)
        resolution = self.fleet.get_issue(issue["id"])["resolution"]
        self.assertTrue(resolution.startswith("changed\n"), resolution)
        self.assertIn("JIRA_SERVER_URL", resolution)
        self.assertIn("tasks.py", resolution)

    def test_a_raw_report_keeps_a_plain_account_of_what_broke(self):
        from fleet.core import fill_problems
        body = (
            "The morning pre-flight check found a failure it could not repair.\n\n"
            '{"error": "Pre-Flight Check: Jira: Missing JIRA_URL, JIRA_EMAIL, or JIRA_API_TOKEN"}'
        )
        issue = self.fleet.report_issue("rivet", "operations: preflight_failed failed", body)
        self.assertEqual(fill_problems(self.fleet), 1)
        self.assertEqual(
            self.fleet.get_issue(issue["id"])["problem"],
            "Pre-Flight Check: Jira: Missing JIRA_URL, JIRA_EMAIL, or JIRA_API_TOKEN",
        )
        self.assertEqual(fill_problems(self.fleet), 0)

    def test_a_generic_commit_message_still_names_the_file(self):
        from fleet.core import _plain_change
        text = _plain_change(
            "commit: Apply the fix left uncommitted on this branch.\n"
            "diff --git a/jarvis-backend/tools/qrt_tools.py b/jarvis-backend/tools/qrt_tools.py\n"
        )
        self.assertEqual(text, "Files changed: jarvis-backend/tools/qrt_tools.py")

    def test_a_preflight_failure_stays_open_when_there_is_no_code_change(self):
        origin = Path(self.tmp.name) / "origin.git"
        work = Path(self.tmp.name) / "work"
        subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
        subprocess.run(["git", "init", "-b", "master", str(work)], check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=work, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=work, check=True)
        (work / "a.txt").write_text("a")
        subprocess.run(["git", "add", "a.txt"], cwd=work, check=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=work, check=True, capture_output=True)
        subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=work, check=True)
        subprocess.run(["git", "push", "-u", "origin", "master"], cwd=work, check=True, capture_output=True)
        app = self.fleet.get_app("rivet")
        app["coder_edits"] = True
        app["checkout"] = str(work)
        app["suite_cwd"] = str(work)
        app["suite_command"] = "python3 -c 'import sys; sys.exit(0)'"
        app["default_branch"] = "master"
        self.fleet.save_app(app)
        self.fleet.put_secret("ANTHROPIC_API_KEY", "test-key")
        self.fleet.run_agent = lambda agent_id, message, scripted_calls=None: {"message": "The refresh token has to be renewed."}
        issue = self.fleet.report_issue("rivet", "Pre-flight failed", "Google OAuth", step="preflight_failed")
        result = self.fleet.run_coder(issue["id"])
        self.assertFalse(result["deployed"])
        self.assertEqual(self.fleet.get_issue(issue["id"])["stage"], "in_progress")
        self.assertTrue(self.fleet.get_issue(issue["id"])["resolution"].startswith("human\n"))
        comments = [row["body"] for row in self.fleet._github_override.comments]
        self.assertTrue(any("still open" in body for body in comments))
        remote = [row for row in self.fleet._github_override.issues if row["number"] == issue["github_number"]]
        self.assertEqual(remote[0]["state"], "open")

    def test_uncommitted_edits_are_committed_before_qa_counts_them(self):
        from fleet.core import commit_worktree
        work = Path(self.tmp.name) / "work"
        work.mkdir()
        subprocess.run(["git", "init", "-b", "master"], cwd=work, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=work, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=work, check=True)
        (work / "a.txt").write_text("a")
        subprocess.run(["git", "add", "a.txt"], cwd=work, check=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=work, check=True, capture_output=True)
        subprocess.run(["git", "checkout", "-b", "jops/issue-122"], cwd=work, check=True, capture_output=True)
        (work / "a.txt").write_text("fixed")
        skipped = commit_worktree(str(work), "jops/issue-123")
        self.assertFalse(skipped["committed"])
        saved = commit_worktree(str(work), "jops/issue-122")
        self.assertTrue(saved["committed"], saved)
        self.assertEqual((work / "a.txt").read_text(), "fixed")
        subprocess.run(["git", "checkout", "master"], cwd=work, check=True, capture_output=True)
        (work / "a.txt").write_text("master")
        protected = commit_worktree(str(work), "master")
        self.assertFalse(protected["committed"])
        self.assertEqual((work / "a.txt").read_text(), "master")

    def test_a_no_commit_stop_is_resumed_once(self):
        from fleet.core import resume_pytest_blocked
        app = self.fleet.get_app("rivet")
        app["coder_edits"] = False
        app["checkout"] = None
        app["suite_cwd"] = self.tmp.name
        app["suite_command"] = "python3 -c 'import sys; sys.exit(0)'"
        self.fleet.save_app(app)
        once = self.fleet.report_issue("rivet", "Needs a commit", "review")
        self.fleet.set_stage(once["id"], "in_progress")
        twice = self.fleet.report_issue("rivet", "Already retried", "review")
        self.fleet.set_stage(twice["id"], "in_progress")
        note = "QA passed. The coder made no commit, so nothing was merged."
        with self.fleet._conn() as conn:
            conn.execute(
                "INSERT INTO qa_runs(app_id, issue_id, passed, output) VALUES(?,?,?,?)",
                ("rivet", once["id"], 0, note),
            )
            conn.execute(
                "INSERT INTO qa_runs(app_id, issue_id, passed, output) VALUES(?,?,?,?)",
                ("rivet", twice["id"], 0, note),
            )
            conn.execute(
                "INSERT INTO qa_runs(app_id, issue_id, passed, output) VALUES(?,?,?,?)",
                ("rivet", twice["id"], 0, note),
            )
            conn.execute(
                "INSERT INTO qa_runs(app_id, issue_id, passed, output) VALUES(?,?,?,?)",
                ("rivet", twice["id"], 0, note),
            )
        resume_pytest_blocked(self.fleet)
        self.assertEqual(self.fleet.get_issue(once["id"])["stage"], "closed")
        self.assertEqual(self.fleet.get_issue(twice["id"])["stage"], "in_progress")

    def test_a_dirty_branch_keeps_the_conflict_for_the_coder(self):
        from fleet.core import bring_base_into_branch, conflicted_files
        origin = Path(self.tmp.name) / "origin.git"
        work = Path(self.tmp.name) / "work"
        subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
        subprocess.run(["git", "init", "-b", "master", str(work)], check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=work, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=work, check=True)
        note = work / "note.txt"
        note.write_text("base\n")
        subprocess.run(["git", "add", "note.txt"], cwd=work, check=True)
        subprocess.run(["git", "commit", "-m", "base"], cwd=work, check=True, capture_output=True)
        subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=work, check=True)
        subprocess.run(["git", "push", "-u", "origin", "master"], cwd=work, check=True, capture_output=True)
        subprocess.run(["git", "checkout", "-b", "jops/issue-121"], cwd=work, check=True, capture_output=True)
        note.write_text("branch\n")
        subprocess.run(["git", "add", "note.txt"], cwd=work, check=True)
        subprocess.run(["git", "commit", "-m", "branch"], cwd=work, check=True, capture_output=True)
        subprocess.run(["git", "push", "-u", "origin", "jops/issue-121"], cwd=work, check=True, capture_output=True)
        subprocess.run(["git", "checkout", "master"], cwd=work, check=True, capture_output=True)
        note.write_text("master\n")
        subprocess.run(["git", "add", "note.txt"], cwd=work, check=True)
        subprocess.run(["git", "commit", "-m", "master moves"], cwd=work, check=True, capture_output=True)
        subprocess.run(["git", "push", "origin", "master"], cwd=work, check=True, capture_output=True)
        brought = bring_base_into_branch(str(work), "jops/issue-121", "master", None)
        self.assertFalse(brought["ok"])
        self.assertIn("note.txt", brought["conflicts"])
        self.assertIn("note.txt", conflicted_files(str(work)))
        self.assertIn("<<<<<<<", (work / "note.txt").read_text())
        subprocess.run(["git", "merge", "--abort"], cwd=work, check=True, capture_output=True)
        from fleet.core import drop_issue_branch
        dropped = drop_issue_branch(str(work), "jops/issue-121", "master")
        self.assertTrue(dropped["ok"], dropped)
        listed = subprocess.run(["git", "branch", "--list", "jops/issue-121"], cwd=work, check=True, capture_output=True, text=True)
        self.assertEqual(listed.stdout.strip(), "")
        head = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=work, check=True, capture_output=True, text=True)
        self.assertEqual(head.stdout.strip(), "master")

    def test_a_stale_base_branch_is_merged_on_the_next_try(self):
        from fleet.core import MemoryGitHub
        app = self.fleet.get_app("rivet")
        app["coder_edits"] = True
        app["checkout"] = None
        app["suite_cwd"] = self.tmp.name
        app["suite_command"] = "python3 -c 'import sys; sys.exit(0)'"
        self.fleet.save_app(app)

        class StaleThenMerge(MemoryGitHub):
            def __init__(self):
                super().__init__()
                self.calls = 0

            def merge_pull(self, repo, number):
                self.calls += 1
                if self.calls == 1:
                    return {
                        "merged": False,
                        "error": 'HTTP 405: {"message":"Base branch was modified. Review and try the merge again."}',
                    }
                return super().merge_pull(repo, number)

        github = StaleThenMerge()
        self.fleet._github_override = github
        slept = []
        import fleet.core as core
        original = core.time.sleep
        core.time.sleep = lambda seconds: slept.append(seconds)
        try:
            issue = self.fleet.report_issue("rivet", "Needs a merge", "review")
            result = self.fleet.run_coder(issue["id"])
        finally:
            core.time.sleep = original
        self.assertEqual(github.calls, 2)
        self.assertEqual(slept, [3])
        self.assertTrue(result["deployed"], result)
        self.assertEqual(self.fleet.get_issue(issue["id"])["stage"], "closed")

    def test_a_pull_request_that_did_not_deploy_is_resumed(self):
        from fleet.core import resume_pytest_blocked
        app = self.fleet.get_app("rivet")
        app["coder_edits"] = False
        app["checkout"] = None
        app["suite_cwd"] = self.tmp.name
        app["suite_command"] = "python3 -c 'import sys; sys.exit(0)'"
        self.fleet.save_app(app)
        issue = self.fleet.report_issue("rivet", "Needs a merge", "review")
        self.fleet.set_stage(issue["id"], "pull_request")
        with self.fleet._conn() as conn:
            conn.execute(
                "INSERT INTO qa_runs(app_id, issue_id, passed, output) VALUES(?,?,?,?)",
                ("rivet", issue["id"], 1, "ok"),
            )
        resume_pytest_blocked(self.fleet)
        self.assertEqual(self.fleet.get_issue(issue["id"])["stage"], "closed")

    def test_a_branch_with_no_commit_is_not_opened_and_a_refused_pull_is_reported(self):
        import io
        import urllib.error
        from fleet.core import branch_commit_count
        repo = Path(self.tmp.name) / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-b", "master"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
        (repo / "a.txt").write_text("a")
        subprocess.run(["git", "add", "a.txt"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "update-ref", "refs/remotes/origin/master", "HEAD"], cwd=repo, check=True)
        subprocess.run(["git", "checkout", "-b", "jops/issue-9"], cwd=repo, check=True, capture_output=True)
        counted = branch_commit_count(str(repo), "jops/issue-9", "master")
        self.assertTrue(counted["ok"])
        self.assertEqual(counted["count"], 0)
        app = self.fleet.get_app("rivet")

        class Refused(type(self.fleet._github_override)):
            def open_pull(self, repo, title, head, base, body):
                raise urllib.error.HTTPError(
                    "https://api.github.com/repos/x/pulls", 422, "Unprocessable",
                    hdrs=None, fp=io.BytesIO(b'{"message":"head invalid"}'),
                )

        self.fleet._github_override = Refused()
        refused = self.fleet._github_tool(app, {"action": "open_pr", "title": "Fix", "head": "jops/issue-9", "base": "master"})
        self.assertFalse(refused["ok"])
        self.assertIn("422", refused["output"])
        self.assertIn("head invalid", refused["output"])

    def test_the_channel_is_read_about_once_a_minute(self):
        from fleet.watch import watch_seconds
        self.assertEqual(watch_seconds(), 60)
        os.environ["JOPS_SLACK_WATCH_SECONDS"] = "10"
        try:
            self.assertEqual(watch_seconds(), 30)
        finally:
            os.environ.pop("JOPS_SLACK_WATCH_SECONDS", None)
        os.environ["JOPS_SLACK_WATCH_SECONDS"] = "43200"
        try:
            self.assertEqual(watch_seconds(), 60)
        finally:
            os.environ.pop("JOPS_SLACK_WATCH_SECONDS", None)

    def test_slack_watch_uses_the_reviewer_and_does_not_rejudge(self):
        from fleet.core import seed_jarvis
        from fleet.watch import watch_once
        root = Path(__file__).resolve().parents[1]
        seed_jarvis(self.fleet, root / "apps" / "jarvis" / "app.json", root / "skills")
        self.fleet.put_secret("SLACK_BOT_TOKEN", "xoxb-jarvis")
        threads = [
            [
                {"user": "UKURT", "ts": "1.0", "text": "Each of these needs a person to decide."},
                {"user": "UBOT", "ts": "1.1", "thread_ts": "1.0", "text": "What do you need?"},
            ],
            [
                {"user": "UKURT", "ts": "2.1", "thread_ts": "2.0", "text": "I checked the code."},
            ],
        ]
        answers = iter([
            json.dumps({"ok": True}),
            json.dumps({
                "ok": False,
                "title": "Jarvis left the handoff in the thread",
                "what_happened": "The blocker was already stated and Jarvis asked the room what to do.",
                "what_the_job_required": "Carry the decision to the person who can make it.",
            }),
        ])
        asked = []

        def fetch(token, channel):
            self.assertEqual(token, "xoxb-jarvis")
            self.assertEqual(channel, "C0CGPR02SAF")
            return threads

        def judge(fleet, app, thread):
            asked.append(thread)
            return next(answers)

        first = watch_once(self.fleet, work=False, fetch=fetch, judge=judge, bot_user="UBOT")
        self.assertEqual(first, [{"opened": False, "ts": "1.1"}])
        threads.append([
            {"user": "UOTHER", "ts": "3.0", "text": "parent"},
            {"user": "UBOT", "ts": "3.1", "thread_ts": "3.0", "text": "another reply"},
        ])
        second = watch_once(self.fleet, work=False, fetch=fetch, judge=judge, bot_user="UBOT")
        self.assertEqual(len(second), 1)
        self.assertTrue(second[0]["opened"])
        self.assertIn("handoff", second[0]["issue"]["title"])
        self.assertIn("Carry the decision", second[0]["issue"]["body"])
        third = watch_once(self.fleet, work=False, fetch=fetch, judge=judge, bot_user="UBOT")
        self.assertEqual(third, [])
        self.assertEqual(len(asked), 2)
        self.assertNotIn("UKURT 2.1", asked[0])

        def broken(token, channel):
            raise RuntimeError("missing_scope")

        watch_once(self.fleet, work=False, fetch=broken, judge=judge, bot_user="UBOT")
        with self.fleet._conn() as conn:
            row = conn.execute(
                "SELECT status, detail FROM credential_checks WHERE name='slack-channel:jarvis'"
            ).fetchone()
        self.assertEqual(row["status"], "unreachable")
        self.assertIn("missing_scope", row["detail"])

    def test_slack_read_refuses_posts_and_the_first_pass_ignores_history(self):
        from fleet.core import seed_jarvis
        from fleet.credentials import slack_read
        import fleet.watch as watch
        with self.assertRaises(RuntimeError):
            slack_read("xoxb-jarvis", "chat.postMessage", {"channel": "C0CGPR02SAF", "text": "no"})
        root = Path(__file__).resolve().parents[1]
        seed_jarvis(self.fleet, root / "apps" / "jarvis" / "app.json", root / "skills")
        self.fleet.put_secret("SLACK_BOT_TOKEN", "xoxb-jarvis")
        self.fleet.put_secret("ANTHROPIC_API_KEY", "sk-test")
        methods = []

        def fake(token, method, query):
            methods.append(method)
            if method == "auth.test":
                return {"ok": True, "user_id": "UBOT"}
            if method == "conversations.history":
                return {"ok": True, "messages": [{
                    "ts": "1.0", "reply_count": 2, "latest_reply": "2.0", "text": "old parent",
                }]}
            if method == "conversations.replies":
                return {"ok": True, "messages": [
                    {"user": "UBOT", "ts": "2.0", "thread_ts": "1.0", "text": "old reply"},
                ]}
            raise AssertionError(method)

        asked = []
        original = watch._slack
        watch._slack = fake
        try:
            first = watch.watch_once(self.fleet, work=False, judge=lambda *args: asked.append(args))
            self.assertEqual(first, [])
            self.assertEqual(asked, [])
            self.assertNotIn("conversations.replies", methods)
            self.assertNotIn("conversations.history", methods)
        finally:
            watch._slack = original

    def test_forced_credential_refresh_runs_again(self):
        from fleet import credentials
        calls = {"n": 0}

        def fake(job):
            calls["n"] += 1
            return {"name": job["name"], "title": job["title"], "status": "ok", "detail": "ok"}

        original = credentials._run
        credentials._run = fake
        try:
            credentials.refresh(self.fleet, force=True)
            first = calls["n"]
            credentials.refresh(self.fleet)
            cached = calls["n"]
            credentials.refresh(self.fleet, force=True)
            forced = calls["n"]
        finally:
            credentials._run = original
        self.assertGreater(first, 0)
        self.assertEqual(cached, first)
        self.assertGreater(forced, cached)

    def test_netlify_project_name_is_looked_up_as_a_domain(self):
        from fleet import credentials
        self.fleet.put_secret("NETLIFY_TOKEN", "nfp_test")
        calls = []

        def fake(url, headers):
            calls.append(url)
            if url.endswith("/myrivet.netlify.app"):
                return 200, ""
            return 404, ""

        original = credentials._request
        credentials._request = fake
        try:
            status, detail = credentials._netlify(self.fleet, {"deploy_site": "myrivet"})
        finally:
            credentials._request = original
        self.assertEqual(status, "ok")
        self.assertIn("myrivet.netlify.app", detail)
        self.assertTrue(calls[0].endswith("/myrivet.netlify.app"))

    def test_direct_deploy_is_refused_without_a_passing_qa_run(self):
        issue = self.fleet.report_issue("rivet", "x", "y", business_id="b", user_id="u")
        refused = self.fleet.deploy("rivet", issue["id"])
        self.assertFalse(refused["ok"])


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class RoleFolderTest(unittest.TestCase):
    """Each role is written once in agents/. A product folder only turns it on and adds grants."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(__file__).resolve().parents[1]
        from cryptography.fernet import Fernet
        from fleet.core import seed_apps
        self.fleet = Fleet(Path(self.tmp.name) / "roles.sqlite", Fernet.generate_key().decode())
        self.seeded = seed_apps(self.fleet, self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_every_product_folder_is_seeded(self):
        folders = sorted(path.parent.name for path in (self.root / "apps").glob("*/app.json"))
        self.assertEqual(sorted(self.seeded), folders)

    def test_coders_share_one_role_definition(self):
        rivet = self.fleet.get_agent("rivet-coder")
        jarvis = self.fleet.get_agent("jarvis-coder")
        self.assertEqual(rivet["role"], "coder")
        self.assertEqual(jarvis["role"], "coder")
        self.assertEqual(rivet["instructions"].replace("Rivet", "{product}"), jarvis["instructions"].replace("Jarvis", "{product}"))
        for key in ("model", "temperature", "max_tokens"):
            self.assertEqual(rivet[key], jarvis[key])

    def test_product_grants_stay_with_their_product(self):
        self.assertIn("execute_sql", self.fleet.get_agent("rivet-coder")["tools"])
        self.assertNotIn("execute_sql", self.fleet.get_agent("jarvis-coder")["tools"])
        self.assertIn("slack", self.fleet.get_agent("jarvis-coder")["tools"])
        self.assertNotIn("slack", self.fleet.get_agent("rivet-coder")["tools"])
        self.assertIn("jarvis-behavior", self.fleet.get_agent("jarvis-reviewer")["skills"])

    def test_app_points_at_its_role_agents(self):
        self.assertEqual(self.fleet.get_app("rivet")["coder_agent"], "rivet-coder")
        self.assertEqual(self.fleet.get_app("rivet")["qa_agent"], "rivet-qa")
        self.assertEqual(self.fleet.get_app("jarvis")["qa_agent"], "jarvis-reviewer")

    def test_shared_role_is_one_record(self):
        general = self.fleet.get_agent("general")
        self.assertEqual(general["role"], "general")
        self.assertNotIn("You are a helpful assistant. You are given a task", general["instructions"])

    def test_agents_that_edit_code_have_room_to_write(self):
        for agent_id in ("rivet-coder", "jarvis-coder"):
            self.assertGreaterEqual(self.fleet.get_agent(agent_id)["max_tokens"], 8192)

    def test_every_skill_has_a_description(self):
        from fleet.skill_md import parse_skill_md
        files = list((self.root / "skills").glob("*/SKILL.md")) + list((self.root / "apps").glob("*/skills/*/SKILL.md"))
        self.assertTrue(files)
        for path in files:
            meta, _ = parse_skill_md(path.read_text())
            self.assertEqual(meta["name"], path.parent.name, path)

    def test_every_granted_skill_and_role_exists(self):
        import json
        from fleet.agent_md import load_role
        skills = {path.parent.name for path in (self.root / "skills").glob("*/SKILL.md")}
        skills |= {path.parent.name for path in (self.root / "apps").glob("*/skills/*/SKILL.md")}
        for app_json in (self.root / "apps").glob("*/app.json"):
            roles = json.loads(app_json.read_text()).get("agents") or {}
            for role, grants in roles.items():
                fields, _ = load_role(self.root / "agents", role)
                for name in list(fields.get("skills") or []) + list(grants.get("skills") or []):
                    self.assertIn(name, skills, f"{app_json.parent.name}/{role}")


if __name__ == "__main__":
    unittest.main()
