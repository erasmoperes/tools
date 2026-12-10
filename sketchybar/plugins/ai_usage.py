#!/usr/bin/env python3
"""Fetch AI provider quotas/balances directly without CodexBar and update SketchyBar."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fcntl
import json
import math
import os
import pathlib
import re
import select
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

_PLUGIN_DIR = str(pathlib.Path(__file__).resolve().parent)
if _PLUGIN_DIR not in sys.path:
    sys.path.insert(0, _PLUGIN_DIR)

import telemetry_render

SKETCHYBAR = "/opt/homebrew/bin/sketchybar"
ASSETS_DIR = pathlib.Path(__file__).resolve().parent.parent / "assets"
REFRESH_ICON_IDLE = str(ASSETS_DIR / "refresh.png")
SPINNER_FRAMES = tuple(str(ASSETS_DIR / f"spinner_{i:02d}.png") for i in range(24))
MANUAL_LOCK_PATH = pathlib.Path(tempfile.gettempdir()) / f"sketchybar_ai_manual_{os.getuid()}.lock"
LOCAL_PROXY = "http://127.0.0.1:1081"
KIMI_LEVELDB_DIR = pathlib.Path.home() / "Library/Application Support/kimi-desktop/Local Storage/leveldb"
KIMI_CACHE_PATH = pathlib.Path(tempfile.gettempdir()) / f"sketchybar_kimi_cache_{os.getuid()}.json"
KIMI_CACHE_GRACE_SECS = 300.0
AGY_DAEMON_DIR = pathlib.Path.home() / ".gemini/antigravity/daemon"

JWT_RE = re.compile(rb"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
LEVELDB_MAGIC = b"\x57\xfb\x80\x8b\x24\x75\x47\xdb"

COLOR_GREEN = "0xff30d158"
COLOR_AMBER = "0xffff9f0a"
COLOR_RED = "0xffff453a"
COLOR_MUTED = "0xff8e8e93"

ITEM_ORDER = (
    "ai.agy_gem",
    "ai.agy_cl",
    "ai.gpt",
    "ai.ds",
    "ai.kimi",
)
_ISO_FRAC_RE = re.compile(r"\.(\d+)(?=(?:Z|[+-]\d{2}:?\d{2})?$)", re.IGNORECASE)


def color_for_balance(amount: float) -> str:
    if amount >= 2.0:
        return COLOR_GREEN
    if amount >= 0.5:
        return COLOR_AMBER
    return COLOR_RED


def _parse_reset_ts(val: object) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        ts = float(val)
        return ts / 1000.0 if ts > 1e12 else ts
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            ts = float(s)
            return ts / 1000.0 if ts > 1e12 else ts
        except ValueError:
            pass
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        s = _ISO_FRAC_RE.sub(lambda m: "." + (m.group(1) + "000000")[:6], s)
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return None


def _format_reset_delta(reset_ts: float | None, now_ts: float, pct: int | None) -> str:
    if reset_ts is None:
        return ""
    delta = reset_ts - now_ts
    if delta <= 0:
        return "" if (pct is not None and pct >= 100) else "0m"
    total_mins = int(math.ceil(delta / 60.0))
    if total_mins < 60:
        return f"{total_mins}m"
    total_hours = total_mins // 60
    rem_mins = total_mins % 60
    if total_hours < 24:
        return f"{total_hours}h{rem_mins:02d}m" if rem_mins else f"{total_hours}h"
    days = total_hours // 24
    rem_hours = total_hours % 24
    return f"{days}d{rem_hours}h" if rem_hours else f"{days}d"


# --- LevelDB / Snappy helpers ---

def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    res, shift = 0, 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, pos
        shift += 7
    raise ValueError("unexpected eof")


def _snappy_decompress(data: bytes) -> bytes:
    out = bytearray()
    _, pos = _read_varint(data, 0)
    while pos < len(data):
        tag = data[pos]
        pos += 1
        kind = tag & 0x03
        if kind == 0:
            n = tag >> 2
            if n < 60:
                length = n + 1
            else:
                extra = n - 59
                length = int.from_bytes(data[pos : pos + extra], "little") + 1
                pos += extra
            out.extend(data[pos : pos + length])
            pos += length
        else:
            if kind == 1:
                length = ((tag >> 2) & 0x07) + 4
                offset = ((tag >> 5) << 8) | data[pos]
                pos += 1
            elif kind == 2:
                length = (tag >> 2) + 1
                offset = int.from_bytes(data[pos : pos + 2], "little")
                pos += 2
            else:
                length = (tag >> 2) + 1
                offset = int.from_bytes(data[pos : pos + 4], "little")
                pos += 4
            for _ in range(length):
                out.append(out[-offset])
    return bytes(out)


def _iter_ldb_blocks(raw: bytes):
    """Yield decompressed data blocks from a LevelDB .ldb SSTable."""
    if len(raw) < 48 or raw[-8:] != LEVELDB_MAGIC:
        yield raw
        return
    try:
        footer = raw[-48:]
        _, pos = _read_varint(footer, 0)
        _, pos = _read_varint(footer, pos)
        idx_off, pos = _read_varint(footer, pos)
        idx_size, _ = _read_varint(footer, pos)

        def read_blk(off: int, size: int) -> bytes:
            blk = raw[off : off + size]
            return _snappy_decompress(blk) if raw[off + size] == 1 else blk

        idx_blk = read_blk(idx_off, idx_size)
        num_restarts = int.from_bytes(idx_blk[-4:], "little")
        idx_data = idx_blk[: len(idx_blk) - 4 - num_restarts * 4]
        pos = 0
        while pos < len(idx_data):
            _, pos = _read_varint(idx_data, pos)
            non_shared, pos = _read_varint(idx_data, pos)
            val_len, pos = _read_varint(idx_data, pos)
            pos += non_shared
            val = idx_data[pos : pos + val_len]
            pos += val_len
            boff, vpos = _read_varint(val, 0)
            bsize, _ = _read_varint(val, vpos)
            yield read_blk(boff, bsize)
    except Exception:
        yield raw


def decode_ldb_entries(raw: bytes):
    """Yield (key_bytes, val_bytes, seq, kind) from a LevelDB .ldb SSTable."""
    for blk in _iter_ldb_blocks(raw):
        if len(blk) < 4:
            continue
        num_restarts = int.from_bytes(blk[-4:], "little")
        end = len(blk) - 4 - num_restarts * 4
        if end < 0:
            continue
        pos = 0
        prev_key = b""
        while pos < end:
            try:
                shared, pos = _read_varint(blk, pos)
                non_shared, pos = _read_varint(blk, pos)
                val_len, pos = _read_varint(blk, pos)
            except Exception:
                break
            if pos + non_shared + val_len > end:
                break
            key = prev_key[:shared] + blk[pos : pos + non_shared]
            pos += non_shared
            val = blk[pos : pos + val_len]
            pos += val_len
            prev_key = key
            if len(key) >= 8:
                tag = int.from_bytes(key[-8:], "little")
                yield key[:-8], val, tag >> 8, tag & 0xFF


def decode_log_entries(raw: bytes):
    """Yield (key_bytes, val_bytes, seq, kind) from a LevelDB WAL .log file."""
    records = []
    cur = bytearray()
    block_size = 32768
    off = 0
    while off < len(raw):
        block = raw[off : off + block_size]
        off += block_size
        pos = 0
        while pos + 7 <= len(block):
            length = int.from_bytes(block[pos + 4 : pos + 6], "little")
            rtype = block[pos + 6]
            pos += 7
            if rtype == 0 or pos + length > len(block):
                break
            chunk = block[pos : pos + length]
            pos += length
            if rtype == 1:  # FULL
                records.append(chunk)
                cur.clear()
            elif rtype == 2:  # FIRST
                cur = bytearray(chunk)
            elif rtype == 3:  # MIDDLE
                cur.extend(chunk)
            elif rtype == 4:  # LAST
                cur.extend(chunk)
                records.append(bytes(cur))
                cur.clear()
    for rec in records:
        if len(rec) < 12:
            continue
        seq = int.from_bytes(rec[0:8], "little")
        count = int.from_bytes(rec[8:12], "little")
        pos = 12
        for i in range(count):
            if pos >= len(rec):
                break
            kind = rec[pos]
            pos += 1
            try:
                klen, pos = _read_varint(rec, pos)
                key = rec[pos : pos + klen]
                pos += klen
                if kind == 1:  # Put
                    vlen, pos = _read_varint(rec, pos)
                    val = rec[pos : pos + vlen]
                    pos += vlen
                    yield key, val, seq + i, 1
                elif kind == 0:  # Delete
                    yield key, b"", seq + i, 0
            except Exception:
                break


def decode_chromium_str(b: bytes) -> str:
    if not b:
        return ""
    if b[0] == 1:
        return b[1:].decode("utf-8", errors="ignore")
    if b[0] == 0:
        return b[1:].decode("utf-16-le", errors="ignore")
    return b.decode("utf-8", errors="ignore")


# --- 1. Antigravity ---

def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def _render_agy_pair(
    g_short_pct: int | None,
    g_short_reset: float | None,
    g_long_pct: int | None,
    g_long_reset: float | None,
    c_short_pct: int | None,
    c_short_reset: float | None,
    c_long_pct: int | None,
    c_long_reset: float | None,
    now_ts: float,
) -> dict[str, str]:
    return {
        "ai.agy_gem": telemetry_render.render_dual_bar_tile(
            "ai_agy_gem",
            ASSETS_DIR / "gemini_agy.png",
            width_pt=174,
            left_pad=29.0,
            icon_pt=26.0,
            bar_w=94.0,
            short_pct=g_short_pct,
            short_time=_format_reset_delta(g_short_reset, now_ts, g_short_pct) if g_short_pct is not None else "",
            long_pct=g_long_pct,
            long_time=_format_reset_delta(g_long_reset, now_ts, g_long_pct) if g_long_pct is not None else "",
            left_divider_x=14.0,
            right_divider=True,
        ),
        "ai.agy_cl": telemetry_render.render_dual_bar_tile(
            "ai_agy_cl",
            ASSETS_DIR / "claude_agy.png",
            width_pt=159,
            left_pad=14.0,
            icon_pt=26.0,
            bar_w=94.0,
            short_pct=c_short_pct,
            short_time=_format_reset_delta(c_short_reset, now_ts, c_short_pct) if c_short_pct is not None else "",
            long_pct=c_long_pct,
            long_time=_format_reset_delta(c_long_reset, now_ts, c_long_pct) if c_long_pct is not None else "",
            right_divider=True,
        ),
    }


def _agy_fallback() -> dict[str, str]:
    return _render_agy_pair(None, None, None, None, None, None, None, None, 0.0)


def fetch_antigravity() -> dict[str, str]:
    try:
        if not AGY_DAEMON_DIR.is_dir():
            return _agy_fallback()
        files = sorted(
            AGY_DAEMON_DIR.glob("hub_*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not files:
            return _agy_fallback()

        live_entries = []
        other_entries = []
        for path in files:
            try:
                info = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            pid = info.get("pid")
            if isinstance(pid, int) and _pid_alive(pid):
                live_entries.append(info)
            else:
                other_entries.append(info)

        ctx = ssl._create_unverified_context()
        data = None
        for info in live_entries + other_entries:
            csrf = info.get("csrfToken") or info.get("csrf_token") or ""
            http_port = info.get("httpPort") or info.get("http_port")
            https_port = info.get("httpsPort") or info.get("https_port")
            targets = []
            if http_port:
                targets.append(("http", http_port))
            if https_port:
                targets.append(("https", https_port))
            for scheme, port in targets:
                url = f"{scheme}://127.0.0.1:{port}/exa.language_server_pb.LanguageServerService/RetrieveUserQuotaSummary"
                req = urllib.request.Request(
                    url,
                    data=b"{}",
                    headers={
                        "Content-Type": "application/json",
                        "Connect-Protocol-Version": "1",
                        "X-Codeium-Csrf-Token": str(csrf),
                    },
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(
                        req,
                        timeout=3,
                        context=ctx if scheme == "https" else None,
                    ) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                        break
                except Exception:
                    continue
            if data is not None:
                break

        if not isinstance(data, dict):
            return _agy_fallback()

        groups = (data.get("response") or {}).get("groups") or []
        buckets: dict[str, dict] = {}
        for group in groups:
            for b in group.get("buckets") or []:
                bid = b.get("bucketId")
                if bid:
                    buckets[bid] = b

        def bucket_info(bucket_id: str) -> tuple[int | None, float | None]:
            b = buckets.get(bucket_id)
            if not isinstance(b, dict) or b.get("remainingFraction") is None:
                return (None, None)
            try:
                frac = float(b["remainingFraction"])
                pct = max(0, min(100, math.floor(frac * 100.0)))
            except (TypeError, ValueError):
                return (None, None)
            return (pct, _parse_reset_ts(b.get("resetTime")))

        now_ts = time.time()
        g_short_pct, g_short_reset = bucket_info("gemini-5h")
        g_long_pct, g_long_reset = bucket_info("gemini-weekly")
        c_short_pct, c_short_reset = bucket_info("3p-5h")
        c_long_pct, c_long_reset = bucket_info("3p-weekly")

        return _render_agy_pair(
            g_short_pct,
            g_short_reset,
            g_long_pct,
            g_long_reset,
            c_short_pct,
            c_short_reset,
            c_long_pct,
            c_long_reset,
            now_ts,
        )
    except Exception:
        return _agy_fallback()


# --- 2. Codex / GPT ---

def _find_codex_bin() -> str | None:
    candidates = [
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
        "/opt/homebrew/bin/codex",
        shutil.which("codex") or "",
    ]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def _render_gpt_tile(pct: int | None, reset_ts: float | None, now_ts: float) -> dict[str, str]:
    time_str = _format_reset_delta(reset_ts, now_ts, pct) if pct is not None else ""
    return {
        "ai.gpt": telemetry_render.render_single_bar_tile(
            "ai_gpt",
            ASSETS_DIR / "openai.png",
            width_pt=151,
            left_pad=14.0,
            icon_pt=22.0,
            bar_w=90.0,
            pct=pct,
            time_str=time_str,
            mode="remaining",
            right_divider=True,
        )
    }


def fetch_codex() -> dict[str, str]:
    codex_bin = _find_codex_bin()
    if not codex_bin:
        return _render_gpt_tile(None, None, 0.0)

    env = os.environ.copy()
    env["HTTP_PROXY"] = LOCAL_PROXY
    env["HTTPS_PROXY"] = LOCAL_PROXY
    env["ALL_PROXY"] = LOCAL_PROXY

    proc = None
    try:
        proc = subprocess.Popen(
            [codex_bin, "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            env=env,
        )
        assert proc.stdin is not None and proc.stdout is not None
        init_req = (
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"clientInfo": {"name": "sketchybar", "version": "1.0"}},
                }
            )
            + "\n"
        ).encode("utf-8")
        proc.stdin.write(init_req)
        proc.stdin.flush()

        deadline = time.monotonic() + 10.0
        buf = bytearray()
        stdout_fd = proc.stdout.fileno()
        rl_result = None
        sent_limits = False

        while time.monotonic() < deadline:
            while b"\n" in buf:
                line_bytes, _, rest = buf.partition(b"\n")
                buf = bytearray(rest)
                line_str = line_bytes.decode("utf-8", errors="replace").strip()
                if not line_str:
                    continue
                try:
                    msg = json.loads(line_str)
                except Exception:
                    continue
                if msg.get("id") == 1 and not sent_limits:
                    sent_limits = True
                    follow = (
                        json.dumps({"jsonrpc": "2.0", "method": "initialized", "params": {}})
                        + "\n"
                        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": {}})
                        + "\n"
                    ).encode("utf-8")
                    proc.stdin.write(follow)
                    proc.stdin.flush()
                elif msg.get("id") == 2:
                    rl_result = msg.get("result") or {}
                    break
            if rl_result is not None:
                break

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            ready, _, _ = select.select([stdout_fd], [], [], remaining)
            if not ready:
                break
            chunk = os.read(stdout_fd, 65536)
            if not chunk:
                break
            buf.extend(chunk)

        if not isinstance(rl_result, dict):
            return _render_gpt_tile(None, None, 0.0)

        rl = rl_result.get("rateLimits")
        if not isinstance(rl, dict):
            by_id = rl_result.get("rateLimitsByLimitId") or {}
            if isinstance(by_id, dict):
                rl = by_id.get("codex")
                if not isinstance(rl, dict):
                    for v in by_id.values():
                        if isinstance(v, dict):
                            rl = v
                            break
        if not isinstance(rl, dict):
            return _render_gpt_tile(None, None, 0.0)

        short_pct: int | None = None
        short_reset: float | None = None
        long_pct: int | None = None
        long_reset: float | None = None
        for win in (rl.get("primary"), rl.get("secondary")):
            if not isinstance(win, dict) or win.get("usedPercent") is None:
                continue
            try:
                rem = max(0, min(100, math.floor(100.0 - float(win["usedPercent"]))))
            except (TypeError, ValueError):
                continue
            reset_ts = _parse_reset_ts(win.get("resetsAt") or win.get("resetAt") or win.get("resets_at"))
            mins = win.get("windowDurationMins")
            if mins is None:
                mins = win.get("windowMinutes")
            try:
                mins_val = int(mins) if mins is not None else None
            except (TypeError, ValueError):
                mins_val = None

            if mins_val is not None and mins_val <= 360:
                short_pct, short_reset = rem, reset_ts
            elif mins_val is not None and mins_val >= 1440:
                long_pct, long_reset = rem, reset_ts
            elif short_pct is None:
                short_pct, short_reset = rem, reset_ts
            elif long_pct is None:
                long_pct, long_reset = rem, reset_ts

        pct, reset_ts = (long_pct, long_reset) if long_pct is not None else (short_pct, short_reset)
        if pct is None:
            return _render_gpt_tile(None, None, 0.0)
        return _render_gpt_tile(pct, reset_ts, time.time())
    except Exception:
        return _render_gpt_tile(None, None, 0.0)
    finally:
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass


# --- 3. DeepSeek ---

def _iter_chromium_leveldb_dirs() -> list[pathlib.Path]:
    home = pathlib.Path.home()
    dirs: list[pathlib.Path] = []
    seen: set[pathlib.Path] = set()

    def add(p: pathlib.Path) -> None:
        if p.is_dir() and p not in seen:
            seen.add(p)
            dirs.append(p)

    chrome_base = home / "Library/Application Support/Google/Chrome"
    add(chrome_base / "Default/Local Storage/leveldb")
    for p in sorted(chrome_base.glob("Profile */Local Storage/leveldb")):
        add(p)

    other_bases = [
        home / "Library/Application Support/Chromium",
        home / "Library/Application Support/Arc/User Data",
        home / "Library/Application Support/BraveSoftware/Brave-Browser",
        home / "Library/Application Support/Microsoft Edge",
        home / "Library/Application Support/Yandex/YandexBrowser",
    ]
    for base in other_bases:
        add(base / "Default/Local Storage/leveldb")
        for p in sorted(base.glob("Profile */Local Storage/leveldb")):
            add(p)
    return dirs


def _extract_deepseek_token(ldb_dir: pathlib.Path) -> str | None:
    prefix = b"_https://platform.deepseek.com\x00"
    latest_seq = -1
    latest_kind = 0
    latest_val = ""
    try:
        files = sorted(ldb_dir.iterdir())
    except OSError:
        return None
    for path in files:
        if path.suffix not in (".ldb", ".log") or not path.is_file():
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        entries = decode_ldb_entries(raw) if path.suffix == ".ldb" else decode_log_entries(raw)
        for k, v, seq, kind in entries:
            if not k.startswith(prefix):
                continue
            kname = decode_chromium_str(k[len(prefix) :])
            if kname != "userToken":
                continue
            if seq >= latest_seq:
                latest_seq = seq
                latest_kind = kind
                latest_val = decode_chromium_str(v) if kind == 1 else ""
    if latest_kind != 1 or not latest_val:
        return None
    try:
        parsed = json.loads(latest_val)
        if isinstance(parsed, dict) and parsed.get("value"):
            return str(parsed["value"])
    except Exception:
        pass
    return latest_val


def _currency_symbol(curr: str) -> str:
    return {"USD": "$", "CNY": "¥", "EUR": "€", "GBP": "£"}.get(curr.upper(), "$")


def _render_ds_tile(text: str, color: str) -> dict[str, tuple[str, int]]:
    return {
        "ai.ds": telemetry_render.render_balance_tile(
            "ai_ds",
            ASSETS_DIR / "deepseek.png",
            left_pad=14.0,
            icon_pt=22.0,
            right_pad=14.0,
            text=text,
            color_hex=color,
            right_divider=True,
        )
    }


def _format_balance(curr: str, amount: float) -> dict[str, tuple[str, int]]:
    sym = _currency_symbol(curr)
    return _render_ds_tile(f"{sym}{amount:.2f}", color_for_balance(amount))


def fetch_deepseek() -> dict[str, tuple[str, int]]:
    try:
        seen_tokens: set[str] = set()
        for ldb_dir in _iter_chromium_leveldb_dirs():
            tok = _extract_deepseek_token(ldb_dir)
            if not tok or tok in seen_tokens:
                continue
            seen_tokens.add(tok)
            req = urllib.request.Request(
                "https://platform.deepseek.com/api/v0/users/get_user_summary",
                headers={
                    "Authorization": f"Bearer {tok}",
                    "Accept": "application/json",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=6) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
            except Exception:
                continue
            if body.get("code") != 0:
                continue
            biz = ((body.get("data") or {}).get("biz_data")) or {}
            totals: dict[str, float] = {}
            for wallet_list_key in ("normal_wallets", "bonus_wallets"):
                for w in biz.get(wallet_list_key) or []:
                    if not isinstance(w, dict):
                        continue
                    curr = str(w.get("currency") or "USD").upper()
                    try:
                        bal = float(w.get("balance") or 0.0)
                    except (TypeError, ValueError):
                        continue
                    totals[curr] = totals.get(curr, 0.0) + bal
            if totals:
                if "USD" in totals:
                    return _format_balance("USD", totals["USD"])
                if "CNY" in totals:
                    return _format_balance("CNY", totals["CNY"])
                first_curr = next(iter(totals))
                return _format_balance(first_curr, totals[first_curr])

        api_key = os.environ.get("DEEPSEEK_API_KEY")
        if api_key:
            req = urllib.request.Request(
                "https://api.deepseek.com/user/balance",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Accept": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=6) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            infos = body.get("balance_infos") or []
            if isinstance(infos, list) and infos:
                chosen = None
                for item in infos:
                    if isinstance(item, dict) and str(item.get("currency") or "").upper() == "USD":
                        chosen = item
                        break
                if chosen is None and isinstance(infos[0], dict):
                    chosen = infos[0]
                if chosen is not None:
                    curr = str(chosen.get("currency") or "USD").upper()
                    amount = float(chosen.get("total_balance") or 0.0)
                    return _format_balance(curr, amount)
    except Exception:
        pass
    return _render_ds_tile("—", COLOR_MUTED)


# --- 4. Kimi ---

def extract_kimi_desktop_token() -> str | None:
    """Read the freshest access JWT from Kimi Desktop's LevelDB storage."""
    if not KIMI_LEVELDB_DIR.is_dir():
        return None
    best_exp = -1
    best_tok = None
    try:
        entries = list(KIMI_LEVELDB_DIR.iterdir())
    except OSError:
        return None

    def consider_bytes(buf: bytes) -> None:
        nonlocal best_exp, best_tok
        for match in JWT_RE.finditer(buf):
            tok = match.group(0).decode("ascii", errors="ignore")
            try:
                payload_b64 = tok.split(".")[1]
                payload_b64 += "=" * (-len(payload_b64) % 4)
                payload = json.loads(base64.urlsafe_b64decode(payload_b64))
                if payload.get("typ") != "access":
                    continue
                exp = int(payload.get("exp", 0))
            except Exception:
                continue
            if exp > best_exp:
                best_exp = exp
                best_tok = tok

    raw_files: list[tuple[pathlib.Path, bytes]] = []
    for path in entries:
        if path.suffix not in (".log", ".ldb") or not path.is_file():
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        raw_files.append((path, raw))
        decoded_entries = decode_ldb_entries(raw) if path.suffix == ".ldb" else decode_log_entries(raw)
        for _, v, _, kind in decoded_entries:
            if kind != 1 or not v:
                continue
            if v[0] == 0:
                decoded_str = decode_chromium_str(v)
                if decoded_str:
                    consider_bytes(decoded_str.encode("utf-8", errors="ignore"))
            else:
                consider_bytes(v)

    if best_tok is None:
        for path, raw in raw_files:
            chunks = _iter_ldb_blocks(raw) if path.suffix == ".ldb" else (raw,)
            for chunk in chunks:
                consider_bytes(chunk)
    return best_tok


