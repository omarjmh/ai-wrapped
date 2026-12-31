#!/usr/bin/env python3
"""Unit tests for ai-wrapped scanner (privacy redaction, streak math, JSONL parsing)."""
import json
import os
import subprocess
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import scan
import summarize

ROOT = Path(__file__).resolve().parent.parent


class TestScan(unittest.TestCase):
    def test_secret_scrubbing(self):
        raw = (
            "Use sk-proj-1234567890abcdefghij and ghp_abcdefghijklmnopqrstuvwxyz123456 "
            "at 192.0.2.42 email alice@example.com api_key=supersecretvalue123"
        )
        cleaned = scan.scrub(raw, 400)
        for forbidden in ("sk-proj-", "ghp_", "192.0.2.42", "alice@example.com", "supersecretvalue123"):
            self.assertNotIn(forbidden, cleaned)
        self.assertIn("[REDACTED]", cleaned)

    def test_streak_calculation(self):
        days = ["2026-07-01", "2026-07-02", "2026-07-05", "2026-07-06", "2026-07-07", "2026-07-08"]
        streak, label = scan.compute_streak(days)
        self.assertEqual(streak, 4)
        self.assertEqual(label, "Jul 5 → Jul 8")

    def test_claude_and_codex_scanning(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            # Fake Claude Code main + subagent
            proj_dir = home / ".claude" / "projects" / "-Users-alice-coding-demo-app"
            sub_dir = proj_dir / "sess1" / "subagents"
            sub_dir.mkdir(parents=True)
            (proj_dir / "sess1.jsonl").write_text(
                json.dumps({"type": "user", "timestamp": "2026-08-15T18:00:00Z", "message": {"content": "Build a fast cache layer"}}) + "\n" +
                json.dumps({"type": "assistant", "timestamp": "2026-08-15T18:01:00Z", "message": {"content": "Sure"}}) + "\n",
                encoding="utf-8",
            )
            (sub_dir / "agent-1.jsonl").write_text(
                json.dumps({"type": "user", "timestamp": "2026-08-15T18:02:00Z", "message": {"content": "Subagent task"}}) + "\n",
                encoding="utf-8",
            )

            # Fake Codex session
            codex_dir = home / ".codex" / "sessions" / "2026" / "09" / "10"
            codex_dir.mkdir(parents=True)
            (codex_dir / "rollout-2026-09-10T14-00-00-abc.jsonl").write_text(
                json.dumps({"type": "session_meta", "payload": {"cwd": "/Users/alice/coding/demo-app"}}) + "\n" +
                json.dumps({"type": "response_item", "payload": {"role": "user", "content": [{"type": "input_text", "text": "Refactor the test runner cleanly"}]}}) + "\n",
                encoding="utf-8",
            )

            c_sess, _ = scan.scan_claude(home, 2026)
            x_sess, _, skipped = scan.scan_codex(home, 2026)
            self.assertEqual(len(c_sess), 2)
            self.assertEqual(sum(1 for s in c_sess if s["kind"] == "main"), 1)
            self.assertEqual(sum(1 for s in c_sess if s["kind"] == "subagent"), 1)
            self.assertEqual(c_sess[0]["project"], "demo-app")
            self.assertEqual(len(x_sess), 1)
            self.assertEqual(skipped, 0)
            self.assertEqual(x_sess[0]["project"], "demo-app")


    def test_scrub_covers_common_secret_formats(self):
        # Assembled at run time so secret scanners do not flag this file
        secrets = {
            "github fine-grained": "github_" + "pat_" + "A1b2C3d4" * 5,
            "google": "AI" + "za" + "B" * 35,
            "stripe": "sk_" + "live_" + "a1" * 12,
            "hugging face": "h" + "f_" + "a" * 34,
            "npm": "np" + "m_" + "a" * 36,
            "jwt": "ey" + "JhbGciOiJI.eyJzdWIiOiIx.abcdefghijk",
            "database url": "postgres://admin:hunter2" + "pass@db/prod",
            "slack webhook": "https://hooks.slack." + "com/services/T0/B0/XXXX",
            "ipv6": "fe80::1ff:fe23:4567:890a",
            "unknown token": "q7" * 20,
        }
        for name, secret in secrets.items():
            with self.subTest(name):
                self.assertEqual(scan.scrub(f"use {secret} now"), "use [REDACTED] now")
        for header in ("RSA PRIVATE KEY", "PRIVATE KEY"):
            pem = f"-----BEGIN {header}-----\nMIIEbody\n"
            self.assertEqual(scan.scrub(f"key {pem}"), "key [REDACTED]")
            self.assertEqual(scan.scrub(f"key {pem}-----END {header}----- ok"), "key [REDACTED] ok")
        for name in ("AWS_SECRET_ACCESS_KEY", "db_password"):
            self.assertEqual(scan.scrub(f"{name}=not/a+real-value"), "[REDACTED]")
        self.assertNotIn("horse", scan.scrub('"password": "correct horse battery"'))
        self.assertEqual(scan.scrub("open /Users/alice/coding/app"), "open ~/coding/app")

    def test_scrub_leaves_normal_prompts_alone(self):
        for text in ("Fix std::vector at 12:30 and meet at 10:15:30", "Why does tokenization of 3,420 rows fail?",
                     "Refactor the authentication-middleware-for-the-billing-service module"):
            self.assertEqual(scan.scrub(text), text)

    def test_january_defaults_to_last_year(self):
        self.assertEqual(scan.default_year(datetime(2026, 12, 31)), 2026)
        self.assertEqual(scan.default_year(datetime(2027, 1, 1)), 2026)
        self.assertEqual(scan.default_year(datetime(2027, 2, 1)), 2027)

    def test_messages_are_only_what_was_said(self):
        def jl(*rows):
            return "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows)

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            files = {
                ".claude/projects/-Users-alice-coding-app/a.jsonl": jl(
                    {"type": "user", "timestamp": "2026-08-15T18:00:00Z", "message": {"content": "Build a cache layer"}},
                    {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "hm"}]}},
                    {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}},
                    {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}},
                    {"type": "user", "isMeta": True, "message": {"content": "injected"}},
                    {"type": "assistant", "message": {"content": [{"type": "text", "text": "Done"}]}}),
                ".codex/sessions/rollout-2026-09-10T14-00-00-abc.jsonl": jl(
                    {"type": "session_meta", "payload": {"cwd": "/x/app", "timestamp": "2026-09-10T03:00:00Z"}},
                    {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>"}]}},
                    {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Refactor the runner"}]}},
                    {"type": "response_item", "payload": {"type": "reasoning"}},
                    {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Ok"}]}}),
                ".pi/agent/sessions/--Users-alice-coding-app--/a.jsonl": jl(
                    {"type": "session", "timestamp": "2026-05-01T12:00:00Z", "cwd": "/Users/alice/coding/app"},
                    {"type": "message", "message": {"role": "user", "content": [{"type": "text", "text": "Hello there Pi"}]}},
                    {"type": "message", "message": {"role": "toolResult", "content": [{"type": "text", "text": "x"}]}},
                    {"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "Hi"}]}}),
                ".gemini/antigravity-cli/brain/x/.system_generated/logs/transcript.jsonl": jl(
                    {"type": "USER_INPUT", "created_at": "2026-06-01T12:00:00Z", "content": "<USER_REQUEST>Plan the trip</USER_REQUEST>"},
                    {"type": "GENERIC", "content": "tool output"},
                    {"type": "PLANNER_RESPONSE", "content": "Sure"}),
                ".cursor/projects/Users-alice-coding-app/agent-transcripts/id/id.jsonl": jl(
                    {"role": "user", "message": {"content": [{"type": "text", "text": "Hi"}]}},
                    {"role": "assistant", "message": {"content": [{"type": "tool_use"}]}},
                    {"role": "assistant", "message": {"content": [{"type": "text", "text": "Yo"}]}}),
            }
            for rel, body in files.items():
                (home / rel).parent.mkdir(parents=True, exist_ok=True)
                (home / rel).write_text(body, encoding="utf-8")
            cursor = home / ".cursor/projects/Users-alice-coding-app/agent-transcripts/id/id.jsonl"
            stamp = datetime(2026, 6, 1).timestamp()
            os.utime(cursor, (stamp, stamp))

            codex = scan.scan_codex(home, 2026)[0]
            found = {
                "claude": scan.scan_claude(home, 2026)[0], "codex": codex, "pi": scan.scan_pi(home, 2026),
                "antigravity": scan.scan_antigravity(home, 2026)[0], "cursor": scan.scan_cursor(home, 2026),
            }
            for tool, sessions in found.items():
                with self.subTest(tool):
                    self.assertEqual([s["msgs"] for s in sessions], [2])
                    if tool != "antigravity":
                        self.assertEqual(sessions[0]["project"], "app")
            # The UTC start inside the file wins over the local time in its name
            self.assertEqual(codex[0]["dt"], datetime.fromisoformat("2026-09-10T03:00:00+00:00"))
            self.assertEqual(found["antigravity"][0]["label"], "Plan the trip")

    @unittest.skipUnless(hasattr(time, "tzset"), "needs tzset")
    def test_local_time_respects_daylight_saving(self):
        with mock.patch.dict(os.environ, {"TZ": "America/New_York"}):
            time.tzset()
            self.addCleanup(time.tzset)
            self.assertEqual(scan.ts_to_local("2026-07-01T16:00:00Z").hour, 12)
            self.assertEqual(scan.ts_to_local("2026-12-01T17:00:00Z").hour, 12)
        time.tzset()

    def test_commits_need_an_author(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "code" / "r"
            repo.mkdir(parents=True)
            cfg = Path(tmp) / "gitconfig"
            cfg.write_text("")
            env = {"GIT_CONFIG_GLOBAL": str(cfg), "GIT_CONFIG_NOSYSTEM": "1"}
            with mock.patch.dict(os.environ, env):
                subprocess.run(["git", "init", "-q", str(repo)], check=True)
                for who in ("a+b@example.com", "other@example.com"):
                    subprocess.run(["git", "-C", str(repo), "-c", "user.name=x", "-c", f"user.email={who}", "commit",
                                    "-q", "--allow-empty", "-m", "m", "--date", "2026-06-01T12:00:00Z"],
                                   check=True, env={**os.environ, "GIT_COMMITTER_DATE": "2026-06-01T12:00:00Z"})
                self.assertEqual(scan.scan_git_commits([repo.parent], 2026, None), (0, 0))
                cfg.write_text("[user]\n  email = a+b@example.com\n")
                self.assertEqual(scan.scan_git_commits([repo.parent], 2026, None), (1, 1))


class TestPrivacyDefaults(unittest.TestCase):
    def run_scan(self, tmp, *extra):
        home, out = Path(tmp) / "home", Path(tmp) / "out"
        proj = home / ".claude" / "projects" / "-Users-alice-coding-acme-secret"
        proj.mkdir(parents=True, exist_ok=True)
        (proj / "s.jsonl").write_text(json.dumps({
            "type": "user", "timestamp": "2026-12-20T18:00:00Z",
            "message": {"content": "Fix the billing bug for Acme before Bob notices"}}) + "\n", encoding="utf-8")
        subprocess.run([sys.executable, str(ROOT / "scan.py"), "--year", "2026", "--no-git", "--out-dir", str(out), *extra],
                       check=True, capture_output=True, env={**os.environ, "HOME": str(home)})
        return out

    def test_prompts_and_projects_stay_out_of_the_video_unless_asked(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = (self.run_scan(tmp) / "data.json").read_text()
            self.assertNotIn("Bob", text)
            self.assertNotIn("acme-secret", text)
            self.assertIn("Bob", (self.run_scan(tmp, "--include-prompts") / "data.json").read_text())

    def summarize(self, out, *args, **calls):
        with mock.patch.object(sys, "argv", ["summarize.py", "--out-dir", str(out), *args]), \
             mock.patch.multiple(summarize, **calls), mock.patch("builtins.print"):
            summarize.main()
        return json.loads((out / "data.json").read_text())

    def test_no_model_is_called_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, never = self.run_scan(tmp), mock.Mock(side_effect=AssertionError("called"))
            with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "x", "OPENAI_BASE_URL": "https://example.com/v1"}):
                data = self.summarize(out, call_claude=never, call_codex=never, call_openai_compat=never)
            never.assert_not_called()
            self.assertTrue(data["local_only"])

    def test_hosted_model_drops_the_local_claim_even_when_it_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_scan(tmp)
            data = self.summarize(out, "--llm", "claude", call_claude=mock.Mock(side_effect=OSError("down")))
            self.assertFalse(data["local_only"])
            self.assertNotIn("Bob", json.dumps(data))

    def test_model_on_this_machine_keeps_the_local_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_scan(tmp)
            reply = json.dumps({"archetype": "Builder with alice@example.com"})
            data = self.summarize(out, "--llm", "openai", "--base-url", "http://127.0.0.1:11434/v1",
                                  call_openai_compat=mock.Mock(return_value=reply))
            self.assertTrue(data["local_only"])
            self.assertEqual(data["archetype"], "Builder with [REDACTED]")
        self.assertFalse(summarize.is_this_machine("https://127.evil.example/v1"))


if __name__ == "__main__":
    unittest.main()
