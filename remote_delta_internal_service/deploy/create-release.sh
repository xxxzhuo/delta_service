#!/usr/bin/env bash
set -euo pipefail

SOURCE_ROOT="${SOURCE_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
DEPLOY_ROOT="${DEPLOY_ROOT:-$SOURCE_ROOT/deploy}"
VERSION="${1:-$(TZ=Asia/Shanghai date +%Y%m%d-%H%M%S)}"
RELEASES_DIR="$DEPLOY_ROOT/releases"
RELEASE_DIR="$RELEASES_DIR/$VERSION"
CURRENT_LINK="$DEPLOY_ROOT/current"

if [[ -e "$RELEASE_DIR" ]]; then
  echo "release already exists: $RELEASE_DIR" >&2
  exit 1
fi

mkdir -p "$RELEASE_DIR"

rsync -a --delete \
  --exclude '.git/' \
  --exclude '.local/' \
  --exclude '.pytest_cache/' \
  --exclude '__pycache__/' \
  --exclude '*.pyc' \
  --exclude '*.bak' \
  --exclude '*.bak-*' \
  --exclude '*~' \
  --exclude '*.tmp' \
  --exclude '*.orig' \
  --exclude 'deploy/releases/' \
  --exclude 'deploy/current' \
  "$SOURCE_ROOT/" "$RELEASE_DIR/"

{
  echo "version=$VERSION"
  echo "created_at=$(TZ=Asia/Shanghai date --iso-8601=seconds)"
  echo "source_root=$SOURCE_ROOT"
  if command -v git >/dev/null 2>&1 && git -C "$SOURCE_ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    echo "git_head=$(git -C "$SOURCE_ROOT" rev-parse HEAD 2>/dev/null || true)"
    echo "git_status_start"
    git -C "$SOURCE_ROOT" status --short 2>/dev/null || true
    echo "git_status_end"
  fi
} > "$RELEASE_DIR/VERSION"

ln -sfn "$RELEASE_DIR" "$CURRENT_LINK"

echo "release_dir=$RELEASE_DIR"
echo "current_link=$CURRENT_LINK -> $(readlink "$CURRENT_LINK")"
