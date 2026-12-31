#!/usr/bin/env python3
"""
ai-wrapped summarizer — turns scrubbed local digests into your archetype, 5-chapter arc,
monthly milestones, and 6 wild/funny public-safe queries in output/data.json.

Off by default. With --llm, the scrubbed excerpts, project names and stats are sent to the backend
you choose; only a model served from your own machine keeps them there. Backends:
  - auto    (first available: OPENAI_API_KEY, then claude, then codex)
  - claude  (existing local Claude Code CLI: `claude -p`)
  - codex   (existing local Codex CLI: `codex exec`)
  - openai  (any OpenAI-compatible endpoint: Ollama, vLLM, DeepSeek, LM Studio, or OpenAI API)
  - none    (default: keep the stats-only version without calling any model)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from scan import scrub

PROMPT_TEMPLATE = """You are writing the editorial copy for a punchy, scroll-stopping {year} AI Year in Review video.
You are given exact verified stats and secret-scrubbed excerpts from the user's {year} local AI history.

STRICT PRIVACY & ACCURACY RULES:
1. NEVER invent numbers. Use only facts present in the data.
2. STRICTLY EXCLUDE anything private, sensitive, or potentially embarrassing to share publicly: no real names of family/partners/employers/clients, no medical/health/therapy details, no financial account details or trades, no job applications, no credentials/keys/internal IPs/URLs.
3. Make the writing sharp, witty, specific, zero-flattery, and entertaining.

Return ONLY valid JSON matching this exact schema (no markdown fences, no commentary):
{{
  "archetype": "Short 4-7 word punchy archetype title (e.g. 'The Fleet Admiral of a One-Man Datacenter')",
  "tagline": "One sharp, funny, honest sentence (<= 115 chars) summarizing their year",
  "monthly_milestones": {{
    "Jun": "Short 2-3 word milestone (pick 4-6 key months only, <= 18 chars each)"
  }},
  "arc_chapters": [
    {{"period": "JAN", "title": "2-3 word title", "desc": "Short punchy line <= 52 chars"}}
  ],
  "wild_and_funny_queries": [
    {{
      "category": "WILD DEEP DIVE",
      "tag": "Tool · Mon DD",
      "quote": "Actual interesting/ambitious real query from the data (<= 88 chars)",
      "sub": "Short crisp context line (<= 65 chars)"
    }}
  ]
}}

Requirements:
- `arc_chapters`: exactly 4 or 5 chronological chapters spanning their active months.
- `wild_and_funny_queries`: exactly 6 items — 3 with `"category": "WILD DEEP DIVE"` (the coolest, weirdest, most ambitious technical/intellectual questions) and 3 with `"category": "UNHINGED / FUNNY"` (genuinely funny, relatable, or absurd real prompts from the data).

STATS:
{stats_json}

