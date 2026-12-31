#!/usr/bin/env python3
"""
ai-wrapped scanner — 100% local, stdlib-only scanner for local AI coding agent sessions.

Reads local session files from:
  - Claude Code      (~/.claude/projects/**/*.jsonl + ~/.claude/history.jsonl)
  - Codex            (~/.codex/sessions/**/*.{jsonl,jsonl.zst} + archived_sessions + history.jsonl)
  - Pi               (~/.pi/agent/sessions/**/*.jsonl)
  - Antigravity CLI  (~/.gemini/antigravity-cli/brain/**/transcript.jsonl + history.jsonl)
  - Cursor           (~/.cursor/projects/*/agent-transcripts/**)
  - Optional Memex   (~/.memex/browser-history/{chatgpt,claude-ai}/*.json, ONLY if already present)

Never uploads anything. Scrubs common secret formats, emails and IP addresses from prompt excerpts.
Redaction is best effort: it cannot recognise names, clients or other private context.
"""
from __future__ import annotations

import argparse
import calendar
import io
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Optional stdlib (Python 3.14+) or third-party zstd support for older compressed Codex rollouts
try:
    from compression import zstd as _stdlib_zstd  # type: ignore
except Exception:
    _stdlib_zstd = None

try:
    import zstandard as _zstandard  # type: ignore
except Exception:
    _zstandard = None

MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

TOOL_ACCENTS = {
    "Codex": "#0038FF",
    "Claude Code": "#FF3B1D",
    "Pi": "#00B86B",
    "ChatGPT": "#0A0A0A",
    "Antigravity": "#7C3AED",
    "Claude.ai": "#FF7A00",
    "Cursor": "#0088FF",
}

SECRET_RE = re.compile(
    "|".join((
        # Private keys: the whole block, or everything after the header if the end is missing
        r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----|$)",
        # Credentials inside URLs, and webhook URLs that are secrets themselves
        r"\b[a-z][a-z0-9+.-]{0,20}://[^\s/@:]{0,100}:[^\s/]{1,200}@[^\s'\"]+",
        r"https?://hooks\.slack\.com/[^\s'\"]+",
        r"https?://(?:\w+\.)?discord(?:app)?\.com/api/webhooks/[^\s'\"]+",
        # Known token formats
        r"\bsk-[a-z0-9_-]{16,}",
        r"\b[srp]k_(?:live|test)_[a-z0-9]{10,}|\bwhsec_[a-z0-9]{16,}",
        r"\bgithub_pat_[a-z0-9_]{20,}|\bgh[pousr]_[a-z0-9]{20,}|\bglpat-[a-z0-9_-]{16,}",
        r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
        r"\bAIza[a-z0-9_-]{30,}|\bya29\.[a-z0-9_-]{20,}",
        r"\b(?:hf|npm|r8|gsk)_[a-z0-9]{20,}|\bxai-[a-z0-9]{20,}|\bpypi-[a-z0-9_-]{20,}",
        r"\bxox[a-z]-[a-z0-9-]{10,}|\bxapp-[a-z0-9-]{10,}",
        r"\beyJ[a-z0-9_-]{8,}\.[a-z0-9_-]{8,}(?:\.[a-z0-9_-]*)?",
        r"\b(?:Bearer|Basic)\s+[a-z0-9._~+/=-]{16,}",
        # key = value and "key": "value", including names such as AWS_SECRET_ACCESS_KEY
        r"(?<![\w-])[\w-]{0,60}?(?:api[ _-]?key|access[_-]?key|secret|token|password|passwd|pwd)[\w-]{0,60}\\?['\"]?\s*[:=]\s*\\?(?:\"[^\"]{4,}\"|'[^']{4,}'|[^\s'\",;]{6,})",
        # --password VALUE, "password is VALUE", curl -u user:pass
        r"(?<![\w-])--?(?:api-?key|token|secret|password|passwd)\s+[^\s'\"]{4,}",
        r"\b(?:password|passwd|passphrase) is [^\s]{4,}",
        r"(?<=\s-u )[^\s:]{1,100}:[^\s]+",
        # Emails and IP addresses
        r"(?<![a-z0-9._%+-])[a-z0-9._%+-]{1,64}@[a-z0-9.-]{1,200}\.[a-z]{2,}",
        r"\b(?:\d{1,3}\.){3}\d{1,3}\b",
        r"(?<![\w:])(?:[0-9a-f]{1,4}:){7}[0-9a-f]{1,4}(?![\w:])",
        r"(?<![\w:])(?:[0-9a-f]{1,4}:){1,6}(?::[0-9a-f]{1,4}){1,6}(?![\w:])",
        # Anything else long and random-looking: 32+ characters mixing letters and digits
        r"(?<![\w-])(?=[\w-]*\d)(?=[\w-]*[a-z])[\w-]{32,}",
    )),
    re.IGNORECASE,
)
SCRUB_LIMIT = 2000  # excerpts are at most 220 characters, so matching more only costs time
HOME_PATH_RE = re.compile(r"/(?:Users|home)/[^/\s'\"]+")


