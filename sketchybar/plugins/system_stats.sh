#!/usr/bin/env bash
set -u

SKETCHYBAR="/opt/homebrew/bin/sketchybar"

# CPU usage: take the 2nd sample of `top` so it's not a cumulative boot average
CPU_PCT=$(/usr/bin/top -l 2 -n 0 -s 1 2>/dev/null | /usr/bin/awk -F'[:, %]+' '
  /CPU usage:/ {
    for (i = 1; i <= NF; i++) {
      if ($i == "user") user = $(i-1)
      if ($i == "sys")  sys  = $(i-1)
    }
    val = user + sys
  }
  END {
    if (val == "") print "--"
    else printf "%d", val + 0.5
  }
')

# RAM usage matching Activity Monitor: (active + wired + occupied by compressor) / total
PAGE_SIZE=$(/usr/sbin/sysctl -n hw.pagesize 2>/dev/null || echo 16384)
TOTAL_MEM=$(/usr/sbin/sysctl -n hw.memsize 2>/dev/null || echo 0)

RAM_PCT=$(/usr/bin/vm_stat 2>/dev/null | /usr/bin/awk -v ps="$PAGE_SIZE" -v total="$TOTAL_MEM" '
  /Pages active:/                { gsub(/\./, "", $NF); active = $NF }
  /Pages wired down:/            { gsub(/\./, "", $NF); wired = $NF }
  /Pages occupied by compressor:/ { gsub(/\./, "", $NF); comp = $NF }
  END {
    if (total <= 0) { print "--"; exit }
    used = (active + wired + comp) * ps
    printf "%d", (used * 100 / total) + 0.5
  }
')

TILES=$(/usr/bin/python3 "$HOME/.config/sketchybar/plugins/telemetry_render.py" sys "$CPU_PCT" "$RAM_PCT") || exit 0
CPU_IMG=$(printf '%s\n' "$TILES" | /usr/bin/sed -n '1p')
RAM_IMG=$(printf '%s\n' "$TILES" | /usr/bin/sed -n '2p')

[[ -n "$CPU_IMG" && -n "$RAM_IMG" ]] && \
  "$SKETCHYBAR" --set sys.cpu background.image="$CPU_IMG" \
                --set sys.ram background.image="$RAM_IMG"
