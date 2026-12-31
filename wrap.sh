#!/usr/bin/env bash
set -euo pipefail

# ai-wrapped — generate a high-contrast 1080p Year in Review video from your local AI coding history.
# Everything stays on this machine unless you turn on the optional --llm step.

ROOT="$(cd "$(dirname "$0")" && pwd)"
YEAR=""   # empty: scan.py picks this year, or last year during January
THEME="editorial"
LLM=""
MODEL=""
BASE_URL=""
OUT_DIR="$ROOT/output"
DEMO=0
REVIEW_ONLY=0
RENDER_ONLY=0
NO_GIT=0
INCLUDE_PROMPTS=0
GIT_ARGS=()
QA_ONLY=0

usage() {
  cat <<'EOF'
Usage: ./wrap.sh [options]

Options:
  --year YYYY          Calendar year to analyze (default: this year; last year during January)
  --theme NAME         Color theme: editorial (default), acid, solar, synth
  --llm BACKEND        Write copy and pick quotes with a model: claude, codex, openai, auto
                       (default: none). SENDS scrubbed prompt excerpts and project names to it
  --include-prompts    Without --llm: show your own prompts and project names in the video
  --model NAME         Optional model override for the LLM step
  --base-url URL       OpenAI-compatible API base URL (Ollama, vLLM, etc.); implies --llm openai
  --out-dir DIR        Output directory (default: ./output)
  --no-git             Skip counting local git commits
  --author PATTERN     Count commits by this git author (default: your global git name and email)
  --code-dir DIR       Folder that contains your repos; repeatable (default: ~/coding, ~/code, ~/projects...)
  --demo               Render immediately from example-data.json (touches none of your files)
  --review             Stop after writing output/data.json so you can inspect/edit before rendering
  --render-only        Skip scan/LLM and render video from existing output/data.json
  --qa-only            Render 8 keyframe PNGs into output/qa-frames/ without encoding the full MP4
  -h, --help           Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --year|--theme|--llm|--model|--base-url|--out-dir|--author|--code-dir)
      [[ $# -ge 2 && -n "$2" ]] || { echo "ERROR: $1 needs a value." >&2; exit 1; } ;;
  esac
  case "$1" in
    --year) YEAR="$2"; shift 2 ;;
    --theme) THEME="$2"; shift 2 ;;
    --llm) LLM="$2"; shift 2 ;;
    --model) MODEL="$2"; shift 2 ;;
    --base-url) BASE_URL="$2"; shift 2 ;;
    --out-dir) OUT_DIR="$2"; shift 2 ;;
    --no-git) NO_GIT=1; shift ;;
    --author|--code-dir) GIT_ARGS+=("$1=$2"); shift 2 ;;
    --include-prompts) INCLUDE_PROMPTS=1; shift ;;
    --demo) DEMO=1; shift ;;
    --review) REVIEW_ONLY=1; shift ;;
    --render-only) RENDER_ONLY=1; shift ;;
    --qa-only) QA_ONLY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

if [[ -z "$LLM" ]]; then
  if [[ -n "$BASE_URL" ]]; then LLM="openai"; else LLM="none"; fi
fi
case "$THEME" in editorial|acid|solar|synth) ;; *) echo "Unknown theme: $THEME (use editorial, acid, solar or synth)" >&2; exit 1 ;; esac

# Check the tools first, so a long scan never ends in a missing dependency
command -v python3 >/dev/null || { echo "ERROR: Python 3.10+ is required." >&2; exit 1; }
if [[ "$REVIEW_ONLY" -eq 0 ]]; then
  command -v node >/dev/null || { echo "ERROR: Node.js 20.11+ is required to render the video." >&2; exit 1; }
  node -e 'const [a,b]=process.versions.node.split(".").map(Number);process.exit(a>20||(a===20&&b>=11)?0:1)' \
    || { echo "ERROR: Node.js 20.11+ is required to render the video (found $(node -v))." >&2; exit 1; }
  if [[ "$QA_ONLY" -eq 0 ]]; then
    command -v ffmpeg >/dev/null || { echo "ERROR: ffmpeg is required (e.g. brew install ffmpeg)." >&2; exit 1; }
    python3 -c 'import numpy' 2>/dev/null || echo "Note: numpy is not installed, so the video will be silent. For sound: python3 -m pip install numpy"
  fi
