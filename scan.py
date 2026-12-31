#!/usr/bin/env python3
"""
ai-wrapped scanner — 100% local, stdlib-only scanner for local AI coding agent sessions.

Reads local session files from:
  - Claude Code      (~/.claude/projects/**/*.jsonl + ~/.claude/history.jsonl)
  - Codex            (~/.codex/sessions/**/*.{jsonl,jsonl.zst} + archived_sessions + history.jsonl)
  - Pi               (~/.pi/agent/sessions/**/*.jsonl)
  - Antigravity CLI  (~/.gemini/antigravity-cli/brain/**/transcript.jsonl + history.jsonl)
  - Cursor           (~/.cursor/projects/**/agent-transcripts/*)
  - OpenCode         (~/.local/share/opencode/**/*)
  - Optional Memex   (~/.memex/browser-history/{chatgpt,claude-ai}/*.json, ONLY if already present)

Never uploads anything. Scrubs secrets, tokens, emails, and IP addresses from prompt excerpts.
"""
from __future__ import annotations

import argparse
import glob
import io
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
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
    "OpenCode": "#52525B",
}

SECRET_RE = re.compile(
    r"(?i)("
    r"sk-(?:proj-|ant-)?[a-z0-9_-]{16,}|"
    r"gh[pousr]_[a-z0-9]{20,}|"
    r"AKIA[0-9A-Z]{16}|"
    r"xox[baprs]-[a-z0-9-]{16,}|"
    r"Bearer\s+[A-Za-z0-9._-]{20,}|"
    r"(?:api[_-]?key|secret|token|password|passwd)\s*[:=]\s*['\"]?[^\s'\",;]{8,}|"
    r"-----BEGIN [A-Z ]+ PRIVATE KEY-----|"
    r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}|"
    r"\b(?:\d{1,3}\.){3}\d{1,3}\b"
    r")"
)


def scrub(text: str, max_len: int = 220) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"\s+", " ", str(text)).strip()
    cleaned = SECRET_RE.sub("[REDACTED]", cleaned)
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip() + "…"
    return cleaned


def local_tz():
    return datetime.now().astimezone().tzinfo


def ts_to_local(ts: float | int | str | None) -> datetime | None:
    if ts is None:
        return None
    tz = local_tz()
    if isinstance(ts, (int, float)):
        val = float(ts)
        if val > 1e12:
            val /= 1000.0
        if val <= 0:
            return None
        try:
            return datetime.fromtimestamp(val, tz=timezone.utc).astimezone(tz)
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
        return dt.astimezone(tz)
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
            for line in proc.stdout:
                yield line
            proc.wait(timeout=10)
            return
        except Exception:
            return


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