DIGESTS:
{digests_json}
"""


def extract_json_object(raw: str) -> dict:
    raw = raw.strip()
    # Strip markdown fences if present
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    # CLIs can print other text, even with braces, around the answer: take the object with our keys
    decoder, pos = json.JSONDecoder(), raw.find("{")
    while pos != -1:
        try:
            obj, _ = decoder.raw_decode(raw, pos)
            if isinstance(obj, dict) and ("archetype" in obj or "wild_and_funny_queries" in obj):
                return obj
        except ValueError:
            pass
        pos = raw.find("{", pos + 1)
    raise ValueError("the model's answer did not contain the expected JSON")


def call_claude(prompt: str, model: str | None) -> str:
    # The prompt goes over stdin: Linux caps one argument at 128 KB, and arguments show up in `ps`
    # No tools, and no saved session: the digest should not become next year's history
    cmd = ["claude", "-p", "--output-format", "text", "--tools", "", "--no-session-persistence"]
    if model:
        cmd.extend(["--model", model])
    return subprocess.check_output(cmd, text=True, input=prompt, timeout=300)


def call_codex(prompt: str, model: str | None) -> str:
    cmd = ["codex", "exec", "--skip-git-repo-check", "-s", "read-only", "--ephemeral"]
    if model:
        cmd.extend(["-m", model])
    return subprocess.check_output([*cmd, "-"], text=True, input=prompt, timeout=300)


def call_openai_compat(prompt: str, base_url: str, model: str, api_key: str) -> str:
    url = base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=180) as r:
        resp = json.loads(r.read().decode())
    content = resp["choices"][0]["message"].get("content")
    if not content:
        raise ValueError("the model returned no text (a reasoning model may have hit its output limit)")
    return content


def detect_backend(requested: str, base_url: str | None) -> str:
    if requested != "auto":
        return requested
    if base_url or os.environ.get("OPENAI_API_KEY"):
        return "openai"
    if shutil.which("claude"):
        return "claude"
    if shutil.which("codex"):
        return "codex"
    return "none"


def is_this_machine(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "::1") or re.fullmatch(r"127(\.\d{1,3}){3}", host) is not None


def scrub_all(value):
    """Redact secrets from everything the model wrote before it can reach the video."""
    if isinstance(value, str):
        return scrub(value, 300)
    if isinstance(value, list):
        return [scrub_all(v) for v in value]
    if isinstance(value, dict):
        return {k: scrub_all(v) for k, v in value.items()}
    return value


def complete_items(items, keys: tuple[str, ...]) -> list[dict]:
    """Only the items the renderer can draw: every key present, with text in it."""
    return [i for i in items if isinstance(i, dict) and all(isinstance(i.get(k), str) and i[k].strip() for k in keys)
            ] if isinstance(items, list) else []


def main() -> int:
    ap = argparse.ArgumentParser(description="Synthesize archetype, arc, and wild/funny queries into data.json.")
    ap.add_argument("--out-dir", default="output")
    ap.add_argument("--llm", choices=["auto", "claude", "codex", "openai", "none"], default="none")
    ap.add_argument("--model", default=None, help="Optional model override")
    ap.add_argument("--base-url", default=os.environ.get("OPENAI_BASE_URL"), help="OpenAI-compatible base URL (e.g. http://localhost:11434/v1)")
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    data_path = out_dir / "data.json"
    digests_path = out_dir / "digests.json"
    data = json.loads(data_path.read_text(encoding="utf-8"))
    digests = json.loads(digests_path.read_text(encoding="utf-8"))

    backend = detect_backend(args.llm, args.base_url)
    if backend == "none":
        print("LLM step skipped, nothing sent anywhere. Add --llm claude, codex or openai for written copy and quotes.")
        return 0

    # Keep digest comfortably sized for any model context window
    compact_digests = {
        "top_projects": digests.get("top_projects", [])[:20],
        "monthly_top_sessions": {
            k: v[:12] for k, v in (digests.get("monthly_top_sessions") or {}).items()
        },
        "sampled_prompts": (digests.get("sampled_prompts") or [])[:160],
    }
    prompt = PROMPT_TEMPLATE.format(
        year=data["year"],
        stats_json=json.dumps({
            "headline_stats": data["headline_stats"],
            "tools": data["tools"],
            "monthly": data["monthly"],
        }),
        digests_json=json.dumps(compact_digests),
    )

    base = args.base_url or "https://api.openai.com/v1"
    local = backend == "openai" and is_this_machine(base)
    dest = {"claude": "Anthropic, through your claude CLI", "codex": "the model provider set in your codex CLI"}.get(
        backend, f"{urlparse(base).hostname}{' (this machine)' if local else ''}")
    print(f"Sending scrubbed prompt excerpts, project names and stats to {dest}...", flush=True)
    if not local:
        # Changed before the call: a failed request may still have sent the data, so do not claim it ran locally
        data["cta"]["headline"] = f"Generate your own {data['year']} AI Wrapped — in a few minutes"
        data_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        if backend == "claude":
            raw = call_claude(prompt, args.model)
        elif backend == "codex":
            raw = call_codex(prompt, args.model)
        elif backend == "openai":
            model = args.model or os.environ.get("OPENAI_MODEL") or "gpt-4o-mini"
            key = os.environ.get("OPENAI_API_KEY", "")
            raw = call_openai_compat(prompt, base, model, key)
        else:
            return 0

        result = scrub_all(extract_json_object(raw))
    except Exception as exc:
        if isinstance(exc, subprocess.CalledProcessError):
            exc = f"{exc.cmd[0]} exited with status {exc.returncode}"
        print(f"ERROR: the --llm step failed: {exc}\n"
              f"Try again, or run ./wrap.sh --preview --out-dir \"{out_dir}\" to see the version without LLM copy.", file=sys.stderr)
        return 1

    if isinstance(result.get("archetype"), str) and result["archetype"].strip():
        data["archetype"] = result["archetype"].strip()
    if isinstance(result.get("tagline"), str) and result["tagline"].strip():
        data["tagline"] = result["tagline"].strip()
    chapters = complete_items(result.get("arc_chapters"), ("period", "title", "desc"))
    if len(chapters) >= 3:
        data["arc_chapters"] = chapters[:5]
        data["arc_title"] = "How it escalated"
    queries = complete_items(result.get("wild_and_funny_queries"), ("category", "tag", "quote", "sub"))
    if queries:
        data["wild_and_funny_queries"] = queries[:6]
    if isinstance(result.get("monthly_milestones"), dict):
        ms = result["monthly_milestones"]
        for row in data["monthly"]:
            if row["month"] in ms and isinstance(ms[row["month"]], str):
                row["milestone"] = ms[row["month"]].strip()[:22]

    data_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"Updated {data_path} with archetype: {data['archetype']!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
