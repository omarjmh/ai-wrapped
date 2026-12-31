#!/usr/bin/env python3
"""
ai-wrapped summarizer — turns scrubbed local digests into your archetype, 5-chapter arc,
monthly milestones, and 6 wild/funny public-safe queries in output/data.json.

Supports (auto-detected or explicitly chosen via --llm):
  - claude  (existing local Claude Code CLI: `claude -p`)
  - codex   (existing local Codex CLI: `codex exec`)
  - openai  (any OpenAI-compatible endpoint: Ollama, vLLM, DeepSeek, LM Studio, or OpenAI API)
  - none    (keep stats-only defaults without calling any model)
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
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("Model output did not contain a JSON object")
    return json.loads(raw[start : end + 1])


def call_claude(prompt: str, model: str | None) -> str:
    cmd = ["claude", "-p", prompt, "--output-format", "text"]
    if model:
        cmd.extend(["--model", model])
    return subprocess.check_output(cmd, text=True, stdin=subprocess.DEVNULL, timeout=180)


def call_codex(prompt: str, model: str | None) -> str:
    cmd = ["codex", "exec", prompt]
    if model:
        cmd.extend(["-m", model])
    return subprocess.check_output(cmd, text=True, stdin=subprocess.DEVNULL, timeout=180)


def call_openai_compat(prompt: str, base_url: str, model: str, api_key: str) -> str:
    url = base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.4,
        "max_tokens": 2500,
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=180) as r:
        resp = json.loads(r.read().decode())
    return resp["choices"][0]["message"].get("content") or ""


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


def main() -> int:
    ap = argparse.ArgumentParser(description="Synthesize archetype, arc, and wild/funny queries into data.json.")
    ap.add_argument("--out-dir", default="output")
    ap.add_argument("--llm", choices=["auto", "claude", "codex", "openai", "none"], default="auto")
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
        print("LLM step skipped (--llm none or no CLI/API detected). Using stats-only defaults in output/data.json.")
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

    print(f"Synthesizing narrative with backend: {backend}...")
    try:
        if backend == "claude":
            raw = call_claude(prompt, args.model)
        elif backend == "codex":
            raw = call_codex(prompt, args.model)
        elif backend == "openai":
            base = args.base_url or "https://api.openai.com/v1"
            model = args.model or os.environ.get("OPENAI_MODEL") or "gpt-4o-mini"
            key = os.environ.get("OPENAI_API_KEY", "")
            raw = call_openai_compat(prompt, base, model, key)
        else:
            return 0

        result = extract_json_object(raw)
    except Exception as exc:
        print(f"Warning: LLM synthesis failed ({exc}); keeping stats-only defaults in {data_path}.", file=sys.stderr)
        return 0

    if isinstance(result.get("archetype"), str) and result["archetype"].strip():
        data["archetype"] = result["archetype"].strip()
    if isinstance(result.get("tagline"), str) and result["tagline"].strip():
        data["tagline"] = result["tagline"].strip()
    if isinstance(result.get("arc_chapters"), list) and len(result["arc_chapters"]) >= 3:
        data["arc_chapters"] = result["arc_chapters"][:5]
    if isinstance(result.get("wild_and_funny_queries"), list) and result["wild_and_funny_queries"]:
        data["wild_and_funny_queries"] = result["wild_and_funny_queries"][:6]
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