def scrub(text: str, max_len: int = 220) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"\s+", " ", str(text)[: SCRUB_LIMIT * 4]).strip()
    if len(cleaned) > SCRUB_LIMIT:
        # Cut at a space, so half a secret is never left at the end
        cleaned = cleaned[:SCRUB_LIMIT].rpartition(" ")[0] or cleaned[:SCRUB_LIMIT]
    cleaned = SECRET_RE.sub("[REDACTED]", cleaned)
    cleaned = HOME_PATH_RE.sub("~", cleaned)
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip() + "…"
    return cleaned


def default_year(now: datetime | None = None) -> int:
    """The year to wrap: in January people still want last year's video."""
    now = now or datetime.now()
    return now.year - 1 if now.month == 1 else now.year


def ts_to_local(ts: float | int | str | None) -> datetime | None:
    if ts is None:
        return None
    if isinstance(ts, (int, float)):
        val = float(ts)
        if val > 1e12:
            val /= 1000.0
        if val <= 0:
            return None
        try:
            return datetime.fromtimestamp(val, tz=timezone.utc).astimezone()
        except Exception:
            return None
    s = str(ts).strip()
    if not s:
        return None
    try:
        if s.isdigit():
            return ts_to_local(float(s))
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone()
    except Exception:
        return None