fi

# The demo gets its own folder so it never overwrites your data.json
[[ "$DEMO" -eq 1 ]] && OUT_DIR="$OUT_DIR/demo"
mkdir -p "$OUT_DIR"

if [[ "$DEMO" -eq 1 ]]; then
  echo "==> Demo mode: copying example-data.json to $OUT_DIR/data.json"
  if [[ -e "$OUT_DIR/data.json" ]] && ! grep -q '"headline_stats"' "$OUT_DIR/data.json"; then
    echo "ERROR: $OUT_DIR/data.json was not made by ai-wrapped, so it was left alone. Choose another --out-dir." >&2; exit 1
  fi
  cp "$ROOT/example-data.json" "$OUT_DIR/data.json"
elif [[ "$RENDER_ONLY" -eq 0 ]]; then
  echo "==> Step 1/3: Scanning local AI sessions (can take a minute or two)..."
  SCAN_ARGS=(--out-dir "$OUT_DIR")
  [[ -n "$YEAR" ]] && SCAN_ARGS+=(--year "$YEAR")
  [[ "$INCLUDE_PROMPTS" -eq 1 ]] && SCAN_ARGS+=(--include-prompts)
  [[ "$NO_GIT" -eq 1 ]] && SCAN_ARGS+=(--no-git)
  # The + form keeps an empty array safe on macOS bash 3.2
  python3 "$ROOT/scan.py" "${SCAN_ARGS[@]}" ${GIT_ARGS[@]+"${GIT_ARGS[@]}"}

  echo "==> Step 2/3: Archetype, arc & highlights (llm=$LLM)..."
  SUM_ARGS=(--out-dir "$OUT_DIR" --llm "$LLM")
  [[ -n "$MODEL" ]] && SUM_ARGS+=(--model "$MODEL")
  [[ -n "$BASE_URL" ]] && SUM_ARGS+=(--base-url "$BASE_URL")
  python3 "$ROOT/summarize.py" "${SUM_ARGS[@]}"

  if [[ "$REVIEW_ONLY" -eq 1 ]]; then
    echo ""
    echo "Review & edit $OUT_DIR/data.json before rendering to verify nothing private is included."
    echo "When ready, run: ./wrap.sh --render-only --theme $THEME --out-dir \"$OUT_DIR\""
    exit 0
  fi
fi

if [[ ! -f "$OUT_DIR/data.json" ]]; then
  echo "ERROR: $OUT_DIR/data.json not found. Run ./wrap.sh without --render-only first." >&2
  exit 1
fi

echo "==> Step 3/3: Rendering $THEME theme video..."

if [[ ! -d "$ROOT/render/node_modules/playwright-core" ]]; then
  echo "    Installing playwright-core in render/ (uses your existing Chrome, no browser download)..."
  (cd "$ROOT/render" && npm ci --no-audit --no-fund)
fi

if [[ "$QA_ONLY" -eq 1 ]]; then
  node "$ROOT/render/render.mjs" qa --data "$OUT_DIR/data.json" --out-dir "$OUT_DIR" --theme "$THEME"
  echo "Done! Inspect keyframe PNGs in $OUT_DIR/qa-frames/"
  exit 0
fi

node "$ROOT/render/render.mjs" full --data "$OUT_DIR/data.json" --out-dir "$OUT_DIR" --theme "$THEME"

echo ""
echo "Done! Your video is in $OUT_DIR (exact path above)."
echo "Before posting publicly, review $OUT_DIR/data.json and watch the video once to verify no private details appear."
