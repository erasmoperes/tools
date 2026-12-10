#!/usr/bin/env python3
"""Fetch today's КБЖУ from health.adrofa.ru and render SketchyBar tiles."""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import urllib.request

PLUGIN_DIR = pathlib.Path(__file__).resolve().parent
ASSETS_DIR = PLUGIN_DIR.parent / "assets"
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from telemetry_render import render_macro_bar_tile  # noqa: E402

SKETCHYBAR = shutil.which("sketchybar") or "/opt/homebrew/bin/sketchybar"
API_BASE = "https://health.adrofa.ru/api/food"
CACHE_PATH = pathlib.Path(tempfile.gettempdir()) / f"sketchybar_health_cache_{os.getuid()}.json"

# (item_name, tile_name, key, icon, width_pt, left_pad, bar_w, fill_rgba, over_threshold, right_divider)
MACRO_SPECS = [
    ("health.kcal", "health_kcal", "kcal", "macro_k.png", 177, 16.0, 114.0, (245, 158, 11, 255), 1.05, True),
    ("health.protein", "health_protein", "protein", "macro_b.png", 157, 14.0, 96.0, (59, 130, 246, 255), None, True),
    ("health.fat", "health_fat", "fat", "macro_j.png", 149, 14.0, 88.0, (34, 197, 94, 255), 1.15, True),
    ("health.carbs", "health_carbs", "carbs", "macro_u.png", 158, 14.0, 96.0, (168, 85, 247, 255), None, False),
]


def _fetch_days(date_from: str, date_to: str) -> list[dict]:
    url = f"{API_BASE}?from={date_from}&to={date_to}"
    req = urllib.request.Request(url, headers={"User-Agent": "sketchybar-health/1.0"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    days = payload.get("days")
    return days if isinstance(days, list) else []


def _extract_macros(day: dict) -> tuple[dict[str, float], dict[str, float]]:
    values = {
        key: float(day[key])
        for key in ("kcal", "protein", "fat", "carbs")
        if day.get(key) is not None
    }
    raw_norm = day.get("norm") if isinstance(day.get("norm"), dict) else {}
    norm = {
        key: float(raw_norm[key])
        for key in ("kcal", "protein", "fat", "carbs")
        if raw_norm.get(key) is not None
    }
    return values, norm


def _load_today_cache(today_str: str) -> tuple[dict[str, float], dict[str, float]] | None:
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        if data.get("date") != today_str:
            return None
        vals = data.get("values")
        norm = data.get("norm")
        if isinstance(vals, dict) and isinstance(norm, dict):
            return (
                {k: float(v) for k, v in vals.items()},
                {k: float(v) for k, v in norm.items()},
            )
    except Exception:
        pass
    return None


def _save_today_cache(today_str: str, values: dict[str, float], norm: dict[str, float]) -> None:
    tmp = CACHE_PATH.with_name(f".{CACHE_PATH.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(
            json.dumps({"date": today_str, "values": values, "norm": norm}),
            encoding="utf-8",
        )
        os.replace(tmp, CACHE_PATH)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass


def _find_latest_norm(today: dt.date) -> dict[str, float]:
    prev_start = (today - dt.timedelta(days=3)).isoformat()
    prev_end = (today - dt.timedelta(days=1)).isoformat()
    prev_days = _fetch_days(prev_start, prev_end)
    valid_days = sorted(
        (d for d in prev_days if isinstance(d, dict)),
        key=lambda d: str(d.get("date") or ""),
        reverse=True,
    )
    for day in valid_days:
        if isinstance(day.get("norm"), dict):
            _, norm = _extract_macros(day)
            if norm:
                return norm
    return {}


def fetch_today_macros() -> tuple[dict[str, float | None], dict[str, float | None]]:
    today = dt.date.today()
    today_str = today.isoformat()
    try:
        days = _fetch_days(today_str, today_str)
        today_entry = next((d for d in days if isinstance(d, dict) and d.get("date") == today_str), None)
        if today_entry is not None:
            values, norm = _extract_macros(today_entry)
            if not norm:
                norm = _find_latest_norm(today)
            _save_today_cache(today_str, values, norm)
            return values, norm

        # Today has no logged meals yet: look back up to 3 days for latest daily norm.
        norm = _find_latest_norm(today)
        values = {k: 0.0 for k in ("kcal", "protein", "fat", "carbs")}
        _save_today_cache(today_str, values, norm)
        return values, norm
    except Exception:
        cached = _load_today_cache(today_str)
        if cached is not None:
            return cached
        empty = {k: None for k in ("kcal", "protein", "fat", "carbs")}
        return empty, empty


def main() -> None:
    values, norm = fetch_today_macros()
    args = [SKETCHYBAR]
    for item_name, tile_name, key, icon_file, width_pt, left_pad, bar_w, fill_rgba, over_threshold, right_div in MACRO_SPECS:
        img_path = render_macro_bar_tile(
            name=tile_name,
            icon_path=ASSETS_DIR / icon_file,
            width_pt=width_pt,
            left_pad=left_pad,
            icon_pt=22.0,
            bar_w=bar_w,
            value=values.get(key),
            norm=norm.get(key),
            fill_rgba=fill_rgba,
            over_threshold=over_threshold,
            right_divider=right_div,
        )
        args.extend(["--set", item_name, f"background.image={img_path}"])
    if len(args) > 1:
        subprocess.run(args, check=False)


if __name__ == "__main__":
    main()
