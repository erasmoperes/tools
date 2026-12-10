#!/usr/bin/env bash
set -euo pipefail

PLUGIN_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd -- "$PLUGIN_DIR/.." && pwd)"
SRC="$PLUGIN_DIR/corner_hover.swift"
BIN="$ROOT_DIR/build/corner_hover"

if [ ! -x "$BIN" ] || [ "$SRC" -nt "$BIN" ]; then
  mkdir -p "$ROOT_DIR/build"
  TMP_BIN="$BIN.$$.tmp"
  trap 'rm -f "$TMP_BIN"' EXIT
  swiftc -O "$SRC" -o "$TMP_BIN"
  mv -f "$TMP_BIN" "$BIN"
fi

nohup "$BIN" </dev/null >/dev/null 2>&1 &
