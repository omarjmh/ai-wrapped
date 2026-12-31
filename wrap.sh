#!/usr/bin/env bash
set -euo pipefail

# ai-wrapped — your Year in Review from your local AI coding history: in the browser first, as a video if you want one.
# Everything stays on this machine unless you turn on the optional --llm step.

ROOT="$(cd "$(dirname "$0")" && pwd)"
YEAR=""   # empty: scan.py picks this year, or last year during January
THEME="editorial"
LLM=""
MODEL=""
BASE_URL=""
OUT_DIR="$ROOT/output"
MODE="preview"   # preview, video or qa
DEMO=0
OPEN=1
REUSE=0          # 1: use the existing data.json, never scan
NEW_DATA=0       # 1: an option asks for different data, so scan again
NO_GIT=0
INCLUDE_PROMPTS=0
GIT_ARGS=()

usage() {
  cat <<'EOF'
Usage: ./wrap.sh [options]

With no options: scan your local AI history, print the numbers and play your Wrapped in the browser.
That needs only Python. Nothing is uploaded.

What to make:
  --video              Make the 1080p MP4. Reuses your last results; needs Node.js, FFmpeg and Chrome
  --preview            Show your last results again without scanning (after editing output/data.json)
  --demo               Use sample data instead of your files (add --video for the sample video)
  --no-open            Write the preview without opening the browser (also: --review)
  --theme NAME         Color theme: editorial (default), acid, solar, synth
  --out-dir DIR        Output directory (default: ./output)

What to count (each of these starts a new scan):
  --year YYYY          Calendar year (default: this year; last year during January)
  --no-git             Skip counting local git commits
  --author PATTERN     Count commits by this git author (default: your global git name and email)
  --code-dir DIR       Folder that contains your repos; repeatable (default: ~/coding, ~/code, ~/projects...)
  --include-prompts    Show your own prompts and project names

Written copy and quotes from a model (also a new scan):
  --llm BACKEND        claude, codex, openai or auto (default: none).
                       SENDS scrubbed prompt excerpts and project names to it
  --model NAME         Optional model override
  --base-url URL       OpenAI-compatible API base URL (Ollama, vLLM, etc.); implies --llm openai

  --render-only        Like --video, but never scans
  --qa-only            Render 8 keyframe PNGs from your last results into output/qa-frames/
  -h, --help           Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --year|--theme|--llm|--model|--base-url|--out-dir|--author|--code-dir)
      [[ $# -ge 2 && -n "$2" ]] || { echo "ERROR: $1 needs a value." >&2; exit 1; } ;;
  esac
  case "$1" in
    --year) YEAR="$2"; NEW_DATA=1; shift 2 ;;
    --theme) THEME="$2"; shift 2 ;;
    --llm) LLM="$2"; NEW_DATA=1; shift 2 ;;
    --model) MODEL="$2"; NEW_DATA=1; shift 2 ;;
    --base-url) BASE_URL="$2"; NEW_DATA=1; shift 2 ;;
    --out-dir) OUT_DIR="$2"; shift 2 ;;
    --no-git) NO_GIT=1; NEW_DATA=1; shift ;;
    --author|--code-dir) GIT_ARGS+=("$1=$2"); NEW_DATA=1; shift 2 ;;
    --include-prompts) INCLUDE_PROMPTS=1; NEW_DATA=1; shift ;;
    --demo) DEMO=1; shift ;;
    --video) MODE="video"; shift ;;
    --preview) REUSE=1; shift ;;
    --no-open|--review) OPEN=0; shift ;;
    --render-only) MODE="video"; REUSE=1; shift ;;
    --qa-only) MODE="qa"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

if [[ -z "$LLM" ]]; then
  if [[ -n "$BASE_URL" ]]; then LLM="openai"; else LLM="none"; fi
fi
case "$THEME" in editorial|acid|solar|synth) ;; *) echo "Unknown theme: $THEME (use editorial, acid, solar or synth)" >&2; exit 1 ;; esac
if [[ "$NEW_DATA" -eq 1 && ( "$REUSE" -eq 1 || "$DEMO" -eq 1 ) ]]; then
  echo "ERROR: --preview, --render-only and --demo do not scan, so they cannot be combined with options that change what is counted." >&2; exit 1
fi

