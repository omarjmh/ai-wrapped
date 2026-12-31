#!/usr/bin/env python3
"""Unit tests for ai-wrapped scanner (privacy redaction, streak math, JSONL parsing)."""
import itertools
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import preview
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
        for text in ('{\\"password\\": \\"hunter22x\\"}', "run --password hunter22x now", "curl " + "-u bob:hunter22x x", "API key: hunter22x"):
            self.assertNotIn("hunter22x", scan.scrub(text))
        self.assertEqual(scan.scrub("open /Users/alice/coding/app"), "open ~/coding/app")

    def test_scrub_leaves_normal_prompts_alone(self):
        for text in ("Fix std::vector at 12:30 and meet at 10:15:30", "Why does tokenization of 3,420 rows fail?",
                     "Refactor the authentication-middleware-for-the-billing-service module"):
            self.assertEqual(scan.scrub(text), text)

    def test_scrub_is_fast_on_hostile_input(self):
        start = time.perf_counter()
        for text in ("a" * 200_000, "1" * 200_000, "-" * 200_000, "token" * 40_000, "a.b-" * 50_000, "a:" * 100_000,
                     "://a:" * 40_000, "eyJ-" * 50_000, "-----BEGIN PRIVATE KEY-----" * 5_000, "password " * 20_000):
            scan.scrub(text)
        self.assertLess(time.perf_counter() - start, 3)

    def test_scrub_leaves_no_half_secret_at_the_cut(self):
        for pad in range(scan.SCRUB_LIMIT - 60, scan.SCRUB_LIMIT + 5):
            text = "a@b.co " * 280 + "x" * (pad - 1960) + " gh" + "p_" + "Z" * 36
            self.assertNotIn("ZZZ", scan.scrub(text, 5000))

    def test_secret_in_text_without_spaces_is_never_cut_in_half(self):
        url = "postgres:" + "//u:" + "Z" * 24 + "@db/prod"
        for secret in ('"password":"' + "Z" * 24 + '"', "gh" + "p_" + "Z" * 36, url):
            for pad in range(100, 221):
                text = "," * pad + secret + "," * 3000
                for max_len in (160, 200):
                    self.assertNotIn("ZZ", scan.scrub(text, max_len))

    def test_story_titles_never_repeat(self):
        def story(*counts, tool=lambda i: "Codex"):
            return [(c["title"], f"{c['stat']} {c['desc']}") for c in scan.build_chapters(
                [{"dt": datetime(2026, 3 * i + 1, 5), "tool": tool(i)} for i, n in enumerate(counts) for _ in range(n)])]

        self.assertEqual(story(4, 36, 365, 604, tool=lambda i: "Codex" if i else "Claude.ai"), [
            ("Warming Up", "4 sessions, mostly Claude.ai"), ("Liftoff", "36 sessions, now mostly Codex"),
            ("Going Big", "365 sessions, up from 36"), ("Full Velocity", "604 sessions, up from 365")])
        self.assertEqual(story(9, 7, 7, 1), [
            ("Full Velocity", "9 sessions, mostly Codex"), ("Cooling Off", "7 sessions, down from 9"),
            ("Holding Steady", "7 sessions, same as before"), ("Easing Back", "1 session, down from 7")])
        for counts in itertools.product((1, 2, 3, 9), repeat=5):  # five weeks: the most cards there can be
            days = [d for week, n in enumerate(counts) for d in [1 + 7 * week] * n]
            titles = [c["title"] for c in scan.build_chapters([{"dt": datetime(2026, 12, d), "tool": "Codex"} for d in days])]
            self.assertEqual((len(titles), len(set(titles))), (5, 5))

    def test_archetype_follows_the_numbers(self):
        tools = scan.Counter({"Codex": 5, "Pi": 1})
        self.assertEqual(scan.pick_archetype(1, 2, 50, tools), "The Subagent Commander")
        self.assertEqual(scan.pick_archetype(2, 1, 50, tools), "The Late-Night Builder")
        self.assertEqual(scan.pick_archetype(2, 1, 5, scan.Counter("abcd")), "The Tool Collector")
        self.assertEqual(scan.pick_archetype(2, 1, 5, tools), "The Codex Regular")

    def test_chapters_fit_the_time_the_logs_cover(self):
        def periods(*days):
            chapters = scan.build_chapters([{"dt": datetime(2026, m, d), "tool": "Codex"} for m, d in days])
            return [c["period"] for c in chapters]

        self.assertEqual(periods((1, 5), (5, 5), (8, 5), (12, 5)), ["Q1", "Q2", "Q3", "Q4"])
        self.assertEqual(periods((10, 5), (11, 5), (12, 5)), ["OCT", "NOV", "DEC"])
        self.assertEqual(periods((12, 2), (12, 9), (12, 16), (12, 30)), ["DEC 1–7", "DEC 8–14", "DEC 15–21", "DEC 29–31"])
        self.assertEqual(periods((12, 2)), ["Q4"])
        self.assertEqual(len(periods(*((m, d) for m in (11, 12) for d in range(1, 29)))), 5)

    def test_odd_log_lines_do_not_stop_the_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / ".claude" / "projects" / "-Users-alice"
            proj.mkdir(parents=True)
            (proj / "s.jsonl").write_text('null\n[]\n3\n{"type":"user","message":"Plain string prompt","timestamp":"2026-05-01T12:00:00Z"}\n')
            (proj / "empty.jsonl").write_text('{"type":"summary"}\n')
            sessions = scan.scan_claude(Path(tmp), 2026)[0]
            self.assertEqual([(s["label"], s["project"]) for s in sessions], [("Plain string prompt", "Unfiled")])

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
                    {"role": "user", "message": {"content": [{"type": "text", "text": "<user_query>Hi from Cursor</user_query>"}]}},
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
            self.assertEqual(found["cursor"][0]["label"], "Hi from Cursor")

    def test_codex_attachment_list_is_dropped(self):
        wrapped = "# Files mentioned by the user:\n\n## private.png: /x/private.png\n\n## My request for Codex:\nFix the login"
        self.assertEqual(scan.codex_request(wrapped).strip(), "Fix the login")
        self.assertEqual(scan.codex_request("# Files mentioned by the user:\n## private.png"), "")
        self.assertEqual(scan.codex_request("Plain request"), "Plain request")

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
                # Mine at 00:30 on 1 January, plus two people whose details contain mine
                for who, name in (("a+b@example.com", "x"), ("za+b@example.com", "y"), ("o@example.com", "Alice")):
                    subprocess.run(["git", "-C", str(repo), "-c", f"user.name={name}", "-c", f"user.email={who}", "commit",
                                    "-q", "--allow-empty", "-m", "m", "--date", "2026-01-01T00:30:00"],
                                   check=True, env={**os.environ, "GIT_COMMITTER_DATE": "2026-01-01T00:30:00"})
                self.assertEqual(scan.scan_git_commits([repo.parent], 2026, None), (0, 0))
                cfg.write_text("[user]\n  email = a+b@example.com\n  name = Al\n")
                self.assertEqual(scan.scan_git_commits([repo.parent], 2026, None), (1, 1))
                if shutil.which("ssh-keygen"):  # a signed commit, with git set to print signatures
                    key = Path(tmp) / "key"
                    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
                    with cfg.open("a") as f:
                        f.write(f"  signingkey = {key}.pub\n[gpg]\n  format = ssh\n[log]\n  showSignature = true\n")
                    subprocess.run(["git", "-C", str(repo), "commit", "-S", "-q", "--allow-empty", "-m", "s"], check=True,
                                   env={**os.environ, "GIT_COMMITTER_DATE": "2026-02-01T12:00:00Z"})
                    self.assertEqual(scan.scan_git_commits([repo.parent], 2026, None), (2, 1))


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

    def test_unrelated_data_json_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_scan(tmp)
            self.run_scan(tmp)  # its own files may be replaced
            mine = Path(tmp) / "out" / "data.json"
            mine.write_text('{"mine": 1}')
            with self.assertRaises(subprocess.CalledProcessError):
                self.run_scan(tmp)
            self.assertEqual(mine.read_text(), '{"mine": 1}')
            demo = Path(tmp) / "demo"
            demo.mkdir()
            (demo / "data.json").write_text('{"mine": 1}')
            r = subprocess.run(["bash", str(ROOT / "wrap.sh"), "--demo", "--qa-only", "--out-dir", tmp], capture_output=True, text=True)
            self.assertIn("was not made by ai-wrapped", r.stderr)
            self.assertEqual((demo / "data.json").read_text(), '{"mine": 1}')

    def test_incomplete_model_items_are_dropped(self):
        ok = {"period": "Q1", "title": "T", "desc": "D"}
        self.assertEqual(summarize.complete_items([ok, {"period": "Q2"}, None, {**ok, "desc": 3}], ("period", "title", "desc")), [ok])
        self.assertEqual(summarize.complete_items("nope", ("a",)), [])

    def summarize(self, out, *args, **calls):
        with mock.patch.object(sys, "argv", ["summarize.py", "--out-dir", str(out), *args]), \
             mock.patch.multiple(summarize, **calls), mock.patch("builtins.print"):
            self.exit_code = summarize.main()
        return json.loads((out / "data.json").read_text())

    def test_no_model_is_called_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, never = self.run_scan(tmp), mock.Mock(side_effect=AssertionError("called"))
            with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "x", "OPENAI_BASE_URL": "https://example.com/v1"}):
                data = self.summarize(out, call_claude=never, call_codex=never, call_openai_compat=never)
            never.assert_not_called()
            self.assertIn("runs on your machine", data["cta"]["headline"])

    def test_hosted_model_drops_the_local_claim_even_when_it_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_scan(tmp)
            data = self.summarize(out, "--llm", "claude", call_claude=mock.Mock(side_effect=OSError("down")))
            self.assertEqual(self.exit_code, 1)
            self.assertNotIn("your machine", data["cta"]["headline"])
            self.assertNotIn("Bob", json.dumps(data))

    def test_model_on_this_machine_keeps_the_local_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_scan(tmp)
            reply = json.dumps({"archetype": "Builder with alice@example.com"})
            data = self.summarize(out, "--llm", "openai", "--base-url", "http://127.0.0.1:11434/v1",
                                  call_openai_compat=mock.Mock(return_value=reply))
            self.assertIn("runs on your machine", data["cta"]["headline"])
            self.assertEqual(data["archetype"], "Builder with [REDACTED]")
        self.assertFalse(summarize.is_this_machine("https://127.evil.example/v1"))

    def test_answer_is_found_among_other_braces(self):
        raw = 'Using {tools}, status {"ok": true}\n```json\n{"archetype": "X {y}"}\n``` done {z}'
        self.assertEqual(summarize.extract_json_object(raw), {"archetype": "X {y}"})
        with self.assertRaises(ValueError):
            summarize.extract_json_object('{"ok": true}')


