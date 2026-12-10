#!/usr/bin/env python3
"""Render @2x Retina Telemetry Bar tiles for SketchyBar using Pillow."""

from __future__ import annotations

import math
import os
import pathlib
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont

SCALE = 2
TILE_H_PT = 52
CACHE_DIR = pathlib.Path(tempfile.gettempdir()) / f"sketchybar_tiles_{os.getuid()}"
FONT_PATH = "/System/Library/Fonts/SFNSMono.ttf"
ASSETS_DIR = pathlib.Path(__file__).resolve().parent.parent / "assets"

COLOR_GREEN = (48, 209, 88, 255)
COLOR_AMBER = (255, 159, 10, 255)
COLOR_RED = (255, 69, 58, 255)
COLOR_MUTED = (142, 142, 147, 255)
COLOR_PRIMARY = (255, 255, 255, 255)
COLOR_SECONDARY = (212, 212, 216, 255)
COLOR_TRACK = (255, 255, 255, 28)
COLOR_DIVIDER = (255, 255, 255, 30)


def _hex_to_rgba(color_hex: str) -> tuple[int, int, int, int]:
    s = color_hex.strip()
    if s.startswith("0x") or s.startswith("0X"):
        s = s[2:]
        if len(s) == 8:
            a = int(s[0:2], 16)
            r = int(s[2:4], 16)
            g = int(s[4:6], 16)
            b = int(s[6:8], 16)
            return (r, g, b, a)
    if s.startswith("#"):
        s = s[1:]
    if len(s) == 6:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16), 255)
    return COLOR_PRIMARY


def _load_font(pt: float, weight: str = "Regular") -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(FONT_PATH, int(round(pt * SCALE)))
    try:
        font.set_variation_by_name(weight)
    except Exception:
        pass
    return font


def _color_for_remaining(pct: int | None) -> tuple[int, int, int, int]:
    if pct is None:
        return COLOR_MUTED
    if pct >= 40:
        return COLOR_GREEN
    if pct >= 15:
        return COLOR_AMBER
    return COLOR_RED


def _color_for_load(pct: int | None) -> tuple[int, int, int, int]:
    if pct is None:
        return COLOR_MUTED
    if pct >= 85:
        return COLOR_RED
    if pct >= 60:
        return COLOR_AMBER
    return COLOR_GREEN


def _save_toggled_tile(name: str, img: Image.Image) -> str:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    slot0 = CACHE_DIR / f"{name}_0.png"
    slot1 = CACHE_DIR / f"{name}_1.png"
    target, old = (slot1, slot0) if slot0.exists() else (slot0, slot1)
    tmp = CACHE_DIR / f".{target.name}.{os.getpid()}.tmp"
    try:
        img.save(tmp, format="PNG")
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    try:
        old.unlink()
    except OSError:
        pass
    return str(target)


def _paste_icon(canvas: Image.Image, icon_path: str | pathlib.Path, x_pt: float, icon_pt: float) -> None:
    size_px = int(round(icon_pt * SCALE))
    with Image.open(icon_path) as raw:
        icon = raw.convert("RGBA").resize((size_px, size_px), Image.Resampling.LANCZOS)
    x_px = int(round(x_pt * SCALE))
    y_px = int(round(((TILE_H_PT - icon_pt) / 2.0) * SCALE))
    canvas.alpha_composite(icon, dest=(x_px, y_px))