# Check the tools first, so a long scan never ends in a missing dependency
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null || { echo "ERROR: Python 3.9+ is required." >&2; exit 1; }
if [[ "$MODE" != "preview" ]]; then
  MISSING=()
  node -e 'const [a,b]=process.versions.node.split(".").map(Number);process.exit(a>20||(a===20&&b>=11)?0:1)' 2>/dev/null \
    || MISSING+=("Node.js 20.11+ (Mac: brew install node)")
  [[ "$MODE" == "qa" ]] || command -v ffmpeg >/dev/null || MISSING+=("FFmpeg (Mac: brew install ffmpeg, Debian/Ubuntu: sudo apt install ffmpeg)")
  if [[ ${#MISSING[@]} -gt 0 ]]; then
    echo "ERROR: making the video needs:" >&2
    printf '  - %s\n' "${MISSING[@]}" >&2
    echo "Without them, ./wrap.sh still shows your Wrapped in the browser." >&2
    exit 1
  fi
  [[ "$MODE" == "qa" ]] || python3 -c 'import numpy' 2>/dev/null || echo "Note: numpy is not installed, so the video will be silent. For sound: python3 -m pip install numpy"
fi

# The command that makes a video of exactly these results, shown in the terminal and in the preview
mkdir -p "$OUT_DIR"
OUT_DIR="$(CDPATH= cd -- "$OUT_DIR" >/dev/null && pwd)"
WHERE=""
[[ "$OUT_DIR" != "$ROOT/output" ]] && WHERE=" --out-dir $(printf '%q' "$OUT_DIR")"
VIDEO_CMD="./wrap.sh --video$WHERE"
[[ "$DEMO" -eq 1 ]] && VIDEO_CMD="$VIDEO_CMD --demo"
THEME_ARG=""   # kept apart: the preview page adds the theme picked there
[[ "$THEME" != "editorial" ]] && THEME_ARG=" --theme $THEME"

# The demo gets its own folder so it never overwrites your data.json
[[ "$DEMO" -eq 1 ]] && OUT_DIR="$OUT_DIR/demo"
mkdir -p "$OUT_DIR"
DATA="$OUT_DIR/data.json"
if [[ -e "$DATA" ]] && ! grep -q '"headline_stats"' "$DATA"; then
  echo "ERROR: $DATA was not made by ai-wrapped, so it was left alone. Choose another --out-dir." >&2; exit 1
fi

if [[ "$MODE" == "preview" && -e "$OUT_DIR/preview.html" ]] && ! grep -q '<!-- made by ai-wrapped -->' "$OUT_DIR/preview.html" 2>/dev/null; then
  echo "ERROR: $OUT_DIR/preview.html was not made by ai-wrapped, so it was left alone. Choose another --out-dir." >&2; exit 1
fi

if [[ "$DEMO" -eq 1 ]]; then
  cp "$ROOT/example-data.json" "$DATA"
elif [[ "$REUSE" -eq 1 || ( "$MODE" != "preview" && "$NEW_DATA" -eq 0 && -f "$DATA" ) ]]; then
  [[ -f "$DATA" ]] || { echo "ERROR: $DATA not found. Run ./wrap.sh first." >&2; exit 1; }
  echo "==> Using your last results from $DATA (run ./wrap.sh to scan again)"
else
  echo "==> Scanning local AI sessions (can take a minute or two)..."
  SCAN_ARGS=(--out-dir "$OUT_DIR")
  [[ -n "$YEAR" ]] && SCAN_ARGS+=(--year "$YEAR")
  [[ "$INCLUDE_PROMPTS" -eq 1 ]] && SCAN_ARGS+=(--include-prompts)
  [[ "$NO_GIT" -eq 1 ]] && SCAN_ARGS+=(--no-git)
  # The + form keeps an empty array safe on macOS bash 3.2
  python3 "$ROOT/scan.py" "${SCAN_ARGS[@]}" ${GIT_ARGS[@]+"${GIT_ARGS[@]}"}

  if [[ "$LLM" != "none" ]]; then
    echo "==> Writing copy and picking quotes (llm=$LLM)..."
    SUM_ARGS=(--out-dir "$OUT_DIR" --llm "$LLM")
    [[ -n "$MODEL" ]] && SUM_ARGS+=(--model "$MODEL")
    [[ -n "$BASE_URL" ]] && SUM_ARGS+=(--base-url "$BASE_URL")
    python3 "$ROOT/summarize.py" "${SUM_ARGS[@]}"
  fi
fi

if [[ "$MODE" == "preview" ]]; then
  python3 "$ROOT/preview.py" --out-dir "$OUT_DIR" --theme "$THEME" --command "$VIDEO_CMD"
  PAGE="$OUT_DIR/preview.html"
  OPENER=""
  if [[ "$OPEN" -eq 1 && -z "${SSH_CONNECTION:-}" ]]; then
    if [[ "$(uname)" == "Darwin" ]]; then OPENER="open"
    elif command -v wslview >/dev/null; then OPENER="wslview"
    elif [[ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]] && command -v xdg-open >/dev/null; then OPENER="xdg-open"
    fi
  fi
  if [[ -n "$OPENER" ]]; then
    "$OPENER" "$PAGE" >/dev/null 2>&1 &   # some Linux openers wait until the browser closes
    echo "Opening in your browser. If nothing appears, open this file: $PAGE"
  else
    echo "Open this file in your browser to play it: $PAGE"
  fi
  [[ "$DEMO" -eq 1 ]] || echo "To change anything, edit $DATA and run ./wrap.sh --preview$WHERE$THEME_ARG"
  echo "Want the video? $VIDEO_CMD$THEME_ARG"
  exit 0
fi

if [[ ! -d "$ROOT/render/node_modules/playwright-core" ]]; then
  echo "==> Installing playwright-core in render/ (uses your existing Chrome, no browser download)..."
  (cd "$ROOT/render" && npm ci --no-audit --no-fund)
fi

if [[ "$MODE" == "qa" ]]; then
  node "$ROOT/render/render.mjs" qa --data "$DATA" --out-dir "$OUT_DIR" --theme "$THEME"
  echo "Done! Inspect keyframe PNGs in $OUT_DIR/qa-frames/"
  exit 0
fi

echo "==> Rendering the $THEME video (a minute or two)..."
node "$ROOT/render/render.mjs" full --data "$DATA" --out-dir "$OUT_DIR" --theme "$THEME"
echo ""
echo "Done! Your video is in $OUT_DIR (exact path above)."
echo "Watch it once before posting, to check that nothing private appears."