def open_jsonl_lines(path: Path):
    """Yield lines from a .jsonl or .jsonl.zst file without external dependencies where possible."""
    if path.suffix != ".zst":
        try:
            with path.open("r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    yield line
        except OSError:
            return
        return

    # .zst handling
    if _stdlib_zstd is not None:
        try:
            with _stdlib_zstd.open(path, "rt", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    yield line
            return
        except Exception:
            pass

    if _zstandard is not None:
        try:
            dctx = _zstandard.ZstdDecompressor()
            with path.open("rb") as raw, dctx.stream_reader(raw) as reader:
                text = io.TextIOWrapper(reader, encoding="utf-8", errors="ignore")
                for line in text:
                    yield line
            return
        except Exception:
            pass

    if shutil.which("zstd"):
        try:
            proc = subprocess.Popen(
                ["zstd", "-dcq", str(path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                errors="ignore",
            )
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    yield line
            finally:  # also runs when the caller stops reading early
                proc.stdout.close()
                proc.kill()
                proc.wait()
        except Exception:
            return


def load_obj(line: str) -> dict:
    obj = json.loads(line)
    if not isinstance(obj, dict):
        raise ValueError("not a JSON object")
    return obj


def extract_text_field(val: Any) -> str:
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        parts = []
        for item in val:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") in ("text", "input_text", "output_text") and isinstance(item.get("text"), str):
                    parts.append(item["text"])
        return " ".join(parts)
    if isinstance(val, dict):
        return extract_text_field(val.get("content") or val.get("text") or "")
    return ""


def is_typed_text(text: str) -> bool:
    """False for empty text and for context that the tools inject as if the user had typed it."""
    t = text.strip()
    return bool(t) and not t.startswith(("<", "# AGENTS.md instructions", "Caveat: The messages below",
                                        "[Request interrupted", "This session is being continued from a previous"))


def codex_request(text: str) -> str:
    """Drop the attachment list (file names, app text) that Codex puts in front of a typed request."""
    if text.lstrip().startswith("# Files mentioned by the user:"):
        parts = re.split(r"^#+ My request for Codex:?", text, maxsplit=1, flags=re.M)
        return parts[1] if len(parts) > 1 else ""
    return text


def norm_project(raw: str) -> str:
    if not raw:
        return "Unfiled"
    p = raw.strip().strip("/")
    if re.fullmatch(r"(?:-|)(?:Users|home)[-/][^-/]+", p):
        return "Unfiled"  # the home folder itself: its name is the username
    # Handle Claude encoded path directories like -Users-alice-coding-myrepo
    if p.startswith("-Users-") or p.startswith("-home-"):
        segs = [s for s in p.split("-") if s]
        for marker in ("coding", "code", "projects", "src", "dev", "repos", "work"):
            if marker in segs:
                idx = segs.index(marker)
                tail = "-".join(segs[idx + 1 :])
                if tail:
                    return tail
        return segs[-1] if segs else "Unfiled"
    if "/" in p:
        return os.path.basename(p) or "Unfiled"
    return p


def scan_claude(home: Path, year: int) -> tuple[list[dict], list[dict]]:
    sessions: list[dict] = []
    prompts: list[dict] = []
    root = home / ".claude" / "projects"
    if root.is_dir():
        for dp, _, files in os.walk(root):
            dp_path = Path(dp)
            rel_parts = dp_path.relative_to(root).parts
            is_sub = "subagents" in rel_parts
            proj = norm_project(rel_parts[0] if rel_parts else "Unfiled")
            for fn in files:
                if not fn.endswith(".jsonl"):
                    continue
                fp = dp_path / fn
                try:
                    mtime_dt = ts_to_local(fp.stat().st_mtime)
                except OSError:
                    continue
                if not mtime_dt:
                    continue
                msg_count = 0
                has_turns = False
                first_dt = None
                first_prompt = ""
                for line in open_jsonl_lines(fp):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = load_obj(line)
                    except Exception:
                        continue
                    t = obj.get("type")
                    txt = ""
                    has_turns = has_turns or t in ("user", "assistant")
                    if t in ("user", "assistant") and not obj.get("isMeta"):
                        txt = extract_text_field(obj.get("message"))
                        if t == "user" and not is_typed_text(txt):
                            txt = ""
                        if txt.strip():
                            msg_count += 1
                    if first_dt is None and obj.get("timestamp"):
                        first_dt = ts_to_local(obj.get("timestamp"))
                    if not first_prompt and t == "user" and txt:
                        cleaned = scrub(txt, 160)
                        if len(cleaned) >= 8:
                            first_prompt = cleaned
                dt = first_dt or mtime_dt
                if dt.year != year or not has_turns:
                    continue
                sessions.append({
                    "tool": "Claude Code",
                    "kind": "subagent" if is_sub else "main",
                    "project": proj,
                    "dt": dt,
                    "msgs": msg_count,
                    "label": first_prompt,
                })

    hist = home / ".claude" / "history.jsonl"
    if hist.is_file():
        for line in open_jsonl_lines(hist):
            try:
                obj = load_obj(line)
            except Exception:
                continue
            dt = ts_to_local(obj.get("timestamp"))
            if not dt or dt.year != year:
                continue
            txt = scrub(obj.get("display") or "", 200)
            if len(txt) >= 10 and not txt.startswith("/"):
                prompts.append({
                    "tool": "Claude Code",
                    "day": dt.strftime("%Y-%m-%d"),
                    "project": norm_project(obj.get("project") or ""),
                    "text": txt,
                })
    return sessions, prompts


def scan_codex(home: Path, year: int) -> tuple[list[dict], list[dict], int]:
    sessions: list[dict] = []
    prompts: list[dict] = []
    skipped_zst = 0
    can_zst = bool(_stdlib_zstd or _zstandard or shutil.which("zstd"))

    roots = [home / ".codex" / "sessions", home / ".codex" / "archived_sessions"]
    for root in roots:
        if not root.is_dir():
            continue
        for dp, _, files in os.walk(root):
            dp_path = Path(dp)
            for fn in files:
                if not (fn.endswith(".jsonl") or fn.endswith(".jsonl.zst")):
                    continue
                fp = dp_path / fn
                # Fast date parse from filename rollout-YYYY-MM-DDTHH-MM-SS-...
                m_fn = re.search(r"(\d{4})-(\d{2})-(\d{2})T(\d{2})-(\d{2})-(\d{2})", fn)
                dt = None
                if m_fn:
                    try:
                        # Codex names files in local time; the exact UTC start is inside the file
                        dt = datetime(*(int(g) for g in m_fn.groups())).astimezone()
                    except Exception:
                        dt = None
                if dt is None:
                    try:
                        dt = ts_to_local(fp.stat().st_mtime)
                    except OSError:
                        continue
                # A day of slack, because the start time inside the file can differ from its name
                if not dt or year not in ((dt - timedelta(days=1)).year, (dt + timedelta(days=1)).year):
                    continue

                if fp.suffix == ".zst" and not can_zst:
                    if dt.year != year:
                        continue
                    skipped_zst += 1
                    sessions.append({
                        "tool": "Codex",
                        "kind": "main",
                        "project": "Unfiled",
                        "dt": dt,
                        "msgs": 0,
                        "label": "",
                    })
                    continue

                msg_count = 0
                is_sub = False
                proj = "Unfiled"
                first_prompt = ""
                for idx, line in enumerate(open_jsonl_lines(fp)):
                    if idx == 0 and line.strip():
                        try:
                            meta = load_obj(line)
                            payload = meta.get("payload") or meta
                            dt = ts_to_local(payload.get("timestamp") or meta.get("timestamp")) or dt
                            if dt.year != year:
                                break
                            cwd = payload.get("cwd") or ""
                            if cwd:
                                proj = norm_project(cwd)
                            src_val = str(payload.get("source") or "").lower()
                            if "subagent" in src_val or payload.get("parent_thread_id"):
                                is_sub = True
                        except Exception:
                            pass
                    # Only what was said: not tool calls, tool output, reasoning or injected context
                    if '"role"' not in line or '"message"' not in line:
                        continue
                    try:
                        obj = load_obj(line)
                    except Exception:
                        continue
                    pl = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj
                    if pl.get("type") != "message" or pl.get("role") not in ("user", "assistant"):
                        continue
                    raw_txt = extract_text_field(pl.get("content"))
                    if pl["role"] == "user":
                        raw_txt = codex_request(raw_txt)
                    if not raw_txt.strip() or (pl["role"] == "user" and not is_typed_text(raw_txt)):
                        continue
                    msg_count += 1
                    if not first_prompt and pl["role"] == "user":
                        txt = scrub(raw_txt, 160)
                        if len(txt) >= 10:
                            first_prompt = txt
                if dt.year != year:
                    continue
                sessions.append({
                    "tool": "Codex",
                    "kind": "subagent" if is_sub else "main",
                    "project": proj,
                    "dt": dt,
                    "msgs": msg_count,
                    "label": first_prompt,
                })

    hist = home / ".codex" / "history.jsonl"
    if hist.is_file():
        for line in open_jsonl_lines(hist):
            try:
                obj = load_obj(line)
            except Exception:
                continue
            dt = ts_to_local(obj.get("ts") or obj.get("timestamp"))
            if not dt or dt.year != year:
                continue
            txt = scrub(codex_request(obj.get("text") or ""), 200)
            if len(txt) >= 10 and not txt.startswith("/"):
                prompts.append({
                    "tool": "Codex",
                    "day": dt.strftime("%Y-%m-%d"),
                    "project": "",
                    "text": txt,
                })
    return sessions, prompts, skipped_zst


def scan_pi(home: Path, year: int) -> list[dict]:
    sessions: list[dict] = []
    root = home / ".pi" / "agent" / "sessions"
    if not root.is_dir():
        return sessions
    for dp, _, files in os.walk(root):
        dp_path = Path(dp)
        rel = dp_path.relative_to(root).parts
        dir_proj = norm_project("-" + rel[0].strip("-") if rel else "Unfiled")
        for fn in files:
            proj = dir_proj
            if not fn.endswith(".jsonl"):
                continue
            fp = dp_path / fn
            try:
                dt = ts_to_local(fp.stat().st_mtime)
            except OSError:
                continue
            if not dt or dt.year < year:  # last written before the year began
                continue
            msgs = 0
            first_prompt = ""
            for idx, line in enumerate(open_jsonl_lines(fp)):
                try:
                    obj = load_obj(line)
                except Exception:
                    continue
                if idx == 0 and obj.get("type") == "session":
                    dt = ts_to_local(obj.get("timestamp")) or dt
                    if obj.get("cwd"):
                        proj = norm_project(obj["cwd"])
                    continue
                msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
                if msg.get("role") not in ("user", "assistant"):
                    continue
                raw_txt = extract_text_field(msg.get("content"))
                if not raw_txt.strip() or (msg["role"] == "user" and not is_typed_text(raw_txt)):
                    continue
                msgs += 1
                if not first_prompt and msg["role"] == "user":
                    txt = scrub(raw_txt, 160)
                    if len(txt) >= 8:
                        first_prompt = txt
            if dt.year != year:
                continue
            sessions.append({
                "tool": "Pi",
                "kind": "main",
                "project": proj,
                "dt": dt,
                "msgs": msgs,
                "label": first_prompt,
            })
    return sessions


def scan_antigravity(home: Path, year: int) -> tuple[list[dict], list[dict]]:
    sessions: list[dict] = []
    prompts: list[dict] = []
    brain = home / ".gemini" / "antigravity-cli" / "brain"
    if brain.is_dir():
        for fp in brain.glob("*/.system_generated/logs/transcript.jsonl"):
            try:
                dt = ts_to_local(fp.stat().st_mtime)
            except OSError:
                continue
            if not dt or dt.year < year:  # last written before the year began
                continue
            msgs = 0
            first_prompt = ""
            started = None
            for line in open_jsonl_lines(fp):
                try:
                    obj = load_obj(line)
                except Exception:
                    continue
                if started is None:
                    started = ts_to_local(obj.get("created_at"))
                kind = obj.get("type")
                is_user = kind == "USER_INPUT" or obj.get("role") == "user"
                if not (is_user or kind == "PLANNER_RESPONSE" or obj.get("role") == "assistant"):
                    continue
                raw_txt = extract_text_field(obj.get("content") or obj.get("text") or "")
                if is_user:
                    m_req = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", raw_txt, re.S)
                    raw_txt = m_req.group(1) if m_req else raw_txt
                if not raw_txt.strip():
                    continue
                msgs += 1
                if not first_prompt and is_user:
                    txt = scrub(raw_txt, 160)
                    if len(txt) >= 8:
                        first_prompt = txt
            dt = started or dt
            if dt.year != year:
                continue
            sessions.append({
                "tool": "Antigravity",
                "kind": "main",
                "project": "antigravity",
                "dt": dt,
                "msgs": msgs,
                "label": first_prompt,
            })

    hist = home / ".gemini" / "antigravity-cli" / "history.jsonl"
    if hist.is_file():
        for line in open_jsonl_lines(hist):
            try:
                obj = load_obj(line)
            except Exception:
                continue
            dt = ts_to_local(obj.get("timestamp") or obj.get("ts"))
            if not dt or dt.year != year:
                continue
            txt = scrub(obj.get("display") or obj.get("text") or obj.get("prompt") or "", 200)
            if len(txt) >= 10 and not txt.startswith("/"):
                prompts.append({
                    "tool": "Antigravity",
                    "day": dt.strftime("%Y-%m-%d"),
                    "project": "",
                    "text": txt,
                })
    return sessions, prompts


def scan_cursor(home: Path, year: int) -> list[dict]:
    sessions: list[dict] = []
    root = home / ".cursor" / "projects"
    if not root.is_dir():
        return sessions
    # Older versions write agent-transcripts/<id>.jsonl, newer ones agent-transcripts/<id>/<id>.jsonl
    for fp in root.glob("*/agent-transcripts/**/*"):
        if fp.suffix not in (".jsonl", ".txt") or not fp.is_file():
            continue
        parts = fp.relative_to(root).parts
        try:
            dt = ts_to_local(fp.stat().st_mtime)
        except OSError:
            continue
        if not dt or dt.year != year:
            continue
        msgs = 0
        first_prompt = ""
        for line in open_jsonl_lines(fp):
            if fp.suffix == ".txt":
                msgs += line.strip() in ("user:", "assistant:")
                continue
            try:
                obj = load_obj(line)
            except Exception:
                continue
            if obj.get("role") not in ("user", "assistant"):
                continue
            raw_txt = extract_text_field(obj.get("message"))
            if obj["role"] == "user":
                m_query = re.search(r"<user_query>(.*?)</user_query>", raw_txt, re.S)
                raw_txt = m_query.group(1) if m_query else raw_txt
            if not raw_txt.strip() or (obj["role"] == "user" and not is_typed_text(raw_txt)):
                continue
            msgs += 1
            if not first_prompt and obj["role"] == "user":
                txt = scrub(raw_txt, 160)
                if len(txt) >= 8:
                    first_prompt = txt
        sessions.append({
            "tool": "Cursor",
            "kind": "subagent" if "subagents" in parts else "main",
            "project": norm_project("-" + parts[0] if parts[0].startswith(("Users-", "home-")) else parts[0]),
            "dt": dt,
            "msgs": msgs,
            "label": first_prompt,
        })
    return sessions


def scan_memex_web_if_present(home: Path, year: int) -> tuple[list[dict], list[dict]]:
    """Optional: if user already synced ChatGPT/Claude.ai via Memex, include those too (no zips)."""
    sessions: list[dict] = []
    prompts: list[dict] = []
    for sub, label in (("chatgpt", "ChatGPT"), ("claude-ai", "Claude.ai")):
        folder = home / ".memex" / "browser-history" / sub
        if not folder.is_dir():
            continue
        for fp in folder.glob("*.json"):
            try:
                d = json.loads(fp.read_text(encoding="utf-8", errors="ignore"))
            except Exception:
                continue
            recs = d.get("records") or []
            ts_list = [r.get("ts") for r in recs if r.get("ts")]
            if not ts_list:
                continue
            dt = ts_to_local(min(ts_list))
            if not dt or dt.year != year:
                continue
            user_msgs = []
            turn_count = 0
            for r in recs:
                role = r.get("role")
                if role in ("user", "assistant"):
                    turn_count += 1
                if role == "user":
                    t = scrub(r.get("text") or r.get("content") or "", 200)
                    if t:
                        user_msgs.append(t)
            title = scrub(d.get("title") or "", 120)
            sessions.append({
                "tool": label,
                "kind": "main",
                "project": sub,
                "dt": dt,
                "msgs": turn_count,
                "label": title or (user_msgs[0] if user_msgs else ""),
            })
            if user_msgs:
                prompts.append({
                    "tool": label,
                    "day": dt.strftime("%Y-%m-%d"),
                    "project": title,
                    "text": user_msgs[0],
                })
    return sessions, prompts


def scan_git_commits(code_dirs: list[Path], year: int, author_regex: str | None) -> tuple[int, int]:
    """Count unique authored git commit SHAs in the target year across local git repos."""
    if not shutil.which("git"):
        return 0, 0
    if author_regex:
        author_args, me = [f"--author={author_regex}"], None
    else:
        author_args, me = [], set()
        for key in ("user.email", "user.name"):
            r = subprocess.run(["git", "config", "--global", key], text=True, capture_output=True)
            if r.stdout.strip():
                me.add(r.stdout.strip().lower())
        if not me:
            print("Note: no global git user.name or user.email, so commits were not counted (use --author).", file=sys.stderr)
            return 0, 0

    seen_shas: set[str] = set()
    active_repos = 0
    since = f"{year}-01-01 00:00:00"  # without a time, git uses the current time of day
    until = f"{year}-12-31 23:59:59"
    for base in code_dirs:
        if not base.is_dir():
            continue
        for entry in sorted(base.iterdir()):
            if not (entry.is_dir() and (entry / ".git").is_dir()):
                continue
            cmd = ["git", "-C", str(entry), "log", "--no-show-signature", "--format=%H%x09%ae%x09%an", f"--since={since}", f"--until={until}", *author_args, "HEAD"]
            try:
                out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=5)
            except Exception:
                continue
            shas = []
            for row in out.splitlines():
                fields = row.split("\t", 2)
                if len(fields) != 3:
                    continue
                sha, email, name = fields
                if me is None or email.lower() in me or name.lower() in me:
                    shas.append(sha)
            if shas:
                active_repos += 1
                seen_shas.update(shas)
    return len(seen_shas), active_repos


def compute_streak(active_days: list[str]) -> tuple[int, str]:
    if not active_days:
        return 0, "—"
    days = sorted(set(active_days))
    best = cur = 0
    best_range = (days[0], days[0])
    cur_start = days[0]
    prev_ord = None
    for d in days:
        o = datetime.strptime(d, "%Y-%m-%d").toordinal()
        if prev_ord is not None and o == prev_ord + 1:
            cur += 1
        else:
            cur = 1
            cur_start = d
        if cur > best:
            best = cur
            best_range = (cur_start, d)
        prev_ord = o

    def fmt(s: str) -> str:
        dt = datetime.strptime(s, "%Y-%m-%d")
        return f"{MONTH_NAMES[dt.month - 1]} {dt.day}"

    return best, f"{fmt(best_range[0])} → {fmt(best_range[1])}"


def pick_archetype(main_sessions: int, sub_sessions: int, late_night_pct: float, tools: Counter[str]) -> str:
    """A title the numbers support, for when no model writes one."""
    if sub_sessions > main_sessions:
        return "The Subagent Commander"
    if late_night_pct >= 30:
        return "The Late-Night Builder"
    if len(tools) >= 4:
        return "The Tool Collector"
    return f"The {tools.most_common(1)[0][0]} Regular"


def build_chapters(sessions: list[dict]) -> list[dict]:
    """The year in up to 5 chapters, saying only what the counts show.

    By quarter, or by month and then week when the logs cover less time: Claude Code keeps 30 days by default.
    """
    def quarter(dt):
        return (dt.month - 1) // 3, f"Q{(dt.month - 1) // 3 + 1}"

    def month(dt):
        return dt.month, MONTH_NAMES[dt.month - 1].upper()

    def week(dt):
        first = (dt.day - 1) // 7 * 7 + 1
        last = min(first + 6, calendar.monthrange(dt.year, dt.month)[1])
        return dt.month * 100 + first, f"{MONTH_NAMES[dt.month - 1].upper()} {first}" + (f"–{last}" if last > first else "")

    best: dict = {}
    for period in (quarter, month, week):
        groups: dict = defaultdict(Counter)
        for s in sessions:
            groups[period(s["dt"])][s["tool"]] += 1
        if len(groups) > len(best):
            best = groups
        if len(best) >= 3:
            break

    size = {key: sum(tools.values()) for key, tools in best.items()}
    keys = sorted(sorted(size, key=lambda k: size[k], reverse=True)[:5])
    top = max(keys, key=lambda k: size[k])
    chapters, prev, prev_tool = [], 0, ""
    # Each list is used in order, so no two cards share a title (5 at most, so 4 besides the top one)
    titles = {
        "leap": iter(("Liftoff", "Going Big", "Another Leap")),
        "up": iter(("Picking Up", "Gaining Speed", "Still Climbing")),
        "same": iter(("Holding Steady", "Same Again", "Steady On", "No Change")),
        "down": iter(("Cooling Off", "Easing Back", "Quieter Still", "Winding Down")),
    }
    for key in keys:
        n, tool = size[key], best[key].most_common(1)[0][0]
        move = "leap" if n >= 3 * prev else "up" if n > prev else "same" if n == prev else "down"
        title = "Full Velocity" if key == top else "Warming Up" if not chapters else next(titles[move])
        if not chapters:
            note = f"mostly {tool}"
        elif tool != prev_tool:
            note = f"now mostly {tool}"
        else:
            note = "same as before" if move == "same" else f"{'down' if move == 'down' else 'up'} from {prev:,}"
        chapters.append({"period": key[1], "title": title, "stat": f"{n:,}",
                         "desc": f"session{'' if n == 1 else 's'}, {note}"})
        prev, prev_tool = n, tool
    return chapters


def main() -> int:
    ap = argparse.ArgumentParser(description="Scan local AI coding agent sessions for ai-wrapped.")
    ap.add_argument("--year", type=int, default=default_year(), help="Calendar year to analyze (default: this year, or last year during January)")
    ap.add_argument("--out-dir", default="output", help="Output directory for data.json and digests.json")
    ap.add_argument("--code-dir", action="append", default=[], help="Code folder(s) to scan for authored git commits")
    ap.add_argument("--no-git", action="store_true", help="Skip scanning local git commits")
    ap.add_argument("--author", default=None, help="Git author filter regex (defaults to global git user.name/email)")
    ap.add_argument("--include-prompts", action="store_true",
                    help="Put your own prompts and project names into the video data (default: numbers only)")
    args = ap.parse_args()

    home = Path.home()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    for name, key in (("data.json", "headline_stats"), ("digests.json", "sampled_prompts")):
        old = out_dir / name
        if old.exists() and f'"{key}"' not in old.read_text(encoding="utf-8", errors="ignore"):
            print(f"ERROR: {old} was not made by ai-wrapped, so it was left alone. Choose another --out-dir.", file=sys.stderr)
            return 1

    all_sessions: list[dict] = []
    all_prompts: list[dict] = []

    c_sess, c_prompts = scan_claude(home, args.year)
    all_sessions.extend(c_sess)
    all_prompts.extend(c_prompts)

    x_sess, x_prompts, skipped_zst = scan_codex(home, args.year)
    all_sessions.extend(x_sess)
    all_prompts.extend(x_prompts)

    all_sessions.extend(scan_pi(home, args.year))

    a_sess, a_prompts = scan_antigravity(home, args.year)
    all_sessions.extend(a_sess)
    all_prompts.extend(a_prompts)

    all_sessions.extend(scan_cursor(home, args.year))

    w_sess, w_prompts = scan_memex_web_if_present(home, args.year)
    all_sessions.extend(w_sess)
    all_prompts.extend(w_prompts)

    if not all_sessions:
        print(f"No {args.year} AI sessions found in ~/.claude, ~/.codex, ~/.pi, ~/.cursor, or ~/.gemini. Try --year {args.year - 1}.", file=sys.stderr)
        return 1

    # Aggregate exact stats
    tool_counts: Counter[str] = Counter()
    monthly_web = [0] * 12
    monthly_cli_main = [0] * 12
    monthly_cli_all = [0] * 12
    hours: Counter[int] = Counter()
    dows: Counter[str] = Counter()
    day_counts: Counter[str] = Counter()
    projects: Counter[str] = Counter()
    main_sessions = 0
    sub_sessions = 0
    total_msgs = 0

    for s in all_sessions:
        tool = s["tool"]
        dt: datetime = s["dt"]
        m_idx = dt.month - 1
        tool_counts[tool] += 1
        total_msgs += int(s["msgs"])
        is_web = tool in ("ChatGPT", "Claude.ai")
        if is_web:
            monthly_web[m_idx] += 1
            main_sessions += 1
        else:
            monthly_cli_all[m_idx] += 1
            if s["kind"] == "main":
                monthly_cli_main[m_idx] += 1
                main_sessions += 1
            else:
                sub_sessions += 1
        if s["kind"] == "main":
            hours[dt.hour] += 1
            dows[dt.strftime("%A")] += 1
            day_counts[dt.strftime("%Y-%m-%d")] += 1
            if s["project"] and s["project"] != "Unfiled":
                projects[s["project"]] += 1

    total_sessions = main_sessions + sub_sessions
    streak_days, streak_range = compute_streak(list(day_counts.keys()))
    peak_hour = hours.most_common(1)[0][0] if hours else 14
    peak_hour_label = f"{(peak_hour % 12) or 12} {'AM' if peak_hour < 12 else 'PM'}"
    tz_abbr = datetime.now().astimezone().tzname() or ""
    if tz_abbr and len(tz_abbr) <= 5:
        peak_hour_label = f"{peak_hour_label} {tz_abbr}"
    total_h = sum(hours.values()) or 1
    late_night_pct = round(100.0 * sum(hours[h] for h in (22, 23, 0, 1, 2, 3, 4)) / total_h, 1)
    after_mid_pct = round(100.0 * sum(hours[h] for h in (0, 1, 2, 3, 4)) / total_h, 1)
    busiest_dow = dows.most_common(1)[0][0] if dows else "Tuesday"
    busiest_day_str = "—"
    if day_counts:
        bd, bc = day_counts.most_common(1)[0]
        bdt = datetime.strptime(bd, "%Y-%m-%d")
        busiest_day_str = f"{MONTH_NAMES[bdt.month - 1]} {bdt.day} ({bc} main)"

    # Optional git commits
    if args.no_git:
        commits, active_repos = 0, 0
    else:
        code_dirs = [Path(p).expanduser() for p in args.code_dir] if args.code_dir else [
            home / d for d in ("coding", "code", "projects", "Developer", "src", "repos") if (home / d).is_dir()
        ]
        commits, active_repos = scan_git_commits(code_dirs, args.year, args.author)

    tools_list = [
        {"name": name, "sessions": cnt, "accent": TOOL_ACCENTS.get(name, "#0038FF")}
        for name, cnt in tool_counts.most_common()
    ]

    monthly_list = []
    for i, mname in enumerate(MONTH_NAMES):
        monthly_list.append({
            "month": mname,
            "web": monthly_web[i],
            "cli_main": monthly_cli_main[i],
            "cli_all": monthly_cli_all[i],
            "total": monthly_web[i] + monthly_cli_all[i],
        })

    # Build default stats-only data.json (summarize.py enriches archetype, arc_chapters, milestones, wild_and_funny_queries)
    chapters = build_chapters(all_sessions)

    # Numbers only unless asked: prompts and project names can identify clients, people and private work
    if args.include_prompts:
        cards = [
            {
                "category": "LONGEST CHATS" if i < 3 else "OTHER HITS",
                "tag": f"{s['tool']} · {MONTH_NAMES[s['dt'].month - 1]} {s['dt'].day}",
                "quote": s["label"],
                "sub": f"{s['project']} · {s['msgs']:,} message{'' if s['msgs'] == 1 else 's'}",
            }
            for i, s in enumerate(sorted([x for x in all_sessions if x["kind"] == "main" and len(x["label"]) >= 18], key=lambda x: x["msgs"], reverse=True)[:6])
        ]
    else:
        cards = []
    if not cards:
        longest = max(all_sessions, key=lambda s: s["msgs"])
        ld = longest["dt"]
        top_tool, top_count = tool_counts.most_common(1)[0]
        cards = [
            {"category": category, "tag": tag, "quote": quote, "sub": sub, "plain": True}
            for category, tag, quote, sub in (
                ("THE HABITS", "Favorite day", f"{busiest_dow}s", "More main sessions than any other day of the week"),
                ("THE HABITS", "Peak hour", peak_hour_label, "When the most main sessions started"),
                ("THE HABITS", "After midnight", f"{after_mid_pct}%", "Main sessions started between 12 and 5 AM"),
                ("THE EXTREMES", "Biggest day", busiest_day_str.replace(" main)", " sessions)"), "Most main sessions started in one day"),
                ("THE EXTREMES", "Longest conversation", f"{longest['msgs']:,} messages", f"{longest['tool']} · {MONTH_NAMES[ld.month - 1]} {ld.day}"),
                ("THE EXTREMES", "Go-to tool", top_tool, f"{top_count:,} sessions, {100 * top_count / total_sessions:.0f}% of the total"),
            )
            if quote != "0 messages"
        ]
    data = {
        "year": args.year,
        "archetype": pick_archetype(main_sessions, sub_sessions, late_night_pct, tool_counts),
        "tagline": f"{total_sessions:,} session{'' if total_sessions == 1 else 's'} across {len(tools_list)} AI tool{'' if len(tools_list) == 1 else 's'} — counted from the logs on my own machine.",
        "headline_stats": {
            "total_sessions": total_sessions,
            "main_sessions": main_sessions,
            "subagent_sessions": sub_sessions,
            "total_messages": total_msgs,
            "unique_git_commits": commits,
            "active_repos": active_repos,
            "tools_used": len(tools_list),
            "active_days": len(day_counts),
            "streak_days": streak_days,
            "streak_range": streak_range,
            "peak_hour_et": peak_hour_label,
            "late_night_pct": late_night_pct,
            "after_midnight_pct": after_mid_pct,
            "busiest_day_of_week": busiest_dow,
            "busiest_single_day": busiest_day_str,
        },
        "tools": tools_list,
        "monthly": monthly_list,
        "arc_title": "How it escalated" if len(chapters) > 1 and chapters[-1]["title"] == "Full Velocity" else "How it went",
        "arc_chapters": chapters,
        "wild_and_funny_queries": cards,
        "cta": {
            "headline": f"Generate your own {args.year} AI Wrapped — runs on your machine",
            "command": "git clone https://github.com/omarjmh/ai-wrapped && cd ai-wrapped && ./wrap.sh",
            "subline": "Open source · local by default · github.com/omarjmh/ai-wrapped",
        },
    }

    # Prepare scrubbed digest for summarize.py
    by_month_sessions: dict[str, list[dict]] = defaultdict(list)
    for s in all_sessions:
        if s["kind"] == "main" and s["label"]:
            ym = s["dt"].strftime("%Y-%m")
            by_month_sessions[ym].append({
                "day": s["dt"].strftime("%Y-%m-%d"),
                "tool": s["tool"],
                "project": s["project"],
                "msgs": s["msgs"],
                "label": s["label"],
            })

    sampled_prompts: list[dict] = []
    if all_prompts:
        all_prompts.sort(key=lambda x: x["day"])
        step = max(1, len(all_prompts) // 250)
        sampled_prompts = all_prompts[::step][:250]

    digests = {
        "year": args.year,
        "top_projects": projects.most_common(25),
        "monthly_top_sessions": {
            ym: sorted(lst, key=lambda x: x["msgs"], reverse=True)[:25]
            for ym, lst in sorted(by_month_sessions.items())
        },
        "sampled_prompts": sampled_prompts,
    }

    (out_dir / "data.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    (out_dir / "digests.json").write_text(json.dumps(digests, indent=2), encoding="utf-8")

    if skipped_zst:
        print(f"Note: {skipped_zst} compressed Codex .zst files were counted by date/filename only (install zstd to read inside them).")
    print(f"Scanned {args.year}: {total_sessions:,} session{'' if total_sessions == 1 else 's'}. Wrote {out_dir / 'data.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
