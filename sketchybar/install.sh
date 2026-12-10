#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="$HOME/.config/sketchybar"

mkdir -p "$HOME/.config"

if [ -L "$TARGET" ]; then
  CURRENT="$(readlink "$TARGET")"
  if [ "$CURRENT" = "$SCRIPT_DIR" ]; then
    echo "Already linked: $TARGET -> $SCRIPT_DIR"
  else
    ln -sfn "$SCRIPT_DIR" "$TARGET"
    echo "Updated symlink: $TARGET -> $SCRIPT_DIR"
  fi
elif [ -e "$TARGET" ]; then
  BACKUP="${TARGET}.backup.$(date +%Y%m%d%H%M%S)"
  mv "$TARGET" "$BACKUP"
  ln -s "$SCRIPT_DIR" "$TARGET"
  echo "Backed up existing config to $BACKUP"
  echo "Linked: $TARGET -> $SCRIPT_DIR"
else
  ln -s "$SCRIPT_DIR" "$TARGET"
  echo "Linked: $TARGET -> $SCRIPT_DIR"
fi

if command -v sketchybar >/dev/null 2>&1 && pgrep -x sketchybar >/dev/null 2>&1; then
  sketchybar --reload
  echo "SketchyBar reloaded."
else
  echo "SketchyBar is not running. Install and start it with:"
  echo "  brew install FelixKratz/formulae/sketchybar"
  echo "  brew services start sketchybar"
fi