def norm_project(raw: str) -> str:
    if not raw:
        return "Unfiled"
    p = raw.strip().strip("/")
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
                first_dt = None
                first_prompt = ""
                for line in open_jsonl_lines(fp):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    t = obj.get("type")
                    if t in ("user", "assistant"):
                        msg_count += 1
                    if first_dt is None and obj.get("timestamp"):
                        first_dt = ts_to_local(obj.get("timestamp"))
                    if not first_prompt and t == "user":
                        txt = extract_text_field((obj.get("message") or {}).get("content"))
                        cleaned = scrub(txt, 160)
                        if len(cleaned) >= 8 and not cleaned.startswith("<"):
                            first_prompt = cleaned
                dt = first_dt or mtime_dt
                if dt.year != year:
                    continue
                sessions.append({
                    "tool": "Claude Code",
                    "kind": "subagent" if is_sub else "main",
                    "project": proj,
                    "dt": dt,
                    "msgs": max(1, msg_count),
                    "label": first_prompt,
                })

    hist = home / ".claude" / "history.jsonl"
    if hist.is_file():
        for line in open_jsonl_lines(hist):
            try:
                obj = json.loads(line)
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
                        dt = datetime(
                            int(m_fn.group(1)), int(m_fn.group(2)), int(m_fn.group(3)),
                            int(m_fn.group(4)), int(m_fn.group(5)), int(m_fn.group(6)),
                            tzinfo=timezone.utc,
                        ).astimezone(local_tz())
                    except Exception:
                        dt = None
                if dt is None:
                    try:
                        dt = ts_to_local(fp.stat().st_mtime)
                    except OSError:
                        continue
                if not dt or dt.year != year:
                    continue

                if fp.suffix == ".zst" and not can_zst:
                    skipped_zst += 1
                    sessions.append({
                        "tool": "Codex",
                        "kind": "main",
                        "project": "Unfiled",
                        "dt": dt,
                        "msgs": 1,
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
                            meta = json.loads(line)
                            payload = meta.get("payload") or meta
                            cwd = payload.get("cwd") or ""
                            if cwd:
                                proj = norm_project(cwd)
                            src_val = str(payload.get("source") or "").lower()
                            if "subagent" in src_val or payload.get("parent_thread_id"):
                                is_sub = True
                        except Exception:
                            pass
                    if '"type":"response_item"' in line or '"type": "response_item"' in line or '"role":"user"' in line or '"role":"assistant"' in line:
                        msg_count += 1
                        if not first_prompt and '"role":"user"' in line:
                            try:
                                obj = json.loads(line)
                                pl = obj.get("payload") or obj
                                if pl.get("role") == "user":
                                    txt = scrub(extract_text_field(pl.get("content")), 160)
                                    if len(txt) >= 10 and not txt.startswith("<"):
                                        first_prompt = txt
                            except Exception:
                                pass
                sessions.append({
                    "tool": "Codex",
                    "kind": "subagent" if is_sub else "main",
                    "project": proj,
                    "dt": dt,
                    "msgs": max(1, msg_count),
                    "label": first_prompt,
                })

    hist = home / ".codex" / "history.jsonl"
    if hist.is_file():
        for line in open_jsonl_lines(hist):
            try:
                obj = json.loads(line)
            except Exception:
                continue
            dt = ts_to_local(obj.get("ts") or obj.get("timestamp"))
            if not dt or dt.year != year:
                continue
            txt = scrub(obj.get("text") or "", 200)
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
        proj = norm_project(rel[0].strip("-") if rel else "Unfiled")
        for fn in files:
            if not fn.endswith(".jsonl"):
                continue
            fp = dp_path / fn
            try:
                dt = ts_to_local(fp.stat().st_mtime)
            except OSError:
                continue
            if not dt or dt.year != year:
                continue
            msgs = 0
            first_prompt = ""
            for line in open_jsonl_lines(fp):
                if '"role":"user"' in line or '"role":"assistant"' in line or '"type":"message"' in line:
                    msgs += 1
                    if not first_prompt and '"role":"user"' in line:
                        try:
                            obj = json.loads(line)
                            msg = obj.get("message") or obj
                            if msg.get("role") == "user":
                                txt = scrub(extract_text_field(msg.get("content")), 160)
                                if len(txt) >= 8:
                                    first_prompt = txt
                        except Exception:
                            pass
            sessions.append({
                "tool": "Pi",
                "kind": "main",
                "project": proj,
                "dt": dt,
                "msgs": max(1, msgs),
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
            if not dt or dt.year != year:
                continue
            msgs = 0
            first_prompt = ""
            for line in open_jsonl_lines(fp):
                msgs += 1
                if not first_prompt and '"role":"user"' in line:
                    try:
                        obj = json.loads(line)
                        txt = scrub(extract_text_field(obj.get("content") or obj.get("text") or ""), 160)
                        if len(txt) >= 8:
                            first_prompt = txt
                    except Exception:
                        pass
            sessions.append({
                "tool": "Antigravity",
                "kind": "main",
                "project": "antigravity",
                "dt": dt,
                "msgs": max(1, msgs),
                "label": first_prompt,
            })

    hist = home / ".gemini" / "antigravity-cli" / "history.jsonl"
    if hist.is_file():
        for line in open_jsonl_lines(hist):
            try:
                obj = json.loads(line)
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
    for fp in root.glob("*/agent-transcripts/*"):
        if not fp.is_file():
            continue
        try:
            dt = ts_to_local(fp.stat().st_mtime)
        except OSError:
            continue
        if not dt or dt.year != year:
            continue
        msgs = sum(1 for _ in open_jsonl_lines(fp))
        sessions.append({
            "tool": "Cursor",
            "kind": "main",
            "project": norm_project(fp.parent.parent.name),
            "dt": dt,
            "msgs": max(1, msgs),
            "label": "",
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
                "msgs": max(1, turn_count),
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
    if not author_regex:
        try:
            name = subprocess.check_output(["git", "config", "--global", "user.name"], text=True, stderr=subprocess.DEVNULL).strip()
            email = subprocess.check_output(["git", "config", "--global", "user.email"], text=True, stderr=subprocess.DEVNULL).strip()
            parts = [re.escape(x) for x in (name, email) if x]
            author_regex = "\\|".join(parts) if parts else None
        except Exception:
            author_regex = None

    seen_shas: set[str] = set()
    active_repos = 0
    since = f"{year}-01-01"
    until = f"{year}-12-31 23:59:59"
    for base in code_dirs:
        if not base.is_dir():
            continue
        for entry in sorted(base.iterdir()):
            if not (entry.is_dir() and (entry / ".git").is_dir()):
                continue
            cmd = ["git", "-C", str(entry), "rev-list", f"--since={since}", f"--until={until}", "HEAD"]
            if author_regex:
                cmd.insert(-1, f"--author={author_regex}")
            try:
                out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=5)
            except Exception:
                continue
            shas = [s.strip() for s in out.splitlines() if s.strip()]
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


def main() -> int:
    ap = argparse.ArgumentParser(description="Scan local AI coding agent sessions for ai-wrapped.")
    ap.add_argument("--year", type=int, default=datetime.now().year, help="Calendar year to analyze")
    ap.add_argument("--out-dir", default="output", help="Output directory for data.json and digests.json")
    ap.add_argument("--handle", default=os.environ.get("USER", "Builder"), help="Display handle/name for cards")
    ap.add_argument("--code-dir", action="append", default=[], help="Code folder(s) to scan for authored git commits")
    ap.add_argument("--no-git", action="store_true", help="Skip scanning local git commits")
    ap.add_argument("--author", default=None, help="Git author filter regex (defaults to global git user.name/email)")
    args = ap.parse_args()

    home = Path.home()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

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
        print(f"No {args.year} AI sessions found in ~/.claude, ~/.codex, ~/.pi, ~/.cursor, or ~/.gemini.", file=sys.stderr)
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
    peak_month = max(monthly_list, key=lambda x: x["total"])
    data = {
        "year": args.year,
        "handle": args.handle,
        "archetype": "The Local-First AI Builder",
        "tagline": f"{total_sessions:,} sessions across {len(tools_list)} AI tools — 100% locally scanned from your own machine.",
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
        "arc_chapters": [
            {"period": "Q1", "title": "Getting Started", "desc": "Early chats and workflow experiments"},
            {"period": "Q2", "title": "Building Momentum", "desc": f"Top projects taking shape ({', '.join(p for p, _ in projects.most_common(2)) or 'local repos'})"},
            {"period": "Q3", "title": "Daily Driver", "desc": f"{streak_days}-day streak kicking into gear"},
            {"period": "Q4", "title": "Full Velocity", "desc": f"Peaked in {peak_month['month']} with {peak_month['total']:,} sessions"},
        ],
        "wild_and_funny_queries": [
            {
                "category": "HIGHLIGHT",
                "tag": f"{s['tool']} · {MONTH_NAMES[s['dt'].month - 1]} {s['dt'].day}",
                "quote": s["label"],
                "sub": f"{s['project']} · {s['msgs']} messages",
            }
            for s in sorted([x for x in all_sessions if x["kind"] == "main" and len(x["label"]) >= 18], key=lambda x: x["msgs"], reverse=True)[:6]
        ],
        "cta": {
            "headline": f"Generate your own {args.year} AI Wrapped — 100% local",
            "command": "git clone https://github.com/omarjmh/ai-wrapped && cd ai-wrapped && ./wrap.sh",
            "subline": "Open source · zero cloud uploads · github.com/omarjmh/ai-wrapped",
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

    print(f"Scanned {args.year}: {total_sessions:,} sessions ({main_sessions:,} main + {sub_sessions:,} subagent), {total_msgs:,} messages across {len(tools_list)} tools.")
    print(f"Active days: {len(day_counts)} | Longest streak: {streak_days}d ({streak_range}) | Peak: {peak_hour_label} | Late night: {late_night_pct}%")
    if commits:
        print(f"Git commits: {commits:,} unique commits across {active_repos} repos.")
    if skipped_zst:
        print(f"Note: {skipped_zst} compressed Codex .zst files were counted by date/filename only (install zstd to read inside them).")
    print(f"Wrote {out_dir / 'data.json'} and {out_dir / 'digests.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
