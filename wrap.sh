#!/usr/bin/env bash
set -euo pipefail

# ai-wrapped — generate a high-contrast 1080p Year in Review video from your local AI coding history.
# 100% local. Never uploads raw transcripts.

ROOT="$(cd "$(dirname "$0")" && pwd)"
YEAR="$(date +%Y)"
THEME="editorial"
LLM="auto"
MODEL=""
BASE_URL=""
HANDLE="${USER:-Builder}"
OUT_DIR="$ROOT/output"
DEMO=0
REVIEW_ONLY=0
RENDER_ONLY=0
NO_GIT=0
QA_ONLY=0

usage() {
  cat <<'EOF'
Usage: ./wrap.sh [options]

Options:
  --year YYYY          Calendar year to analyze (default: current year)
  --theme NAME         Color theme: editorial (default), acid, solar, synth
  --llm BACKEND        Narrative backend: auto (default), claude, codex, openai, none
  --model NAME         Optional model override for the LLM step
  --base-url URL       OpenAI-compatible API base URL (Ollama, vLLM, DeepSeek, etc.)
  --handle NAME        Display name on quote cards (default: $USER)
  --out-dir DIR        Output directory (default: ./output)
  --no-git             Skip counting local git commits
  --demo               Render immediately from example-data.json (touches none of your files)
  --review             Stop after writing output/data.json so you can inspect/edit before rendering
  --render-only        Skip scan/LLM and render video from existing output/data.json
  --qa-only            Render 8 keyframe PNGs into output/qa-frames/ without encoding the full MP4
  -h, --help           Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --year) YEAR="$2"; shift 2 ;;
    --theme) THEME="$2"; shift 2 ;;
    --llm) LLM="$2"; shift 2 ;;
    --model) MODEL="$2"; shift 2 ;;
    --base-url) BASE_URL="$2"; shift 2 ;;
    --handle) HANDLE="$2"; shift 2 ;;
    --out-dir) OUT_DIR="$2"; shift 2 ;;
    --no-git) NO_GIT=1; shift ;;
    --demo) DEMO=1; shift ;;
    --review) REVIEW_ONLY=1; shift ;;
    --render-only) RENDER_ONLY=1; shift ;;
    --qa-only) QA_ONLY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

mkdir -p "$OUT_DIR"

if [[ "$DEMO" -eq 1 ]]; then
  echo "==> Demo mode: copying example-data.json to $OUT_DIR/data.json"
  cp "$ROOT/example-data.json" "$OUT_DIR/data.json"
elif [[ "$RENDER_ONLY" -eq 0 ]]; then
  echo "==> Step 1/3: Scanning local AI sessions for $YEAR (100% local)..."
  SCAN_ARGS=(--year "$YEAR" --out-dir "$OUT_DIR" --handle "$HANDLE")
  [[ "$NO_GIT" -eq 1 ]] && SCAN_ARGS+=(--no-git)
  python3 "$ROOT/scan.py" "${SCAN_ARGS[@]}"

  echo "==> Step 2/3: Synthesizing archetype, arc & highlights (backend=$LLM)..."
  SUM_ARGS=(--out-dir "$OUT_DIR" --llm "$LLM")
  [[ -n "$MODEL" ]] && SUM_ARGS+=(--model "$MODEL")
  [[ -n "$BASE_URL" ]] && SUM_ARGS+=(--base-url "$BASE_URL")
  python3 "$ROOT/summarize.py" "${SUM_ARGS[@]}"

  if [[ "$REVIEW_ONLY" -eq 1 ]]; then
    echo ""
    echo "Review & edit $OUT_DIR/data.json before rendering to verify nothing private is included."
    echo "When ready, run: ./wrap.sh --render-only --theme $THEME"
    exit 0
  fi
fi

if [[ ! -f "$OUT_DIR/data.json" ]]; then
  echo "ERROR: $OUT_DIR/data.json not found. Run ./wrap.sh without --render-only first." >&2
  exit 1
fi

echo "==> Step 3/3: Rendering $THEME theme video..."
command -v node >/dev/null || { echo "ERROR: Node.js 18+ is required to render the video." >&2; exit 1; }
command -v ffmpeg >/dev/null || { echo "ERROR: ffmpeg is required (e.g. brew install ffmpeg)." >&2; exit 1; }

if [[ ! -d "$ROOT/render/node_modules/playwright-core" ]]; then
  echo "    Installing playwright-core in render/ (uses your existing Chrome, no browser download)..."
  (cd "$ROOT/render" && npm install --no-audit --no-fund)
fi

if [[ "$QA_ONLY" -eq 1 ]]; then
  node "$ROOT/render/render.mjs" qa --data "$OUT_DIR/data.json" --out-dir "$OUT_DIR" --theme "$THEME"
  echo "Done! Inspect keyframe PNGs in $OUT_DIR/qa-frames/"
  exit 0
fi

node "$ROOT/render/render.mjs" full --data "$OUT_DIR/data.json" --out-dir "$OUT_DIR" --theme "$THEME" --out "$OUT_DIR/ai-wrapped-$YEAR.mp4"

echo ""
echo "Done! Your video is ready at: $OUT_DIR/ai-wrapped-$YEAR.mp4"
echo "Before posting publicly, review $OUT_DIR/data.json and watch the video once to verify no private details appear."