def _quota_remaining_pct(detail: dict | None) -> int | None:
    if not isinstance(detail, dict):
        return None
    try:
        limit = float(detail.get("limit", 0))
    except (TypeError, ValueError):
        return None
    if limit <= 0:
        return None
    if "remaining" in detail and detail["remaining"] not in (None, ""):
        try:
            rem = float(detail["remaining"])
        except (TypeError, ValueError):
            return None
    else:
        try:
            used = float(detail.get("used", 0))
        except (TypeError, ValueError):
            used = 0.0
        rem = max(0.0, limit - used)
    return max(0, min(100, math.floor((rem / limit) * 100.0)))


def _save_kimi_cache(
    short_pct: int | None,
    short_reset: float | None,
    long_pct: int | None,
    long_reset: float | None,
    now_ts: float,
) -> None:
    payload = {
        "short_pct": short_pct,
        "short_reset": short_reset,
        "long_pct": long_pct,
        "long_reset": long_reset,
        "fetched_at": now_ts,
    }
    try:
        fd, tmp_path = tempfile.mkstemp(
            dir=str(KIMI_CACHE_PATH.parent),
            prefix=f".{KIMI_CACHE_PATH.name}.",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
            os.replace(tmp_path, KIMI_CACHE_PATH)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    except OSError:
        pass


def _load_kimi_cache(now_ts: float) -> tuple[int | None, float | None, int | None, float | None] | None:
    try:
        data = json.loads(KIMI_CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    fetched_at = data.get("fetched_at")
    if not isinstance(fetched_at, (int, float)) or isinstance(fetched_at, bool):
        return None
    if now_ts - float(fetched_at) > KIMI_CACHE_GRACE_SECS:
        return None
    short_pct = data.get("short_pct")
    long_pct = data.get("long_pct")
    if not isinstance(short_pct, int) or isinstance(short_pct, bool):
        short_pct = None
    if not isinstance(long_pct, int) or isinstance(long_pct, bool):
        long_pct = None
    if short_pct is None and long_pct is None:
        return None
    short_reset = data.get("short_reset")
    long_reset = data.get("long_reset")
    if not isinstance(short_reset, (int, float)) or isinstance(short_reset, bool):
        short_reset = None
    if not isinstance(long_reset, (int, float)) or isinstance(long_reset, bool):
        long_reset = None
    return (
        short_pct,
        float(short_reset) if short_reset is not None else None,
        long_pct,
        float(long_reset) if long_reset is not None else None,
    )


def _render_kimi_tile(
    short_pct: int | None,
    short_reset: float | None,
    long_pct: int | None,
    long_reset: float | None,
    now_ts: float,
) -> dict[str, str]:
    return {
        "ai.kimi": telemetry_render.render_dual_bar_tile(
            "ai_kimi",
            ASSETS_DIR / "kimi.png",
            width_pt=160,
            left_pad=14.0,
            icon_pt=22.0,
            bar_w=98.0,
            short_pct=short_pct,
            short_time=_format_reset_delta(short_reset, now_ts, short_pct) if short_pct is not None else "",
            long_pct=long_pct,
            long_time=_format_reset_delta(long_reset, now_ts, long_pct) if long_pct is not None else "",
            right_divider=False,
        )
    }


def _kimi_fallback() -> dict[str, str]:
    return _render_kimi_tile(None, None, None, None, 0.0)


def fetch_kimi() -> dict[str, str]:
    try:
        token = extract_kimi_desktop_token()
        if not token:
            cached = _load_kimi_cache(time.time())
            return _render_kimi_tile(*cached, time.time()) if cached else _kimi_fallback()
        req = urllib.request.Request(
            "https://www.kimi.com/apiv2/kimi.gateway.billing.v1.BillingService/GetUsages",
            data=json.dumps({"scope": ["FEATURE_CODING"]}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "Authorization": f"Bearer {token}",
                "Cookie": f"kimi-auth={token}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        usages = data.get("usages") or []
        first_usage = usages[0] if usages and isinstance(usages[0], dict) else {}

        short_detail = None
        limits = first_usage.get("limits") or []
        for lim in limits:
            if not isinstance(lim, dict):
                continue
            win = lim.get("window") or {}
            if win.get("duration") == 300:
                short_detail = lim.get("detail")
                break
        if short_detail is None and limits and isinstance(limits[0], dict):
            short_detail = limits[0].get("detail")

        long_detail = data.get("totalQuota")
        if not isinstance(long_detail, dict):
            long_detail = first_usage.get("detail")

        short_reset = _parse_reset_ts((short_detail or {}).get("resetTime") if isinstance(short_detail, dict) else None)
        long_reset_raw = (long_detail or {}).get("resetTime") if isinstance(long_detail, dict) else None
        if long_reset_raw is None and isinstance(first_usage.get("detail"), dict):
            long_reset_raw = first_usage["detail"].get("resetTime")
        long_reset = _parse_reset_ts(long_reset_raw)

        now_ts = time.time()
        short_pct = _quota_remaining_pct(short_detail)
        long_pct = _quota_remaining_pct(long_detail)
        if short_pct is None and long_pct is None:
            cached = _load_kimi_cache(now_ts)
            return _render_kimi_tile(*cached, now_ts) if cached else _kimi_fallback()
        _save_kimi_cache(short_pct, short_reset, long_pct, long_reset, now_ts)
        return _render_kimi_tile(short_pct, short_reset, long_pct, long_reset, now_ts)
    except Exception:
        now_ts = time.time()
        cached = _load_kimi_cache(now_ts)
        return _render_kimi_tile(*cached, now_ts) if cached else _kimi_fallback()


def _spin_refresh(stop_event: threading.Event) -> None:
    period = 1.0 / 30.0
    idx = 0
    next_tick = time.monotonic()
    while not stop_event.is_set():
        subprocess.run(
            [SKETCHYBAR, "--set", "ai.refresh", f"background.image={SPINNER_FRAMES[idx]}"],
            check=False,
        )
        idx = (idx + 1) % len(SPINNER_FRAMES)
        next_tick += period
        delay = next_tick - time.monotonic()
        if delay > 0:
            stop_event.wait(delay)
        else:
            next_tick = time.monotonic()


def main() -> None:
    manual = os.environ.get("AI_MANUAL") == "1"
    lock_fh = None
    stop_spin: threading.Event | None = None
    spin_thread: threading.Thread | None = None
    if manual:
        try:
            lock_fh = open(MANUAL_LOCK_PATH, "w", encoding="utf-8")
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if lock_fh is not None:
                lock_fh.close()
            return
        except OSError:
            if lock_fh is not None:
                lock_fh.close()
                lock_fh = None
        stop_spin = threading.Event()
        spin_thread = threading.Thread(target=_spin_refresh, args=(stop_spin,), daemon=True)
        spin_thread.start()

    fetchers = (fetch_antigravity, fetch_codex, fetch_deepseek, fetch_kimi)
    items: dict[str, str | tuple[str, int]] = {}
    updated = False
    try:
        with ThreadPoolExecutor(max_workers=len(fetchers)) as pool:
            futures = [pool.submit(fn) for fn in fetchers]
            for fut in futures:
                try:
                    res = fut.result()
                    if isinstance(res, dict):
                        items.update(res)
                except Exception:
                    pass

        args = [SKETCHYBAR]
        for item_name in ITEM_ORDER:
            val = items.get(item_name)
            if isinstance(val, tuple):
                img_path, width_pt = val
                args.extend(["--set", item_name, f"background.image={img_path}", f"width={width_pt}"])
            elif val:
                args.extend(["--set", item_name, f"background.image={val}"])
        if stop_spin is not None and spin_thread is not None:
            stop_spin.set()
            spin_thread.join(timeout=0.5)
        if manual:
            args.extend(["--set", "ai.refresh", f"background.image={REFRESH_ICON_IDLE}"])
        if len(args) > 1:
            subprocess.run(args, check=False)
        updated = True
    finally:
        if stop_spin is not None:
            stop_spin.set()
        if spin_thread is not None:
            spin_thread.join(timeout=0.5)
        if manual and not updated:
            subprocess.run(
                [SKETCHYBAR, "--set", "ai.refresh", f"background.image={REFRESH_ICON_IDLE}"],
                check=False,
            )
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            lock_fh.close()


if __name__ == "__main__":
    main()
