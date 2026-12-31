#!/usr/bin/env python3
"""Unit tests for ai-wrapped scanner (privacy redaction, streak math, JSONL parsing)."""
import json
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import scan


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


if __name__ == "__main__":
    unittest.main()
