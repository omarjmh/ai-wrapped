#!/usr/bin/env python3
"""
ai-wrapped preview — prints your numbers and writes output/preview.html, one self-contained page
that plays the animation in any modern browser. Standard library only, no server, no network.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MARKER = "<!-- made by ai-wrapped -->"


def count(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def summary(data: dict) -> str:
    h = data["headline_stats"]
    lines = [
        f"  Your {data['year']} AI Wrapped: {data['archetype']}",
        "",
        f"  {count(h['total_sessions'], 'session')} in {count(h['tools_used'], 'tool')}, on {count(h['active_days'], 'day')}",
        f"  {count(h['total_messages'], 'message')}",
        f"  Longest streak: {count(h['streak_days'], 'day')} ({h['streak_range']})",
        f"  Peak hour: {h['peak_hour_et']}, with {h['late_night_pct']}% late at night",
    ]
    if h.get("unique_git_commits"):
        lines.append(f"  {count(h['unique_git_commits'], 'git commit')} in {count(h['active_repos'], 'repo')}")
    lines.append("")
    widest = max((len(t["name"]) for t in data["tools"]), default=0)
    lines += [f"  {t['name']:<{widest}}  {t['sessions']:>7,}" for t in data["tools"]]
    return "\n".join(lines)


def build_page(data: dict, theme: str, command: str) -> str:
    page = (ROOT / "render" / "player.html").read_text(encoding="utf-8")
    scene = (ROOT / "render" / "scene.html").read_text(encoding="utf-8")
    payload = json.dumps({"scene": scene, "data": data, "theme": theme, "command": command})
    # Escaped so nothing in the data can end the script element early
    return page.replace("/*PAYLOAD*/null", payload.replace("<", "\\u003c"), 1)


def main() -> int:
    ap = argparse.ArgumentParser(description="Print the numbers and write the browser preview.")
    ap.add_argument("--out-dir", default="output")
    ap.add_argument("--theme", choices=["editorial", "acid", "solar", "synth"], default="editorial")
    ap.add_argument("--command", default="./wrap.sh --video", help="Command the page offers for making the video")
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    try:
        data = json.loads((out_dir / "data.json").read_text(encoding="utf-8"))
        text = summary(data)
    except FileNotFoundError:
        print(f"ERROR: {out_dir / 'data.json'} not found. Run ./wrap.sh first.", file=sys.stderr)
        return 1
    except (ValueError, KeyError, TypeError) as exc:
        print(f"ERROR: {out_dir / 'data.json'} is not valid ({type(exc).__name__}: {exc}). Fix it, or run ./wrap.sh to make it again.", file=sys.stderr)
        return 1

    page = out_dir / "preview.html"
    if page.exists() and MARKER not in page.read_text(encoding="utf-8", errors="ignore")[:500]:
        print(f"ERROR: {page} was not made by ai-wrapped, so it was left alone. Choose another --out-dir.", file=sys.stderr)
        return 1
    page.write_text(build_page(data, args.theme, args.command), encoding="utf-8")
    print(f"\n{text}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
