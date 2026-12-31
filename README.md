# ai-wrapped

Turn your local AI coding history into a **high-contrast 1080p Year in Review video** built to pop off X's dark-mode timeline. **By default everything runs on your machine and nothing is uploaded.**

![The demo video: session count, tools, monthly chart and archetype](docs/demo.gif)

Built for developers running **Claude Code**, **Codex**, **Pi**, **Cursor**, or **Antigravity**.

---

## Quickstart

```bash
git clone https://github.com/omarjmh/ai-wrapped
cd ai-wrapped
./wrap.sh
```

You need Python 3.10+, Node.js 20.11+, Chrome and FFmpeg ([details](#requirements)). Scanning and rendering take a few minutes. During January it wraps last year; use `--year` to pick another.

Want to preview the video in a minute or two without touching your own history?

```bash
./wrap.sh --demo
```

Want a model to write the copy and pick your funniest prompts? This one **sends scrubbed prompt excerpts and project names** to the model you choose:

```bash
./wrap.sh --llm claude    # or codex, or openai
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
output/data.json  +  output/digests.json (common secret formats, emails & IPs scrubbed)
        │
        ▼  2. summarize.py (optional: only with --llm, otherwise nothing is sent)
output/data.json (adds archetype, 5-stage arc & 6 wild/funny queries)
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
| **Cursor** | `~/.cursor/projects/*/agent-transcripts/**` |
| **Memex web sync *(optional)*** | `~/.memex/browser-history/{chatgpt,claude-ai}/*.json` — only if you already use [`memex`](https://github.com/nicosuave/memex) |
| **Git commits *(optional)*** | Unique commit SHAs authored by your global `git config user.name/email` in `~/coding`, `~/code`, `~/projects`, `~/Developer`, `~/src`, or `~/repos` (point it elsewhere with `--code-dir DIR`, or disable with `--no-git`) |

Counts what is in those files: total sessions (main vs. subagent), messages (text you or the model wrote, not tool calls, tool output or reasoning), monthly breakdown, active days, longest consecutive streak, peak hour & late-night percentage, and top projects.

**Your logs may not go back all year.** Claude Code deletes session logs after 30 days by default, so its numbers may cover only the last month. To keep more from now on, raise `cleanupPeriodDays` in `~/.claude/settings.json`. Cursor sessions are dated by when the file last changed, because its transcripts have no timestamps.

### 2. Narrative & Quote Synthesis (`summarize.py`)
Off by default: the video then shows numbers only, with no prompts or project names. Add `--include-prompts` to show your own prompts without a model, or pick a model with `--llm`. It receives the scrubbed digest (up to 160 characters of each session's first prompt, a sample of up to 160 other prompts, and project names) plus your stats:
- **`claude`** — your `claude -p` CLI; the digest goes to Anthropic
- **`codex`** — your `codex exec` CLI; the digest goes to its model provider, normally OpenAI
- **`openai`** — any OpenAI-compatible endpoint: OpenAI itself with `OPENAI_API_KEY`, or Ollama, vLLM or LM Studio with `--base-url http://localhost:11434/v1 --model ...`, which stays on your machine as long as the model itself runs there (some Ollama models are cloud-hosted)
- **`auto`** — the first available of `openai` (if `OPENAI_API_KEY` is set), `claude`, `codex`
- **`none`** *(default)* — no model

The "100% LOCAL" badge in the video disappears when a hosted model was used.

### 3. Video Renderer (`render/`)
- **No giant browser downloads:** `playwright-core` drives the Google Chrome / Chromium already installed on your machine.
- **Deterministic frame stepping:** `scene.html` exposes `window.renderAt(timeSec)` so every frame is razor-sharp with zero animation drift.
- **Synthesized soundtrack:** `audio.py` generates a clean ambient/percussive track synced to scene transitions, loudness-normalized via FFmpeg. Needs `numpy`; without it the video is silent.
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
./wrap.sh --include-prompts --no-git
```

---

## Privacy & Safety

- **Local by default.** `scan.py` and `render/` make no uploads. The first render downloads `playwright-core` from npm. Prompt excerpts leave your machine only if you use `--llm` with a hosted model.
- **Numbers only by default.** Prompts and project names appear in the video only with `--include-prompts` or `--llm`.
- **Best-effort redaction:** `scan.py` strips common API key and token formats, private keys, passwords in URLs, emails and IP addresses before writing `output/`. It cannot recognize names, clients or other private context, and it can miss unusual secrets.
- **Review before posting:** Run `./wrap.sh --review` and inspect `output/data.json` before rendering — old agent logs can mention private repos or personal context, and you have full editorial control over every line that appears in the video.
- **Git-safe:** `output/`, `data.json`, `digests.json`, and `*.mp4` are all in `.gitignore`.

---

## Requirements

- **macOS or Linux**
- **Python 3.10+** (standard library only for scanning/summarizing; `zstd` optional if you have older compressed Codex `.jsonl.zst` files)
- **Node.js 20.11+** + **Google Chrome / Chromium** (set `CHROME_PATH` if yours is somewhere unusual)
- **FFmpeg** (`brew install ffmpeg` on macOS, `sudo apt install ffmpeg` on Debian/Ubuntu)
- **numpy** *(optional, for the soundtrack)*: `python3 -m pip install numpy`, or `sudo apt install python3-numpy`

---

## Tests

```bash
python3 -m unittest discover -s tests
```

## License

MIT — see [LICENSE](LICENSE).
