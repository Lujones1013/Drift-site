#!/usr/bin/env bash
# Installs the reel-making tools into reels/tools/ (gitignored). Safe to re-run.
# Needs: git, node 20+, ffmpeg 7+, uv. Default: the pinned versions below, which were tested.
# --latest: the newest version of everything.
set -euo pipefail
latest=""
case "${1:-}" in
  --latest) latest=1 ;;
  "") ;;
  *) echo "usage: setup.sh [--latest]" >&2; exit 2 ;;
esac
cd "$(dirname "$0")"
mkdir -p tools
cd tools

fetch() { # name, owner/repo, commit
  local ref=$3
  [ -z "$latest" ] || ref=HEAD
  [ -d "$1/.git" ] || git init -q "$1"
  git -C "$1" fetch -q --depth 1 "https://github.com/$2.git" "$ref"
  git -C "$1" checkout -q FETCH_HEAD
  echo "ok  $1 $(git -C "$1" rev-parse --short HEAD)"
}

pids=()
fetch lemo-opuscar    lemomo-ai/lemo-opuscar         439b98af08b04400f8fd8a8dd19cd773c0c96532 & pids+=($!)
fetch video-shotcraft Vincentwei1021/video-shotcraft ab34074c46f78e9bce3ea8455203d5c684f136eb & pids+=($!)
fetch pixelfx         patch-gg/pixelfx               5294518ce7c72e48b6100a744596e0acf57f2826 & pids+=($!)
for p in "${pids[@]}"; do wait "$p"; done

# Manim builds against Pango and Cairo on Linux.
if [ "$(uname)" = Linux ] && ! pkg-config --exists pangocairo cairo 2>/dev/null; then
  if command -v apt-get >/dev/null && [ "$(id -u)" = 0 ]; then
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq libpango1.0-dev libcairo2-dev pkg-config >/dev/null
  else
    echo "Install Pango and Cairo dev packages first (e.g. libpango1.0-dev libcairo2-dev pkg-config)." >&2
    exit 1
  fi
fi
[ -d venv ] || uv venv -q --python 3.13 venv
if [ -n "$latest" ]; then
  uv pip install -q --upgrade --python venv/bin/python manim librosa
else
  uv pip install -q --python venv/bin/python manim==0.22.1 librosa==1.1.0
fi
echo "ok  manim, librosa"

mkdir -p node
[ -f node/package.json ] || echo '{"private":true}' > node/package.json
rapier=2.2.0
[ -z "$latest" ] || rapier=latest
npm install --prefix node --silent --no-audit --no-fund \
  "@react-three/rapier@$rapier" @react-three/fiber@9 three react@19 react-dom@19
echo "ok  react-three-rapier"
