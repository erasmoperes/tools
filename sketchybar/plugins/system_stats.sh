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

color_for_load() {
  local pct="$1"
  if [[ "$pct" == "--" ]]; then
    echo "0xff8e8e93"
  elif (( pct >= 85 )); then
    echo "0xffff453a"
  elif (( pct >= 60 )); then
    echo "0xffff9f0a"
  else
    echo "0xff30d158"
  fi
}

CPU_COLOR=$(color_for_load "$CPU_PCT")
RAM_COLOR=$(color_for_load "$RAM_PCT")

"$SKETCHYBAR" --set sys.cpu label="${CPU_PCT}%" label.color="$CPU_COLOR" \
              --set sys.ram label="${RAM_PCT}%" label.color="$RAM_COLOR"