def _draw_bar(
    draw: ImageDraw.ImageDraw,
    x_pt: float,
    y_pt: float,
    w_pt: float,
    h_pt: float,
    pct: int | None,
    fill_rgba: tuple[int, int, int, int],
) -> None:
    x0 = int(round(x_pt * SCALE))
    y0 = int(round(y_pt * SCALE))
    x1 = int(round((x_pt + w_pt) * SCALE))
    y1 = int(round((y_pt + h_pt) * SCALE))
    rad = max(1, (y1 - y0) // 2)
    draw.rounded_rectangle([x0, y0, x1, y1], radius=rad, fill=COLOR_TRACK)
    if pct is not None:
        clamped = max(4, min(100, pct))
        fill_w = max(h_pt, w_pt * clamped / 100.0)
        fx1 = min(x1, int(round((x_pt + fill_w) * SCALE)))
        draw.rounded_rectangle([x0, y0, fx1, y1], radius=rad, fill=fill_rgba)


def _draw_divider(draw: ImageDraw.ImageDraw, x_pt: float) -> None:
    dx0 = int(round(x_pt * SCALE))
    dx1 = dx0 + SCALE - 1
    dy0 = int(round(12.0 * SCALE))
    dy1 = int(round((TILE_H_PT - 12.0) * SCALE))
    draw.rectangle([dx0, dy0, dx1, dy1], fill=COLOR_DIVIDER)


def render_dual_bar_tile(
    name: str,
    icon_path: str | pathlib.Path,
    width_pt: int,
    left_pad: float,
    icon_pt: float,
    bar_w: float,
    short_pct: int | None,
    short_time: str,
    long_pct: int | None,
    long_time: str,
    left_divider_x: float | None = None,
    right_divider: bool = False,
) -> str:
    canvas = Image.new("RGBA", (width_pt * SCALE, TILE_H_PT * SCALE), (0, 0, 0, 0))
    _paste_icon(canvas, icon_path, left_pad, icon_pt)
    draw = ImageDraw.Draw(canvas)

    if left_divider_x is not None:
        _draw_divider(draw, left_divider_x)

    f_primary = _load_font(12.0, "Semibold")
    f_secondary = _load_font(12.0, "Medium")
    f_time = _load_font(11.5, "Regular")

    bar_x = left_pad + icon_pt + 10.0
    right_x = bar_x + bar_w

    # Row 1 (5h)
    p1_txt = f"{short_pct}%" if short_pct is not None else "—"
    p1_col = COLOR_PRIMARY if short_pct is not None else COLOR_MUTED
    draw.text((int(round(bar_x * SCALE)), int(round(5.0 * SCALE))), p1_txt, font=f_primary, fill=p1_col, anchor="lt")
    if short_time:
        draw.text((int(round(right_x * SCALE)), int(round(5.5 * SCALE))), short_time, font=f_time, fill=COLOR_MUTED, anchor="rt")
    _draw_bar(draw, bar_x, 20.5, bar_w, 4.0, short_pct, _color_for_remaining(short_pct))

    # Row 2 (7d)
    p2_txt = f"{long_pct}%" if long_pct is not None else "—"
    p2_col = COLOR_SECONDARY if long_pct is not None else COLOR_MUTED
    draw.text((int(round(bar_x * SCALE)), int(round(28.0 * SCALE))), p2_txt, font=f_secondary, fill=p2_col, anchor="lt")
    if long_time:
        draw.text((int(round(right_x * SCALE)), int(round(28.5 * SCALE))), long_time, font=f_time, fill=COLOR_MUTED, anchor="rt")
    _draw_bar(draw, bar_x, 43.5, bar_w, 4.0, long_pct, _color_for_remaining(long_pct))

    if right_divider:
        _draw_divider(draw, width_pt - 1.0)

    return _save_toggled_tile(name, canvas)


def render_single_bar_tile(
    name: str,
    icon_path: str | pathlib.Path,
    width_pt: int,
    left_pad: float,
    icon_pt: float,
    bar_w: float,
    pct: int | None,
    time_str: str = "",
    mode: str = "remaining",
    right_divider: bool = False,
    missing_text: str = "—",
) -> str:
    canvas = Image.new("RGBA", (width_pt * SCALE, TILE_H_PT * SCALE), (0, 0, 0, 0))
    _paste_icon(canvas, icon_path, left_pad, icon_pt)
    draw = ImageDraw.Draw(canvas)

    f_pct = _load_font(13.0, "Semibold")
    f_time = _load_font(11.5, "Regular")

    bar_x = left_pad + icon_pt + 10.0
    right_x = bar_x + bar_w

    pct_txt = f"{pct}%" if pct is not None else missing_text
    pct_col = COLOR_PRIMARY if pct is not None else COLOR_MUTED
    draw.text((int(round(bar_x * SCALE)), int(round(12.0 * SCALE))), pct_txt, font=f_pct, fill=pct_col, anchor="lt")
    if time_str:
        draw.text((int(round(right_x * SCALE)), int(round(13.5 * SCALE))), time_str, font=f_time, fill=COLOR_MUTED, anchor="rt")

    bar_h = 5.0 if mode == "remaining" else 4.5
    fill_col = _color_for_load(pct) if mode == "load" else _color_for_remaining(pct)
    _draw_bar(draw, bar_x, 31.0, bar_w, bar_h, pct, fill_col)

    if right_divider:
        _draw_divider(draw, width_pt - 1.0)

    return _save_toggled_tile(name, canvas)


def render_balance_tile(
    name: str,
    icon_path: str | pathlib.Path,
    left_pad: float,
    icon_pt: float,
    right_pad: float,
    text: str,
    color_hex: str,
    right_divider: bool = False,
) -> tuple[str, int]:
    f_bal = _load_font(15.0, "Semibold")
    text_w = max(18, math.ceil(f_bal.getlength(text) / SCALE))
    icon_gap = 10.0
    div_w = 1 if right_divider else 0
    width_pt = int(round(left_pad + icon_pt + icon_gap + text_w + right_pad + div_w))

    canvas = Image.new("RGBA", (width_pt * SCALE, TILE_H_PT * SCALE), (0, 0, 0, 0))
    _paste_icon(canvas, icon_path, left_pad, icon_pt)
    draw = ImageDraw.Draw(canvas)
    text_x = left_pad + icon_pt + icon_gap
    draw.text(
        (int(round(text_x * SCALE)), int(round((TILE_H_PT / 2.0) * SCALE))),
        text,
        font=f_bal,
        fill=_hex_to_rgba(color_hex),
        anchor="lm",
    )
    if right_divider:
        _draw_divider(draw, width_pt - 1.0)
    return (_save_toggled_tile(name, canvas), width_pt)


def render_macro_bar_tile(
    name: str,
    icon_path: str | pathlib.Path,
    width_pt: int,
    left_pad: float,
    icon_pt: float,
    bar_w: float,
    value: float | None,
    norm: float | None,
    fill_rgba: tuple[int, int, int, int],
    over_threshold: float | None = None,
    right_divider: bool = False,
) -> str:
    canvas = Image.new("RGBA", (width_pt * SCALE, TILE_H_PT * SCALE), (0, 0, 0, 0))
    _paste_icon(canvas, icon_path, left_pad, icon_pt)
    draw = ImageDraw.Draw(canvas)

    f_val = _load_font(12.5, "Semibold")
    f_norm = _load_font(11.0, "Regular")
    f_pct = _load_font(12.0, "Semibold")

    bar_x = left_pad + icon_pt + 10.0
    right_x = bar_x + bar_w

    val_txt = f"{round(value)}" if value is not None else "—"
    val_col = COLOR_PRIMARY if value is not None else COLOR_MUTED
    draw.text((int(round(bar_x * SCALE)), int(round(12.0 * SCALE))), val_txt, font=f_val, fill=val_col, anchor="lt")

    bar_pct: int | None = None
    bar_col = fill_rgba
    if norm is not None and norm > 0:
        norm_x = int(round(bar_x * SCALE + f_val.getlength(val_txt)))
        draw.text((norm_x, int(round(13.5 * SCALE))), f"/{round(norm)}", font=f_norm, fill=COLOR_MUTED, anchor="lt")
        if value is not None:
            ratio = value / norm
            pct_int = round(ratio * 100)
            if over_threshold is not None and ratio > over_threshold:
                bar_col = COLOR_RED
            pct_col = COLOR_MUTED if value <= 0 else bar_col
            draw.text((int(round(right_x * SCALE)), int(round(12.5 * SCALE))), f"{pct_int}%", font=f_pct, fill=pct_col, anchor="rt")
            if value > 0:
                bar_pct = min(100, max(1, pct_int))

    _draw_bar(draw, bar_x, 31.0, bar_w, 5.0, bar_pct, bar_col)

    if right_divider:
        _draw_divider(draw, width_pt - 1.0)

    return _save_toggled_tile(name, canvas)


def _parse_pct(raw: str) -> int | None:
    try:
        return max(0, min(100, int(raw)))
    except ValueError:
        return None


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "sys":
        cpu_pct = _parse_pct(sys.argv[2])
        ram_pct = _parse_pct(sys.argv[3])
        cpu_img = render_single_bar_tile(
            "sys_cpu",
            ASSETS_DIR / "cpu.png",
            width_pt=117,
            left_pad=16.0,
            icon_pt=22.0,
            bar_w=54.0,
            pct=cpu_pct,
            mode="load",
            right_divider=True,
            missing_text="--%",
        )
        ram_img = render_single_bar_tile(
            "sys_ram",
            ASSETS_DIR / "ram.png",
            width_pt=116,
            left_pad=14.0,
            icon_pt=22.0,
            bar_w=54.0,
            pct=ram_pct,
            mode="load",
            right_divider=False,
            missing_text="--%",
        )
        print(cpu_img)
        print(ram_img)
    else:
        sys.exit(2)