class TestPreview(unittest.TestCase):
    def test_data_cannot_break_out_of_the_page(self):
        data = json.loads((ROOT / "example-data.json").read_text())
        data["tagline"] = "</script><script>alert(1)</script> /*PAYLOAD*/null"
        page = preview.build_page(data, "acid", "./wrap.sh --video")
        self.assertEqual(page.count("</script>"), 1)
        self.assertIn("default-src 'none'", page)

    def test_unrelated_preview_and_broken_data_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            page, data = Path(tmp) / "preview.html", Path(tmp) / "data.json"
            page.write_text("mine")
            with mock.patch.object(sys, "argv", ["preview.py", "--out-dir", tmp]), mock.patch("builtins.print"):
                data.write_text((ROOT / "example-data.json").read_text())
                self.assertEqual(preview.main(), 1)
                self.assertEqual(page.read_text(), "mine")
                for broken in ("{oops", "[]", '{"year": 2026}'):
                    data.write_text(broken)
                    self.assertEqual(preview.main(), 1)


class TestWrapper(unittest.TestCase):
    def wrap(self, out, *args, path=None, home=None):
        env = {**os.environ, "HOME": str(home or out), "SSH_CONNECTION": "x"}  # as over SSH: never opens a browser
        if path:
            env["PATH"] = path
        return subprocess.run(["bash", str(ROOT / "wrap.sh"), "--out-dir", str(out), *args], capture_output=True, text=True, env=env)

    def test_preview_needs_only_python_and_video_says_what_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            tools = Path(tmp) / "bin"
            tools.mkdir()
            for name in ("bash", "python3", "dirname", "mkdir", "grep", "cp", "cat", "uname"):
                (tools / name).symlink_to(sys.executable if name == "python3" else shutil.which(name))
            out = Path(tmp) / "my out"
            r = self.wrap(out, "--demo", path=str(tools))
            self.assertEqual((r.returncode, r.stderr), (0, ""))
            self.assertIn("3,420 sessions in 5 tools", r.stdout)
            self.assertTrue((out / "demo" / "preview.html").exists())
            r = self.wrap(out, "--demo", "--video", path=str(tools))
            self.assertEqual(r.returncode, 1)
            self.assertIn("Node.js 20.11+", r.stderr)
            self.assertIn("FFmpeg", r.stderr)

    def test_printed_commands_keep_theme_and_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp).resolve() / "my out"
            quoted = str(out).replace(" ", "\\ ")
            r = self.wrap(out, "--demo", "--theme", "acid")
            self.assertIn(f"Want the video? ./wrap.sh --video --out-dir {quoted} --demo --theme acid\n", r.stdout)
            page = (out / "demo" / "preview.html").read_text()
            self.assertIn(f'"command": {json.dumps(f"./wrap.sh --video --out-dir {quoted} --demo")}', page)  # the page adds --theme
            self.assertNotIn("--theme", self.wrap(out, "--demo").stdout)

    def test_relative_folder_with_cdpath(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "elsewhere" / "out").mkdir(parents=True)
            r = subprocess.run(["bash", str(ROOT / "wrap.sh"), "--demo", "--no-open", "--out-dir", "out"], cwd=tmp, capture_output=True,
                               text=True, env={**os.environ, "CDPATH": str(Path(tmp) / "elsewhere")})
            self.assertEqual((r.returncode, r.stderr), (0, ""))
            self.assertTrue((Path(tmp) / "out" / "demo" / "preview.html").exists())

    def test_edits_survive_preview_and_scans_replace_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, out = Path(tmp) / "home", Path(tmp) / "out"
            proj = home / ".claude" / "projects" / "-Users-alice-coding-app"
            proj.mkdir(parents=True)
            (proj / "s.jsonl").write_text(json.dumps({"type": "user", "timestamp": "2026-12-20T18:00:00Z", "message": {"content": "Hello there"}}) + "\n")
            out.mkdir()
            (out / "preview.html").write_text("mine")
            self.assertIn("left alone", self.wrap(out, "--year", "2026", home=home).stderr)
            self.assertFalse((out / "data.json").exists())  # refused before scanning
            (out / "preview.html").unlink()
            self.assertEqual(self.wrap(out, "--preview", home=home).returncode, 1)  # nothing to show yet
            self.assertEqual(self.wrap(out, "--year", "2026", "--no-git", home=home).returncode, 0)
            data = json.loads((out / "data.json").read_text())
            (out / "data.json").write_text(json.dumps({**data, "archetype": "Edited By Hand"}))
            self.assertIn("Edited By Hand", self.wrap(out, "--preview", home=home).stdout)
            self.assertIn("Edited By Hand", (out / "preview.html").read_text())
            r = self.wrap(out, "--preview", "--year", "2025", home=home)
            self.assertIn("cannot be combined", r.stderr)
            self.assertNotIn("Edited By Hand", self.wrap(out, "--year", "2026", "--no-git", home=home).stdout)

    def test_flags_without_a_value_fail_clearly(self):
        for flag in ("--theme", "--year", "--llm", "--author", "--code-dir"):
            with self.subTest(flag):
                r = subprocess.run(["bash", str(ROOT / "wrap.sh"), flag], capture_output=True, text=True)
                self.assertEqual((r.returncode, r.stderr.strip()), (1, f"ERROR: {flag} needs a value."))


if __name__ == "__main__":
    unittest.main()
