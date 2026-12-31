# ai-wrapped

Turn your local AI coding history into a **high-contrast 1080p Year in Review video** built to pop off X's dark-mode timeline — **100% local, zero cloud uploads, zero Memex or ChatGPT zip exports required.**

Built for developers running **Claude Code**, **Codex**, **Pi**, **Cursor**, **Antigravity**, or **OpenCode**.

---

## Quickstart

```bash
git clone https://github.com/omarjmh/ai-wrapped
cd ai-wrapped
chmod +x wrap.sh
./wrap.sh
```

Want to preview the video pipeline in 30 seconds without touching your own history?

```bash
./wrap.sh --demo
```

Want to inspect and edit your numbers/quotes before rendering the video (recommended before posting publicly)?

```bash
./wrap.sh --review
# edit output/data.json
./wrap.sh --render-only
```

---

## How It Works (3 Transparent Stages)

```text
Local AI logs (~/.claude, ~/.codex, ~/.pi, ~/.cursor, ~/.gemini)
        │
        ▼  1. scan.py (pure Python stdlib — zero network calls)
output/data.json  +  output/digests.json (secrets, keys, emails & IPs scrubbed)
        │
        ▼  2. summarize.py (auto-detects your existing claude / codex / local LLM, or --llm none)
output/data.json (enriched with archetype, 5-stage arc & 6 wild/funny queries)
        │
        ▼  3. render/ (deterministic HTML5 Canvas + your existing Chrome + FFmpeg)
output/ai-wrapped-2026.mp4 (1920×1080, 30 fps, H.264 yuv420p, AAC audio, +faststart)
```

### 1. Local Scanner (`scan.py`)
Pure Python 3 standard library — reads **only** local session folders that already exist on your machine:

| Tool | Local path scanned |
|---|---|
| **Claude Code** | `~/.claude/projects/**/*.jsonl` + `~/.claude/history.jsonl` |
| **Codex** | `~/.codex/sessions/**/*.{jsonl,jsonl.zst}` + `~/.codex/archived_sessions/` + `~/.codex/history.jsonl` |
| **Pi** | `~/.pi/agent/sessions/**/*.jsonl` |
| **Antigravity CLI** | `~/.gemini/antigravity-cli/brain/**/transcript.jsonl` + `history.jsonl` |
| **Cursor** | `~/.cursor/projects/**/agent-transcripts/*` |
| **Memex web sync *(optional)*** | `~/.memex/browser-history/{chatgpt,claude-ai}/*.json` — only if you already use [`memex`](https://github.com/nicosuave/memex) |
| **Git commits *(optional)*** | Unique commit SHAs authored by your global `git config user.name/email` in `~/coding`, `~/code`, `~/projects`, `~/Developer`, `~/src`, or `~/repos` (disable with `--no-git`) |

Computes exact counts (never estimated): total sessions (main vs. subagent), total messages, monthly breakdown, active days, longest consecutive streak, peak hour & late-night percentage, and top projects.

### 2. Narrative & Quote Synthesis (`summarize.py`)
Feeds **only** the compact, secret-scrubbed digest into whatever model you already use:
- **`claude`** — uses your local `claude -p` CLI if installed
- **`codex`** — uses your local `codex exec` CLI if installed
- **`openai`** — works with any OpenAI-compatible endpoint (Ollama, vLLM, LM Studio, local DeepSeek via `--base-url http://localhost:11434/v1 --model ...`, or `OPENAI_API_KEY`)
- **`none`** — skips the LLM completely and renders straight from your verified stats

### 3. Video Renderer (`render/`)
- **No giant browser downloads:** `playwright-core` drives the Google Chrome / Chromium already installed on your machine.
- **Deterministic frame stepping:** `scene.html` exposes `window.renderAt(timeSec)` so every frame is razor-sharp with zero animation drift.
- **Synthesized soundtrack:** `audio.py` generates a clean ambient/percussive track synced to scene transitions (`cues.json`), loudness-normalized via FFmpeg.
- **X-ready encoding:** `1920×1080`, 30 fps, H.264 High (`yuv420p`, `-crf 18`, `-movflags +faststart`), 48 kHz stereo AAC.

---

## Themes (Built to Pop on X Dark Mode)

Pick a palette with `--theme`:

| Theme | Vibe |
|---|---|
| `editorial` *(default)* | **Hyper Editorial** — warm ivory paper canvas, jet black display type, Electric Klein Blue, Vermilion Red & inverted obsidian contrast snaps |
| `acid` | **Acid Print** — obsidian + electric acid lime, hot coral & cobalt |
| `solar` | **Solar Terminal** — warm charcoal + safety orange, cream & signal yellow |
| `synth` | **Chromatic Synth** — midnight indigo + electric cyan, laser pink & solar gold |

Example:
```bash
./wrap.sh --theme acid
./wrap.sh --llm openai --base-url http://127.0.0.1:11434/v1 --model qwen2.5:32b
./wrap.sh --llm none --no-git
```

---

## Privacy & Safety

- **100% local by default.** Nothing is uploaded to any third-party server by `scan.py` or `render/`.
- **Built-in redaction:** `scan.py` strips common API keys (`sk-`, `ghp_`, `AKIA`, `xoxb-`, `Bearer`), private keys, email addresses, and IPv4 addresses before writing `output/digests.json`.
- **Review before posting:** Run `./wrap.sh --review` and inspect `output/data.json` before rendering — old agent logs can mention private repos or personal context, and you have full editorial control over every line that appears in the video.
- **Git-safe:** `output/`, `data.json`, `digests.json`, and `*.mp4` are all in `.gitignore`.

---

## Requirements

- **macOS or Linux**
- **Python 3.10+** (standard library only for scanning/summarizing; `zstd` optional if you have older compressed Codex `.jsonl.zst` files)
- **Node.js 18+** + **Google Chrome / Chromium**
- **FFmpeg** (`brew install ffmpeg` on macOS, `sudo apt install ffmpeg` on Debian/Ubuntu)

---

## Tests

```bash
python3 -m unittest discover -s tests
```

## License

MIT — see [LICENSE](LICENSE).
