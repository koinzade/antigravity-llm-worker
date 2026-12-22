#!/usr/bin/env python3
"""
Zero-dependency stdio MCP server + full interactive MCP App UI for the sidekick plugin.
Everything lives inside Antigravity's side pane (ui://sidekick/dashboard.html) —
no separate browser window, no manual JSON editing, no PowerShell needed.

Strict UTF-8 stdio + ensure_ascii=True so Windows Turkish/non-UTF-8 locales never hit EOF.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

if hasattr(sys.stdin, "reconfigure"):
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SCRIPT_DIR.parent.parent
GITHUB_REPO = "koinzade/sidekick"
sys.path.insert(0, str(SCRIPT_DIR))

import concurrent.futures  # noqa: E402
import io  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import urllib.request  # noqa: E402
import uuid  # noqa: E402
import zipfile  # noqa: E402
import worker  # noqa: E402
import dashboard  # noqa: E402

_STDOUT_LOCK = threading.Lock()
_TASKS_LOCK = threading.Lock()
_ACTIVE_TASKS: dict[str, dict[str, Any]] = {}
_DETECTED_HOST: str | None = None
_KNOWN_HOSTS = ("antigravity", "claude", "codex", "generic")


def _detect_host_from_client_info(client_info: dict[str, Any] | None) -> str | None:
    if not isinstance(client_info, dict):
        return None
    name = str(client_info.get("name") or "").strip().lower()
    if not name:
        return None
    if "claude" in name:
        return "claude"
    if "codex" in name or "openai" in name:
        return "codex"
    if "antigravity" in name or "gemini" in name:
        return "antigravity"
    return "generic"


def _resolve_host() -> str:
    env_host = os.environ.get("SIDEKICK_HOST", "auto").strip().lower()
    if env_host in _KNOWN_HOSTS:
        return env_host
    if _DETECTED_HOST in _KNOWN_HOSTS:
        return _DETECTED_HOST
    return "antigravity"


def _is_antigravity_host() -> bool:
    return _resolve_host() == "antigravity"


def _get_visible_tools() -> list[dict[str, Any]]:
    if _is_antigravity_host():
        return TOOLS
    visible: list[dict[str, Any]] = []
    for tool in TOOLS:
        if tool.get("_meta") is APP_ONLY:
            continue
        if tool.get("name") == "sidekick_dashboard":
            visible.append(
                {
                    "name": "sidekick_dashboard",
                    "title": "Sidekick Dashboard",
                    "description": (
                        "Start and open the local Sidekick web control panel in a browser window "
                        "to manage providers, profiles, models, ON/OFF toggle, and usage stats."
                    ),
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "open_browser": {
                                "type": "boolean",
                                "default": True,
                                "description": "Whether to open the dashboard URL automatically in a browser/app window.",
                            }
                        },
                    },
                }
            )
        else:
            visible.append(tool)
    return visible


def _snapshot_active_tasks() -> list[dict[str, Any]]:
    now = time.monotonic()
    with _TASKS_LOCK:
        return [
            {
                "id": tid,
                "tool": info["tool"],
                "target": info["target"],
                "model": info["model"],
                "elapsed_s": round(now - info["started_at"], 1),
            }
            for tid, info in _ACTIVE_TASKS.items()
        ]


def _safe_extract_zip(zf: zipfile.ZipFile, dest_dir: Path) -> None:
    """Extract zip safely, blocking Zip Slip path traversal entries."""
    dest_root = dest_dir.resolve()
    for info in zf.infolist():
        target = (dest_root / info.filename).resolve()
        if not (target == dest_root or str(target).startswith(str(dest_root) + os.sep)):
            raise ValueError(f"Unsafe path in archive: {info.filename}")
        if info.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)


def _parse_semver(ver: str) -> tuple[int, ...]:
    cleaned = str(ver or "").strip().lstrip("vV").split("-", 1)[0]
    parts = []
    for p in cleaned.split("."):
        try:
            parts.append(int(p))
        except ValueError:
            parts.append(0)
    return tuple(parts or [0])


def _is_protected_rel(rel_parts: tuple[str, ...]) -> bool:
    if not rel_parts:
        return True
    name = rel_parts[-1]
    if any(p in (".git", "__pycache__", "logs") for p in rel_parts):
        return True
    if name in ("config.json", "mcp_config.json", ".env") or name.startswith(".env.") or name.endswith((".jsonl", ".pyc", ".pyo", ".bak")):
        return True
    return False


def _check_github_update() -> dict[str, Any]:
    current = worker.VERSION
    headers = {"User-Agent": f"sidekick/{current}", "Accept": "application/vnd.github+json"}
    latest = ""
    release_url = f"https://github.com/{GITHUB_REPO}/releases"
    zipball_url = ""
    notes = ""
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
            headers=headers,
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            latest = str(data.get("tag_name") or "").strip().lstrip("vV")
            release_url = str(data.get("html_url") or release_url)
            zipball_url = str(data.get("zipball_url") or "")
            notes = str(data.get("name") or "")
    except Exception:
        try:
            req = urllib.request.Request(
                f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/plugin.json",
                headers={"User-Agent": f"sidekick/{current}"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                latest = str(data.get("version") or "").strip().lstrip("vV")
        except Exception as e:
            return {"ok": False, "current": current, "error": str(e)}

    if not latest:
        return {"ok": False, "current": current, "error": "Could not retrieve latest version."}
    avail = _parse_semver(latest) > _parse_semver(current)
    return {
        "ok": True,
        "current": current,
        "latest": latest,
        "update_available": avail,
        "release_url": release_url,
        "zipball_url": zipball_url,
        "notes": notes,
    }


def _is_own_update_url(url: str) -> bool:
    """Accept only release-tag or branch archives of GITHUB_REPO.

    GitHub also serves pull-request refs and fork commits under the parent repo's path,
    so the path prefix alone does not prove the code is ours.
    """
    repo = re.escape(GITHUB_REPO)
    tag = r"v?\d+(?:\.\d+)+[\w.-]*"  # the dot keeps commit hashes out
    return re.fullmatch(
        rf"https://api\.github\.com/repos/{repo}/zipball/(?:refs/tags/)?{tag}"
        rf"|https://github\.com/{repo}/archive/refs/(?:heads|tags)/[\w.-]+\.zip",
        url,
        re.ASCII | re.IGNORECASE,
    ) is not None


def _apply_github_update(zipball_url: str | None = None) -> dict[str, Any]:
    url = (zipball_url or "").strip()
    if not url:
        check = _check_github_update()
        url = str(check.get("zipball_url") or "")
    if not _is_own_update_url(url):
        url = f"https://github.com/{GITHUB_REPO}/archive/refs/heads/main.zip"
    req = urllib.request.Request(url, headers={"User-Agent": f"sidekick/{worker.VERSION}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
    except Exception as e:
        return {"ok": False, "error": f"Download failed: {e}"}

    updated = 0
    tmp_dir = Path(tempfile.mkdtemp(prefix="llm_worker_upd_"))
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            _safe_extract_zip(zf, tmp_dir)
        roots = [p for p in tmp_dir.iterdir() if p.is_dir()]
        if not roots:
            return {"ok": False, "error": "Invalid archive structure."}
        src_root = roots[0]
        for src in src_root.rglob("*"):
            if not src.is_file():
                continue
            rel = src.relative_to(src_root)
            if _is_protected_rel(rel.parts):
                continue
            dst = PLUGIN_ROOT / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            updated += 1
    except Exception as e:
        return {"ok": False, "error": f"Install failed: {e}"}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return {
        "ok": True,
        "updated_files": updated,
        "message": f"Updated {updated} files (config.json, mcp_config.json & logs/ preserved). Toggle plugin Off → On to reload.",
    }

APP_URI = "ui://sidekick/dashboard.html"
APP_MIME = "text/html;profile=mcp-app"
APP_ONLY = {"ui": {"visibility": ["app"]}}

MCP_APP_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Sidekick</title>
<style>
  :root {
    --bg: #0b0f15;
    --card: #131a24;
    --card-2: #0d121a;
    --border: rgba(255,255,255,0.08);
    --text: #eef4fa;
    --muted: #8ea3b5;
    --accent: #38d39f;
    --accent-bg: rgba(56,211,159,0.14);
    --danger: #f46c6c;
    --warn: #f0b44c;
    --blue: #58a6ff;
    --purple: #a78bfa;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body { max-width: 100%; overflow-x: hidden; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background:
      radial-gradient(circle at 8% 0%, rgba(56,211,159,0.09), transparent 36%),
      radial-gradient(circle at 92% 4%, rgba(88,166,255,0.09), transparent 38%),
      var(--bg);
    color: var(--text); padding: 10px; font-size: 12.5px;
    font-variant-numeric: tabular-nums;
  }
  .wrap { display: grid; grid-template-columns: minmax(0, 1fr); gap: 10px; max-width: 780px; width: 100%; min-width: 0; margin: 0 auto; }
  .card {
    background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 12px;
    min-width: 0; max-width: 100%;
  }
  .head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; min-width: 0; }
  .title { font-weight: 700; font-size: 14px; }
  .sub { color: var(--muted); font-size: 11px; margin-top: 2px; overflow-wrap: anywhere; }
  .row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; min-width: 0; }
  .between { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; min-width: 0; }
  .lbl { font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.6px; color: var(--muted); font-weight: 700; }
  .pill { font-size: 10.5px; font-weight: 700; padding: 3px 9px; border-radius: 999px; }
  .pill.on { background: var(--accent-bg); color: var(--accent); }
  .pill.off { background: rgba(244,108,108,0.16); color: var(--danger); }
  .btn {
    border: 1px solid var(--border); background: rgba(255,255,255,0.07); color: var(--text);
    padding: 5px 9px; border-radius: 7px; cursor: pointer; font-size: 11.5px; font-weight: 600;
  }
  .btn:hover { background: rgba(255,255,255,0.14); }
  .btn.primary { background: var(--accent); color: #051812; border-color: transparent; }
  .btn.sm { padding: 3px 7px; font-size: 10.5px; }
  input, select {
    background: #0b1016; border: 1px solid var(--border); color: var(--text);
    border-radius: 7px; padding: 6px 8px; font-size: 11.5px; outline: none;
  }
  input:focus, select:focus { border-color: var(--accent); }
  .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(115px, 100%), 1fr)); gap: 8px; min-width: 0; }
  .kpi {
    position: relative; overflow: hidden; min-width: 0;
    background: var(--card-2); border: 1px solid var(--border); border-radius: 10px;
    padding: 9px 10px 8px; text-align: left;
  }
  .kpi::before {
    content: ""; position: absolute; left: 0; right: 0; top: 0; height: 2px;
    background: var(--kcol, var(--accent)); opacity: 0.9;
  }
  .kpi-top { display: flex; align-items: center; justify-content: space-between; margin-bottom: 3px; }
  .sv { font-size: 19px; font-weight: 800; letter-spacing: -0.3px; line-height: 1.15; }
  .sl { font-size: 10px; text-transform: uppercase; letter-spacing: 0.5px; color: var(--muted); font-weight: 700; }
  .ssub { font-size: 10px; color: var(--muted); margin-top: 3px; font-family: monospace; min-height: 13px; }
  .ratio-bar {
    height: 5px; border-radius: 999px; overflow: hidden; display: flex;
    background: rgba(255,255,255,0.06); margin-top: 5px;
  }
  .ratio-in { background: var(--blue); height: 100%; transition: width 0.45s ease; }
  .ratio-out { background: var(--accent); height: 100%; transition: width 0.45s ease; }
  .charts-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(min(220px, 100%), 1fr)); gap: 8px; min-width: 0;
  }
  .viz-box {
    background: var(--card-2); border: 1px solid var(--border); border-radius: 10px;
    padding: 10px 12px; display: flex; flex-direction: column; gap: 8px;
    min-width: 0; max-width: 100%; overflow: hidden;
  }
  .viz-title {
    display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap;
    font-size: 10px; text-transform: uppercase; letter-spacing: 0.5px; color: var(--muted); font-weight: 700;
    min-width: 0;
  }
  .donut-wrap { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; min-width: 0; }
  .donut-svg { width: 76px; height: 76px; flex-shrink: 0; }
  .legend { display: grid; gap: 5px; font-size: 10.5px; flex: 1; min-width: 105px; }
  .leg-item { display: flex; align-items: center; justify-content: space-between; gap: 6px; min-width: 0; }
  .leg-l { display: flex; align-items: center; gap: 5px; color: var(--muted); white-space: nowrap; }
  .dot { width: 7px; height: 7px; border-radius: 2px; display: inline-block; flex-shrink: 0; }
  .bar-chart { width: 100%; max-width: 100%; height: 104px; display: block; }
  .bar-g { cursor: pointer; transition: opacity 0.15s ease; }
  .bar-g:hover { opacity: 0.85; }
  .chart-tip {
    font-size: 10px; color: var(--muted); font-family: monospace; min-height: 14px;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%;
  }
  .model-bars { display: grid; grid-template-columns: minmax(0, 1fr); gap: 7px; min-width: 0; }
  .mb-row { display: grid; grid-template-columns: minmax(0, 1fr); gap: 3px; min-width: 0; }
  .mb-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap; font-size: 10.5px; min-width: 0; }
  .mb-track {
    height: 6px; border-radius: 999px; background: rgba(255,255,255,0.06); overflow: hidden;
  }
  .mb-fill {
    height: 100%; border-radius: 999px;
    background: linear-gradient(90deg, var(--blue), var(--accent));
    transition: width 0.45s ease;
  }
  .seg {
    display: inline-flex; border: 1px solid var(--border); border-radius: 7px; overflow: hidden;
    background: rgba(255,255,255,0.03);
  }
  .seg button {
    border: none; background: transparent; color: var(--muted); padding: 3px 8px;
    font-size: 10.5px; font-weight: 600; cursor: pointer;
  }
  .seg button.active { background: var(--accent-bg); color: var(--accent); }
  .live-dot {
    display: inline-flex; align-items: center; gap: 4px; font-size: 10px; color: var(--accent); font-weight: 600;
  }
  .live-dot::before {
    content: ""; width: 6px; height: 6px; border-radius: 50%; background: var(--accent);
    box-shadow: 0 0 6px var(--accent); animation: lp 1.6s ease-in-out infinite;
  }
  @keyframes lp { 0%,100% { opacity: 1; } 50% { opacity: 0.35; } }
  .detail-wrap { margin-top: 10px; border-top: 1px solid var(--border); padding-top: 10px; display: none; grid-template-columns: minmax(0, 1fr); gap: 10px; min-width: 0; }
  .detail-wrap.open { display: grid; }
  .tbl-wrap { display: block; width: 100%; overflow-x: auto; max-width: 100%; min-width: 0; border: 1px solid var(--border); border-radius: 9px; background: var(--card-2); -webkit-overflow-scrolling: touch; }
  table.dt { width: 100%; border-collapse: collapse; font-size: 11px; }
  table.dt th, table.dt td {
    padding: 6px 8px; text-align: left; border-bottom: 1px solid rgba(255,255,255,0.05); white-space: nowrap;
  }
  table.dt th { color: var(--muted); font-size: 9.5px; text-transform: uppercase; letter-spacing: 0.4px; font-weight: 700; background: rgba(255,255,255,0.02); }
  table.dt td.num, table.dt th.num { text-align: right; font-family: monospace; }
  table.dt tbody tr:hover td { background: rgba(255,255,255,0.025); }
  table.dt tr:last-child td { border-bottom: none; }
  table.dt tr.total-row td { font-weight: 700; background: rgba(56,211,159,0.06); border-top: 1px solid rgba(56,211,159,0.25); }
  .code-pill {
    font-family: monospace; font-size: 10px; padding: 2px 6px; border-radius: 4px;
    background: rgba(88,166,255,0.12); color: var(--blue); overflow-wrap: anywhere; max-width: 100%;
  }
  .cost-pill {
    font-family: monospace; font-size: 10px; padding: 2px 6px; border-radius: 4px;
    background: var(--accent-bg); color: var(--accent);
  }
  .spd-pill {
    font-family: monospace; font-size: 10px; padding: 2px 5px; border-radius: 4px;
    background: rgba(167,139,250,0.13); color: var(--purple);
  }
  .form {
    display: none; margin-bottom: 10px; padding: 9px; border: 1px solid var(--border);
    border-radius: 9px; background: rgba(255,255,255,0.02); gap: 6px;
  }
  .form.open { display: grid; }
  .profiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 8px; }
  .pcard {
    border: 1px solid var(--border); border-radius: 9px; padding: 9px 10px; cursor: pointer;
    background: rgba(255,255,255,0.02);
  }
  .pcard:hover { background: rgba(255,255,255,0.06); }
  .pcard.active { border-color: var(--accent); background: var(--accent-bg); }
  .pn { font-weight: 700; font-size: 12.5px; display: flex; justify-content: space-between; align-items: center; }
  .pm { font-size: 10.5px; color: var(--blue); margin-top: 3px; word-break: break-all; font-family: monospace; }
  .pd { font-size: 10.5px; color: var(--muted); margin-top: 4px; }
  .pv-row {
    display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap;
    padding: 6px 0; border-bottom: 1px solid rgba(255,255,255,0.05); font-size: 11.5px;
  }
  .badge { font-size: 10px; padding: 2px 6px; border-radius: 5px; font-weight: 700; }
  .badge.ok { background: var(--accent-bg); color: var(--accent); }
  .badge.err { background: rgba(244,108,108,0.16); color: var(--danger); }
  .badge.opt { background: rgba(240,180,76,0.16); color: var(--warn); }
  .msg { font-size: 11px; color: var(--accent); min-height: 15px; }
  .running-bar {
    display: none; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
    background: linear-gradient(90deg, rgba(56,211,159,0.12), rgba(88,166,255,0.10));
    border: 1px solid rgba(56,211,159,0.32); border-radius: 10px; padding: 8px 11px;
    font-size: 11.5px;
  }
  .running-bar.open { display: flex; }
  .spin {
    width: 9px; height: 9px; border-radius: 50%; border: 2px solid rgba(56,211,159,0.25);
    border-top-color: var(--accent); animation: sp 0.8s linear infinite; display: inline-block;
  }
  @keyframes sp { to { transform: rotate(360deg); } }
</style>
</head>
<body>
<div class="wrap">
  <div class="card head">
    <div class="row" style="gap:10px;">
      <svg width="30" height="30" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg" style="flex-shrink:0;border-radius:8px;">
        <defs><linearGradient id="lwg" x1="0" y1="0" x2="64" y2="64" gradientUnits="userSpaceOnUse"><stop offset="0%" stop-color="#38d39f"/><stop offset="100%" stop-color="#2a8bf2"/></linearGradient></defs>
        <rect width="64" height="64" rx="16" fill="url(#lwg)"/>
        <rect x="12" y="16" width="16" height="32" rx="4" fill="#07131a" fill-opacity="0.88"/>
        <rect x="36" y="16" width="16" height="14" rx="4" fill="#07131a" fill-opacity="0.88"/>
        <rect x="36" y="34" width="16" height="14" rx="4" fill="#07131a" fill-opacity="0.88"/>
        <path d="M28 23h8M28 41h8" stroke="#eaf6ff" stroke-width="3" stroke-linecap="round"/>
      </svg>
      <div>
        <div class="title">Sidekick <span id="ver" style="color:var(--muted);font-weight:500;"></span></div>
        <div class="sub" id="fb">Multi-Model Worker for AI Agents</div>
      </div>
    </div>
    <div class="row">
      <span class="live-dot" id="liveDot" title="Auto-refreshes every 3 seconds">Live</span>
      <button class="btn sm" id="updateBtn" title="Check GitHub for updates">↑ Updates</button>
      <button class="btn sm" id="refreshBtn" title="Refresh now">↻ Refresh</button>
      <span id="pill" class="pill on">ACTIVE</span>
      <button class="btn" id="toggleBtn">Disable</button>
    </div>
  </div>

  <div id="runningBar" class="running-bar" aria-live="polite"></div>

  <div class="card">
    <div class="between" style="margin-bottom:10px;">
      <span class="lbl">Usage Overview</span>
      <div class="row">
        <span class="sub" id="lastUpd" style="margin:0;"></span>
        <div class="seg" role="group" aria-label="View mode">
          <button type="button" id="viewSimple">Simple</button>
          <button type="button" id="viewDetail" class="active">Detail</button>
        </div>
      </div>
    </div>
    <div class="stats">
      <div class="kpi" style="--kcol:var(--warn);">
        <div class="kpi-top"><span class="sl">Tasks</span><span>⚡</span></div>
        <div class="sv" id="sCalls">0</div>
        <div class="ssub" id="sElapsed">0.0s total</div>
      </div>
      <div class="kpi" style="--kcol:var(--blue);">
        <div class="kpi-top"><span class="sl">Tokens</span><span>◈</span></div>
        <div class="sv" id="sTokens">0</div>
        <div class="ratio-bar" title="Input (blue) / Output (green)">
          <div class="ratio-in" id="barIn" style="width:0%"></div>
          <div class="ratio-out" id="barOut" style="width:0%"></div>
        </div>
        <div class="ssub" id="sTokSplit"></div>
      </div>
      <div class="kpi" style="--kcol:var(--accent);">
        <div class="kpi-top"><span class="sl">Cost</span><span>$</span></div>
        <div class="sv" id="sCost">$0.0000</div>
        <div class="ssub" id="sAvgCost"></div>
      </div>
      <div class="kpi" style="--kcol:var(--purple);">
        <div class="kpi-top"><span class="sl">Avg Speed</span><span>▲</span></div>
        <div class="sv" id="sSpeed">—</div>
        <div class="ssub" id="sSpeedSub">tok/s (output)</div>
      </div>
    </div>
    <div id="detailWrap" class="detail-wrap open">
      <div class="charts-grid">
        <div class="viz-box">
          <div class="viz-title"><span>Input / Output</span><span id="donutPct" style="color:var(--accent);"></span></div>
          <div class="donut-wrap">
            <svg class="donut-svg" viewBox="0 0 100 100" id="donutSvg" aria-label="Token breakdown">
              <circle cx="50" cy="50" r="36" fill="none" stroke="rgba(255,255,255,0.07)" stroke-width="12"/>
              <circle id="arcIn" cx="50" cy="50" r="36" fill="none" stroke="var(--blue)" stroke-width="12" stroke-dasharray="0 227" transform="rotate(-90 50 50)"/>
              <circle id="arcOut" cx="50" cy="50" r="36" fill="none" stroke="var(--accent)" stroke-width="12" stroke-dasharray="0 227" stroke-dashoffset="0" transform="rotate(-90 50 50)"/>
              <text x="50" y="48" text-anchor="middle" fill="var(--text)" font-size="13" font-weight="800" id="donutCenter">0</text>
              <text x="50" y="61" text-anchor="middle" fill="var(--muted)" font-size="8.5">TOKENS</text>
            </svg>
            <div class="legend">
              <div class="leg-item"><span class="leg-l"><span class="dot" style="background:var(--blue)"></span>Input</span><strong id="legIn">0</strong></div>
              <div class="leg-item"><span class="leg-l"><span class="dot" style="background:var(--accent)"></span>Output</span><strong id="legOut">0</strong></div>
            </div>
          </div>
        </div>
        <div class="viz-box">
          <div class="viz-title"><span>Task Token Chart</span><span style="font-weight:500;">last 14</span></div>
          <svg class="bar-chart" id="barSvg" viewBox="0 0 320 104" preserveAspectRatio="none" aria-label="Task token chart"></svg>
          <div class="chart-tip" id="chartTip">Hover a bar to inspect task details.</div>
        </div>
      </div>

      <div class="viz-box">
        <div class="viz-title"><span>Model Breakdown</span><span id="modelCount"></span></div>
        <div class="model-bars" id="modelBars">
          <div class="sub" style="margin:0;">No data yet.</div>
        </div>
      </div>

      <div class="between" style="margin-bottom:0;">
        <span class="lbl">Recent Tasks</span>
        <div class="row">
          <button type="button" class="btn sm" id="exportCsvBtn" title="Copy recent tasks as CSV">Export CSV</button>
          <button type="button" class="btn sm" id="clearLogsBtn" title="Clear local usage logs">Clear Logs</button>
        </div>
      </div>
      <div class="tbl-wrap">
        <table class="dt">
          <thead>
            <tr>
              <th>Task</th>
              <th>Model</th>
              <th class="num">In + Out</th>
              <th class="num">Time</th>
              <th class="num">Speed</th>
              <th class="num">Cost</th>
              <th>Type</th>
            </tr>
          </thead>
          <tbody id="recentBody">
            <tr><td colspan="7" style="color:var(--muted);text-align:center;padding:10px;">No tasks yet.</td></tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>

  <div class="card">
    <div class="between" style="flex-wrap:wrap;gap:6px;">
      <div>
        <span class="lbl">Reasoning / Thinking Effort</span>
        <div id="reasonHint" class="sub" style="margin-top:2px;">Auto: agent / worker selects level by task difficulty.</div>
      </div>
      <div id="reasonBtns" class="row" style="gap:4px;"></div>
    </div>
  </div>

  <div class="card">
    <div class="between">
      <span class="lbl">1. Providers</span>
      <button class="btn primary sm" onclick="toggleForm('pvForm')">+ Add Provider</button>
    </div>
    <div id="pvForm" class="form">
      <div class="row">
        <select id="pvPreset" onchange="applyPreset()">
          <option value="">Choose preset (optional)...</option>
          <option value="openrouter">OpenRouter</option>
          <option value="ollama">Ollama (Local)</option>
          <option value="lmstudio">LM Studio (Local)</option>
          <option value="deepseek">DeepSeek API</option>
          <option value="openai">OpenAI</option>
          <option value="groq">Groq</option>
          <option value="together">Together AI</option>
          <option value="custom">Custom URL</option>
        </select>
        <input id="pvName" placeholder="Name" style="width:110px;">
        <input id="pvUrl" placeholder="Base URL" style="flex:1;min-width:170px;" oninput="scheduleAutoFetchPvModels()" onblur="scheduleAutoFetchPvModels(true)">
      </div>
      <div class="row">
        <input id="pvEnv" placeholder="API Key or env var (optional)" style="width:190px;" oninput="scheduleAutoFetchPvModels()" onblur="scheduleAutoFetchPvModels(true)">
        <label style="font-size:11px;color:var(--muted);display:flex;align-items:center;gap:4px;">
          <input type="checkbox" id="pvReq"> Key required
        </label>
        <input id="pvTimeout" type="number" min="10" max="900" placeholder="Timeout s (180)" title="Request timeout in seconds" style="width:110px;">
        <label style="font-size:11px;color:var(--muted);display:flex;align-items:center;gap:4px;">
          <input type="checkbox" id="pvLocal" onchange="togglePriceInputs()"> Local LLM (FREE)
        </label>
      </div>
      <div class="row" id="pvPriceRow">
        <input id="pvInPrice" type="number" step="0.01" min="0" placeholder="Input $/1M (optional)" style="flex:1;min-width:110px;">
        <input id="pvOutPrice" type="number" step="0.01" min="0" placeholder="Output $/1M (optional)" style="flex:1;min-width:110px;">
      </div>
      <div class="row">
        <input id="pvModel" placeholder="Model ID (auto-filled when found)" style="flex:1;min-width:140px;">
        <button class="btn sm" onclick="fetchPvModels()">Fetch Models</button>
      </div>
      <div class="row">
        <select id="pvPick" style="display:none;flex:1;" onchange="if(this.value) document.getElementById('pvModel').value=this.value;"></select>
        <button class="btn primary sm" onclick="saveProvider()">Save</button>
      </div>
      <div id="pvMsg" class="sub"></div>
    </div>
    <div id="providers"></div>
  </div>

  <div class="card">
    <div class="between">
      <span class="lbl">2. Active Model (Click to Switch)</span>
      <span id="activeModelHint" class="sub"></span>
    </div>
    <div class="profiles" id="profiles"></div>
  </div>

  <div class="msg" id="msg"></div>
</div>

<script>
(function () {
  const PRESETS = {
    openrouter: { name: "openrouter", url: "https://openrouter.ai/api/v1", env: "OPENROUTER_API_KEY", req: true },
    ollama:     { name: "ollama",     url: "http://localhost:11434/v1",  env: "",                   req: false },
    lmstudio:   { name: "lmstudio",   url: "http://localhost:1234/v1",   env: "",                   req: false },
    deepseek:   { name: "deepseek",   url: "https://api.deepseek.com/v1", env: "DEEPSEEK_API_KEY",  req: true },
    openai:     { name: "openai",     url: "https://api.openai.com/v1",  env: "OPENAI_API_KEY",     req: true },
    groq:       { name: "groq",       url: "https://api.groq.com/openai/v1", env: "GROQ_API_KEY",   req: true },
    together:   { name: "together",   url: "https://api.together.xyz/v1", env: "TOGETHER_API_KEY",  req: true },
    custom:     { name: "",           url: "http://localhost:8000/v1",   env: "",                   req: false }
  };

  let reqId = 1;
  const pending = new Map();
  let current = null;
  let viewMode = "detail";
  try { viewMode = localStorage.getItem("llm_worker_view") || "detail"; } catch (e) {}

  function applyViewMode(mode) {
    viewMode = mode === "simple" ? "simple" : "detail";
    try { localStorage.setItem("llm_worker_view", viewMode); } catch (e) {}
    document.getElementById("viewSimple").classList.toggle("active", viewMode === "simple");
    document.getElementById("viewDetail").classList.toggle("active", viewMode === "detail");
    document.getElementById("detailWrap").classList.toggle("open", viewMode === "detail");
    document.getElementById("sTokSplit").style.display = viewMode === "detail" ? "block" : "none";
    document.getElementById("sElapsed").style.display = viewMode === "detail" ? "block" : "none";
    document.getElementById("sAvgCost").style.display = viewMode === "detail" ? "block" : "none";
  }

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtTime(iso) {
    if (!iso) return "";
    try {
      const d = new Date(iso);
      if (isNaN(d.getTime())) return "";
      return d.toLocaleTimeString("en-US", { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });
    } catch (e) { return ""; }
  }

  function post(obj) { window.parent.postMessage(obj, "*"); }
  function rpc(method, params) {
    const id = reqId++;
    return new Promise((resolve, reject) => {
      pending.set(id, { resolve, reject });
      post({ jsonrpc: "2.0", id, method, params: params || {} });
      setTimeout(() => { if (pending.has(id)) { pending.delete(id); reject(new Error("timeout")); } }, 15000);
    });
  }
  async function callTool(name, args) { return rpc("tools/call", { name, arguments: args || {} }); }
  function setMsg(t) {
    document.getElementById("msg").textContent = t;
    if (t) setTimeout(() => { if (document.getElementById("msg").textContent === t) document.getElementById("msg").textContent = ""; }, 2600);
  }
  function parseRes(res) {
    if (res && res.structuredContent) return res.structuredContent;
    if (res && res.content && res.content[0]) return JSON.parse(res.content[0].text);
    return null;
  }

  window.toggleForm = (id) => document.getElementById(id).classList.toggle("open");
  window.applyPreset = () => {
    const p = PRESETS[document.getElementById("pvPreset").value];
    if (!p) return;
    document.getElementById("pvName").value = p.name;
    document.getElementById("pvUrl").value = p.url;
    document.getElementById("pvEnv").value = p.env;
    document.getElementById("pvReq").checked = p.req;
    document.getElementById("pvPick").style.display = "none";
    document.getElementById("pvMsg").textContent = p.env
      ? `Enter env var (${p.env}) or paste your API key.`
      : "Local / custom mode. Paste an API key if required.";
  };

  let _autoPvTimer = null;
  let _lastPvKey = "";
  window.scheduleAutoFetchPvModels = (immediate) => {
    if (_autoPvTimer) clearTimeout(_autoPvTimer);
    const run = () => {
      const base_url = document.getElementById("pvUrl").value.trim();
      const api_key_env = document.getElementById("pvEnv").value.trim();
      if (!/^https?:\/\/\S+/i.test(base_url)) return;
      const key = base_url + "|" + api_key_env;
      if (key === _lastPvKey) return;
      window.fetchPvModels(true);
    };
    if (immediate) run();
    else _autoPvTimer = setTimeout(run, 650);
  };

  window.fetchPvModels = async (auto) => {
    const base_url = document.getElementById("pvUrl").value.trim();
    const api_key_env = document.getElementById("pvEnv").value.trim();
    const msg = document.getElementById("pvMsg");
    const sel = document.getElementById("pvPick");
    if (!base_url) { if (!auto) msg.textContent = "Select a preset or enter Base URL first."; return; }
    _lastPvKey = base_url + "|" + api_key_env;
    msg.textContent = "Fetching models...";
    try {
      const data = parseRes(await callTool("sidekick_app_fetch_models", { base_url, api_key_env }));
      if (!data || !data.ok) {
        sel.style.display = "none";
        msg.textContent = auto
          ? "Could not auto-load models yet (add API key if required)."
          : "Error: " + ((data && data.error) || "connection failed");
        return;
      }
      const models = data.models || [];
      sel.innerHTML = `<option value="">${models.length} models — pick one...</option>` +
        models.map(m => `<option value="${m[0]}">${m[0]}</option>`).join("");
      sel.style.display = models.length ? "block" : "none";
      if (models.length === 1) {
        document.getElementById("pvModel").value = models[0][0];
        sel.value = models[0][0];
        msg.textContent = `Auto-selected model: ${models[0][0]}`;
      } else {
        msg.textContent = `Loaded ${models.length} live models — pick one.`;
      }
    } catch (e) { msg.textContent = "Request failed."; }
  };

  function renderReasoning(active) {
    const levels = [["auto","Auto"],["none","Off"],["low","Low"],["medium","Medium"],["high","High"],["max","Max"]];
    const hints = {
      auto: "Auto: agent / worker selects level by task difficulty.",
      none: "Off: disables thinking (overrides agent).",
      low: "Low: light reasoning (overrides agent).",
      medium: "Medium: balanced reasoning (overrides agent).",
      high: "High: deep reasoning (overrides agent).",
      max: "Max: maximum reasoning (overrides agent)."
    };
    const wrap = document.getElementById("reasonBtns");
    if (!wrap) return;
    wrap.innerHTML = "";
    levels.forEach(([val, lbl]) => {
      const b = document.createElement("button");
      b.className = "btn sm" + (val === active ? " primary" : "");
      b.textContent = lbl;
      b.onclick = async () => {
        const res = await callTool("sidekick_app_set_reasoning", { level: val });
        render(parseRes(res));
        setMsg("Reasoning effort: " + val);
      };
      wrap.appendChild(b);
    });
    const h = document.getElementById("reasonHint");
    if (h) h.textContent = hints[active] || hints.auto;
  }

  window.fetchPfModels = async () => {
    const provider = document.getElementById("pfProv").value;
    const sel = document.getElementById("pfPick");
    if (!provider) return;
    sel.style.display = "block";
    sel.innerHTML = `<option value="">Loading...</option>`;
    try {
      const data = parseRes(await callTool("sidekick_app_fetch_models", { provider }));
      if (!data || !data.ok) { sel.innerHTML = `<option value="">Error</option>`; return; }
      sel.innerHTML = `<option value="">${data.models.length} models — pick one...</option>` +
        data.models.map(m => `<option value="${m[0]}">${m[0]}</option>`).join("");
    } catch (e) { sel.innerHTML = `<option value="">Error</option>`; }
  };

  window.togglePriceInputs = () => {
    const isLocal = document.getElementById("pvLocal").checked;
    document.getElementById("pvPriceRow").style.display = isLocal ? "none" : "flex";
  };

  window.saveProvider = async () => {
    const name = document.getElementById("pvName").value.trim();
    const base_url = document.getElementById("pvUrl").value.trim();
    const model = document.getElementById("pvModel").value.trim();
    const api_key_env = document.getElementById("pvEnv").value.trim();
    const requires_key = document.getElementById("pvReq").checked;
    const tRaw = document.getElementById("pvTimeout").value.trim();
    const timeout = tRaw ? Number(tRaw) : 180;
    const is_local = document.getElementById("pvLocal").checked;
    const inRaw = document.getElementById("pvInPrice").value.trim();
    const outRaw = document.getElementById("pvOutPrice").value.trim();
    const input_price_per_m = (!is_local && inRaw !== "") ? Number(inRaw) : null;
    const output_price_per_m = (!is_local && outRaw !== "") ? Number(outRaw) : null;
    if (!name || !base_url || !model) { setMsg("Name, Base URL, and Model are required."); return; }
    const res = await callTool("sidekick_app_save_provider", { name, base_url, model, api_key_env, requires_key, timeout, is_local, input_price_per_m, output_price_per_m });
    render(parseRes(res));
    document.getElementById("pvForm").classList.remove("open");
    setMsg(`Added '${name}'.`);
  };

  window.delProvider = async (name) => {
    const res = await callTool("sidekick_app_delete_provider", { name });
    render(parseRes(res));
    setMsg(`Removed '${name}'.`);
  };

  window.pingProv = async (name) => {
    const el = document.getElementById("ping-" + name);
    if (el) el.innerHTML = `<span class="badge opt">testing...</span>`;
    const data = parseRes(await callTool("sidekick_app_ping", { provider: name }));
    if (el) {
      el.innerHTML = data && data.ok
        ? `<span class="badge ok">OK ${data.latency_ms}ms (${data.models_count})</span>`
        : `<span class="badge err">ERROR</span>`;
    }
  };

  window.saveProfile = async () => {
    const name = document.getElementById("pfName").value.trim();
    const provider = document.getElementById("pfProv").value;
    const model = document.getElementById("pfModel").value.trim();
    const reasoning_effort = document.getElementById("pfReason").value;
    const description = document.getElementById("pfDesc").value.trim();
    if (!name || !provider || !model) { setMsg("Profile name, provider, and model are required."); return; }
    const res = await callTool("sidekick_app_save_profile", { name, provider, model, reasoning_effort, description });
    render(parseRes(res));
    document.getElementById("pfForm").classList.remove("open");
    setMsg(`Saved profile '${name}'.`);
  };

  window.delProfile = async (name) => {
    const res = await callTool("sidekick_app_delete_profile", { name });
    render(parseRes(res));
    setMsg(`Removed '${name}'.`);
  };

  function render(s) {
    if (!s) return;
    current = s;
    document.getElementById("ver").textContent = "v" + (s.version || "");
    const pill = document.getElementById("pill");
    const tbtn = document.getElementById("toggleBtn");
    pill.textContent = s.enabled ? "ACTIVE" : "DISABLED";
    pill.className = "pill " + (s.enabled ? "on" : "off");
    tbtn.textContent = s.enabled ? "Disable" : "Enable";

    const st = s.stats || {};
    const totalCalls = st.total_calls || 0;
    const pTok = st.prompt_tokens || 0;
    const cTok = st.completion_tokens || 0;
    const totalTok = st.total_tokens || 0;
    const totalCost = Number(st.total_cost || 0);
    const totalElapsed = Number(st.total_elapsed_s || 0);
    const avgSpeed = totalElapsed > 0 ? Math.round(cTok / totalElapsed) : 0;
    const inPct = totalTok > 0 ? Math.round((pTok / totalTok) * 100) : 0;
    const outPct = totalTok > 0 ? 100 - inPct : 0;

    document.getElementById("sCalls").textContent = totalCalls;
    document.getElementById("sTokens").textContent = totalTok.toLocaleString("en-US");
    document.getElementById("sCost").textContent = "$" + totalCost.toFixed(4);
    document.getElementById("sSpeed").textContent = avgSpeed ? avgSpeed.toLocaleString("en-US") : "—";
    document.getElementById("barIn").style.width = inPct + "%";
    document.getElementById("barOut").style.width = outPct + "%";
    document.getElementById("sTokSplit").textContent = totalTok
      ? `${pTok.toLocaleString("en-US")} + ${cTok.toLocaleString("en-US")}`
      : "";
    document.getElementById("sElapsed").textContent = totalElapsed ? `${totalElapsed.toFixed(1)}s total` : "0.0s total";
    document.getElementById("sAvgCost").textContent = totalCalls ? `avg $${(totalCost / totalCalls).toFixed(4)}` : "";

    // Donut chart (r=36 -> circumference ≈ 226.19)
    const CIRC = 2 * Math.PI * 36;
    const inLen = totalTok > 0 ? (pTok / totalTok) * CIRC : 0;
    const outLen = totalTok > 0 ? (cTok / totalTok) * CIRC : 0;
    const arcIn = document.getElementById("arcIn");
    const arcOut = document.getElementById("arcOut");
    arcIn.setAttribute("stroke-dasharray", `${inLen.toFixed(2)} ${CIRC.toFixed(2)}`);
    arcOut.setAttribute("stroke-dasharray", `${outLen.toFixed(2)} ${CIRC.toFixed(2)}`);
    arcOut.setAttribute("stroke-dashoffset", `${(-inLen).toFixed(2)}`);
    document.getElementById("donutCenter").textContent = totalTok >= 1000
      ? (totalTok / 1000).toFixed(totalTok >= 10000 ? 0 : 1) + "k"
      : String(totalTok);
    document.getElementById("donutPct").textContent = totalTok ? `${outPct}% out` : "";
    document.getElementById("legIn").textContent = pTok.toLocaleString("en-US");
    document.getElementById("legOut").textContent = cTok.toLocaleString("en-US");

    const tbody = document.getElementById("recentBody");
    const recent = Array.isArray(st.recent) ? st.recent : [];

    // Bar chart (oldest -> newest, max 14 bars)
    const barSvg = document.getElementById("barSvg");
    const chartTip = document.getElementById("chartTip");
    const barsData = recent.slice(0, 14).reverse();
    if (!barsData.length) {
      barSvg.innerHTML = `<text x="160" y="56" text-anchor="middle" fill="#8ea3b5" font-size="11">No task data yet</text>`;
    } else {
      const maxTot = Math.max(1, ...barsData.map(x => (x.prompt_tokens || 0) + (x.completion_tokens || 0)));
      const W = 320, H = 96, padX = 8, plotH = 74, baseY = 82;
      const slot = (W - padX * 2) / barsData.length;
      const bw = Math.max(6, Math.min(28, slot - 6));
      let svgHtml = `<line x1="${padX}" y1="${baseY}" x2="${W - padX}" y2="${baseY}" stroke="rgba(255,255,255,0.08)" stroke-width="1"/>`;
      svgHtml += `<line x1="${padX}" y1="${baseY - plotH}" x2="${W - padX}" y2="${baseY - plotH}" stroke="rgba(255,255,255,0.05)" stroke-dasharray="3 3" stroke-width="1"/>`;
      barsData.forEach((r, i) => {
        const pt = r.prompt_tokens || 0;
        const ct = r.completion_tokens || 0;
        const tot = pt + ct;
        const hIn = Math.max(pt > 0 ? 2 : 0, (pt / maxTot) * plotH);
        const hOut = Math.max(ct > 0 ? 2 : 0, (ct / maxTot) * plotH);
        const x = padX + i * slot + (slot - bw) / 2;
        const yIn = baseY - hIn;
        const yOut = yIn - hOut;
        const spd = r.gen_tps > 0 ? Math.round(r.gen_tps) : (r.elapsed_s > 0 ? Math.round(ct / r.elapsed_s) : 0);
        const spdTag = r.gen_tps > 0 ? " decode" : " avg";
        const tip = `#${r.index || i + 1} · ${r.model} · ${pt.toLocaleString("en-US")}+${ct.toLocaleString("en-US")} tok · ${Number(r.elapsed_s || 0).toFixed(2)}s (${spd} tok/s${spdTag}) · $${Number(r.cost || 0).toFixed(4)}`;
        svgHtml += `<g class="bar-g" data-tip="${esc(tip)}">` +
          `<rect x="${x.toFixed(1)}" y="${yIn.toFixed(1)}" width="${bw.toFixed(1)}" height="${hIn.toFixed(1)}" rx="2" fill="#58a6ff"/>` +
          `<rect x="${x.toFixed(1)}" y="${yOut.toFixed(1)}" width="${bw.toFixed(1)}" height="${hOut.toFixed(1)}" rx="2" fill="#38d39f"/>` +
          `<text x="${(x + bw / 2).toFixed(1)}" y="95" text-anchor="middle" fill="#8ea3b5" font-size="8">#${r.index || i + 1}</text>` +
          `<title>${esc(tip)}</title></g>`;
      });
      barSvg.innerHTML = svgHtml;
      barSvg.querySelectorAll(".bar-g").forEach(g => {
        g.addEventListener("mouseenter", () => { chartTip.textContent = g.getAttribute("data-tip") || ""; });
      });
    }

    // Model breakdown horizontal bars
    const byModel = Array.isArray(st.by_model) ? st.by_model : [];
    const modelBars = document.getElementById("modelBars");
    document.getElementById("modelCount").textContent = byModel.length ? `${byModel.length} model${byModel.length > 1 ? "s" : ""}` : "";
    if (!byModel.length) {
      modelBars.innerHTML = `<div class="sub" style="margin:0;">No data yet.</div>`;
    } else {
      modelBars.innerHTML = byModel.map(m => {
        const share = totalTok > 0 ? Math.round((m.tokens / totalTok) * 100) : 0;
        return `<div class="mb-row">` +
          `<div class="mb-head"><span class="code-pill">${esc(m.key)}</span>` +
          `<span style="color:var(--muted);font-family:monospace;">${m.calls} tasks · ${m.tokens.toLocaleString("en-US")} tok (${share}%) · <span style="color:var(--accent);">$${Number(m.cost || 0).toFixed(4)}</span></span></div>` +
          `<div class="mb-track"><div class="mb-fill" style="width:${share}%"></div></div>` +
        `</div>`;
      }).join("");
    }

    if (!recent.length) {
      tbody.innerHTML = `<tr><td colspan="7" style="color:var(--muted);text-align:center;padding:10px;">No tasks yet.</td></tr>`;
    } else {
      const rows = recent.map(r => {
        const kind = r.patch_mode ? "patch" : (r.wrote_file ? "file" : "ask");
        const tsStr = fmtTime(r.ts);
        const spd = r.gen_tps > 0 ? Math.round(r.gen_tps) : (r.elapsed_s > 0 ? Math.round((r.completion_tokens || 0) / r.elapsed_s) : 0);
        const spdTitle = r.gen_tps > 0 ? "Server-reported decode speed (excludes VRAM load/network)" : "End-to-end average (includes network & VRAM warmup)";
        const isLocal = r.cost_source === "local";
        const costHtml = isLocal
          ? `<span class="badge ok">FREE</span>`
          : `<span class="cost-pill">$${Number(r.cost || 0).toFixed(4)}</span>`;
        const label = `#${r.index || ""}` + (tsStr ? ` <span style="color:var(--muted);font-size:9.5px;">${esc(tsStr)}</span>` : "");
        return `<tr>` +
          `<td>${label}</td>` +
          `<td><span class="code-pill">${esc(r.model || "?")}</span></td>` +
          `<td class="num">${(r.prompt_tokens || 0).toLocaleString("en-US")} + ${(r.completion_tokens || 0).toLocaleString("en-US")}</td>` +
          `<td class="num">${Number(r.elapsed_s || 0).toFixed(2)}s</td>` +
          `<td class="num"><span class="spd-pill" title="${spdTitle}">${spd ? spd + " t/s" : "—"}</span></td>` +
          `<td class="num">${costHtml}</td>` +
          `<td><span class="badge ok">${esc(kind)}</span></td>` +
        `</tr>`;
      }).join("");
      const totalRow = `<tr class="total-row">` +
        `<td>Total</td>` +
        `<td>${totalCalls} tasks</td>` +
        `<td class="num">${totalTok.toLocaleString("en-US")} tokens</td>` +
        `<td class="num">${totalElapsed ? totalElapsed.toFixed(1) + "s" : "—"}</td>` +
        `<td class="num"><span class="spd-pill">${avgSpeed ? avgSpeed + " t/s" : "—"}</span></td>` +
        `<td class="num"><span class="cost-pill">$${totalCost.toFixed(4)}</span></td>` +
        `<td></td>` +
      `</tr>`;
      tbody.innerHTML = rows + totalRow;
    }

    const upd = document.getElementById("lastUpd");
    if (upd) upd.textContent = "Updated " + new Date().toLocaleTimeString("en-US", { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });

    const rb = document.getElementById("runningBar");
    const activeTasks = Array.isArray(s.active_tasks) ? s.active_tasks : [];
    if (activeTasks.length) {
      const items = activeTasks.map(t => {
        const tgt = t.target ? ` on <code>${esc(t.target)}</code>` : "";
        return `<span class="row"><span class="spin"></span><strong>${esc(t.tool)}</strong>${tgt} <span style="color:var(--blue);font-family:monospace;font-size:10.5px;">${esc(t.model)}</span> <span style="color:var(--muted);">${Number(t.elapsed_s || 0).toFixed(1)}s</span></span>`;
      }).join("");
      rb.innerHTML = items;
      rb.classList.add("open");
    } else {
      rb.classList.remove("open");
      rb.innerHTML = "";
    }

    renderReasoning(s.default_reasoning_effort || "auto");
    const pr = document.getElementById("providers");
    pr.innerHTML = "";
    const pvEntries = Object.entries(s.providers || {});
    if (!pvEntries.length) pr.innerHTML = `<div class="sub">No providers yet. Click "+ Add Provider" above.</div>`;
    pvEntries.forEach(([name, p]) => {
      const keyBadge = p.key_set
        ? `<span class="badge ok">SET</span>`
        : (p.requires_key ? `<span class="badge err">${esc(p.api_key_env)}</span>` : `<span class="badge opt">optional</span>`);
      const row = document.createElement("div");
      row.className = "pv-row";
      const left = document.createElement("div");
      left.innerHTML = `<strong>${esc(name)}</strong> <span style="color:var(--blue);font-family:monospace;font-size:11px;">${esc(p.model)}</span> ${keyBadge} `;
      const pingSpan = document.createElement("span");
      pingSpan.className = "ping-slot";
      left.appendChild(pingSpan);
      const right = document.createElement("div");
      right.className = "row";
      const tInput = document.createElement("input");
      tInput.type = "number"; tInput.min = "10"; tInput.max = "900";
      tInput.value = Number(p.timeout || 180);
      tInput.title = "Timeout in seconds";
      tInput.style.cssText = "width:54px;padding:2px 4px;font-size:10px;";
      tInput.onchange = async () => {
        const res = await callTool("sidekick_app_set_timeout", { name, timeout: Number(tInput.value) });
        render(parseRes(res));
        setMsg(`Timeout for '${name}': ${tInput.value}s`);
      };
      const bPing = document.createElement("button");
      bPing.className = "btn sm"; bPing.textContent = "Test";
      bPing.onclick = async () => {
        pingSpan.innerHTML = `<span class="badge opt">testing...</span>`;
        const data = parseRes(await callTool("sidekick_app_ping", { provider: name }));
        pingSpan.innerHTML = data && data.ok
          ? `<span class="badge ok">OK ${data.latency_ms}ms (${data.models_count})</span>`
          : `<span class="badge err">ERROR</span>`;
      };
      const bDel = document.createElement("button");
      bDel.className = "btn sm"; bDel.textContent = "Remove";
      bDel.onclick = () => delProvider(name);
      right.append(tInput, bPing, bDel);
      row.append(left, right);
      pr.appendChild(row);
    });

    const pg = document.getElementById("profiles");
    pg.innerHTML = "";
    const activeProv = s.default_provider || (pvEntries[0] ? pvEntries[0][0] : "");
    const ah = document.getElementById("activeModelHint");
    if (ah && activeProv && s.providers[activeProv]) {
      ah.textContent = `${activeProv}`;
    }
    if (!pvEntries.length) pg.innerHTML = `<div class="sub">No models yet. Add a provider above.</div>`;
    pvEntries.forEach(([name, p]) => {
      const isAct = (name === activeProv && !s.default_profile) ||
        (s.default_profile && s.profiles && s.profiles[s.default_profile] && s.profiles[s.default_profile].provider === name);
      const d = document.createElement("div");
      d.className = "pcard" + (isAct ? " active" : "");
      const head = document.createElement("div");
      head.className = "pn";
      const titleSpan = document.createElement("span");
      titleSpan.textContent = name;
      const statusSpan = document.createElement("span");
      statusSpan.innerHTML = isAct ? `<span class="badge ok">ACTIVE</span>` : `<span style="font-size:10px;color:var(--muted)">click to use</span>`;
      head.append(titleSpan, statusSpan);
      const pm = document.createElement("div");
      pm.className = "pm";
      pm.textContent = p.model;
      const pd = document.createElement("div");
      pd.className = "pd";
      pd.textContent = `${Number(p.timeout || 180)}s · ${p.key_set ? "key OK" : (p.requires_key ? "key missing" : "local / optional")}`;
      d.append(head, pm, pd);
      d.onclick = async () => {
        render(parseRes(await callTool("sidekick_app_set_active", { provider: name })));
        setMsg(`Active model: ${name}`);
      };
      pg.appendChild(d);
    });
  }

  let refreshing = false;
  async function refresh() {
    if (refreshing) return;
    refreshing = true;
    try { render(parseRes(await callTool("sidekick_status", {}))); }
    catch (e) { setMsg("Refresh error"); }
    finally { refreshing = false; }
  }

  document.getElementById("viewSimple").onclick = () => applyViewMode("simple");
  document.getElementById("viewDetail").onclick = () => applyViewMode("detail");
  document.getElementById("refreshBtn").onclick = () => { refresh(); setMsg("Refreshed"); };
  document.getElementById("clearLogsBtn").onclick = async () => {
    const res = parseRes(await callTool("sidekick_app_clear_logs", {}));
    render(res);
    setMsg("Usage logs cleared.");
  };
  document.getElementById("exportCsvBtn").onclick = async () => {
    const rows = (current && current.stats && current.stats.recent) || [];
    if (!rows.length) { setMsg("No tasks to export."); return; }
    const header = "index,timestamp,provider,model,prompt_tokens,completion_tokens,elapsed_s,cost,type";
    const lines = rows.map(r => {
      const kind = r.patch_mode ? "patch" : (r.wrote_file ? "file" : "ask");
      return [r.index, r.ts, r.provider, r.model, r.prompt_tokens, r.completion_tokens, r.elapsed_s, r.cost, kind]
        .map(v => `"${String(v == null ? "" : v).replace(/"/g, '""')}"`).join(",");
    });
    const csv = [header, ...lines].join("\n");
    try {
      await navigator.clipboard.writeText(csv);
      setMsg(`Copied ${rows.length} rows as CSV to clipboard.`);
    } catch (e) {
      const blob = new Blob([csv], { type: "text/csv" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "sidekick-usage.csv";
      a.click();
      setMsg(`Downloaded CSV (${rows.length} rows).`);
    }
  };
  applyViewMode(viewMode);

  let latestUpdate = null;
  const updateBtn = document.getElementById("updateBtn");
  updateBtn.onclick = async () => {
    if (latestUpdate && latestUpdate.update_available) {
      updateBtn.disabled = true;
      updateBtn.textContent = "Updating...";
      try {
        const res = parseRes(await callTool("sidekick_app_apply_update", { zipball_url: latestUpdate.zipball_url || "" }));
        if (res && res.ok) {
          updateBtn.textContent = "✓ Updated";
          updateBtn.classList.remove("primary");
          latestUpdate = null;
          setMsg(res.message || "Updated! Toggle Off → On to reload.");
        } else {
          updateBtn.textContent = "↑ Update";
          setMsg("Error: " + ((res && res.error) || "update failed"));
        }
      } catch (e) {
        updateBtn.textContent = "↑ Update";
        setMsg("Update failed");
      } finally {
        updateBtn.disabled = false;
      }
      return;
    }
    updateBtn.textContent = "Checking...";
    try {
      const info = parseRes(await callTool("sidekick_app_check_update", {}));
      if (!info || !info.ok) {
        updateBtn.textContent = "↑ Updates";
        setMsg("Check failed: " + ((info && info.error) || "unreachable"));
        return;
      }
      latestUpdate = info;
      if (info.update_available) {
        updateBtn.textContent = `↑ Install v${info.latest}`;
        updateBtn.classList.add("primary");
        setMsg(`New version available: v${info.latest} (click again to install)`);
      } else {
        updateBtn.textContent = "✓ Up to date";
        setMsg(`You're on the latest version (v${info.current}).`);
        setTimeout(() => { if (!latestUpdate || !latestUpdate.update_available) updateBtn.textContent = "↑ Updates"; }, 3000);
      }
    } catch (e) {
      updateBtn.textContent = "↑ Updates";
      setMsg("Update check failed");
    }
  };

  document.getElementById("toggleBtn").onclick = async () => {
    const next = !(current && current.enabled);
    render(parseRes(await callTool("sidekick_set_mode", { enabled: next })));
    setMsg(next ? "sidekick ACTIVE" : "sidekick DISABLED");
  };

  window.addEventListener("message", (ev) => {
    const m = ev.data;
    if (!m || typeof m !== "object") return;
    if (m.id && pending.has(m.id)) {
      const p = pending.get(m.id);
      pending.delete(m.id);
      if (m.error) p.reject(m.error);
      else p.resolve(m.result);
      return;
    }
    if (m.method === "ui/notifications/tool-result" && m.params && m.params.structuredContent) {
      render(m.params.structuredContent);
    }
  });

  rpc("ui/initialize", {
    protocolVersion: "2026-01-26",
    appInfo: { name: "sidekick-panel", version: "1.2.1" },
    appCapabilities: {}
  }).then(() => {
    post({ jsonrpc: "2.0", method: "ui/notifications/initialized", params: {} });
    refresh();
    setInterval(() => {
      if (document.visibilityState !== "hidden") refresh();
    }, 3000);
  }).catch(() => {});
})();
</script>
</body>
</html>
"""

RESOURCES: list[dict[str, Any]] = [
    {
        "uri": APP_URI,
        "name": "Sidekick Settings Panel",
        "mimeType": APP_MIME,
        "_meta": {"ui": {"prefersBorder": False}},
    }
]

TOOLS: list[dict[str, Any]] = [
    {
        "name": "sidekick_dashboard",
        "title": "Sidekick",
        "description": "Open the built-in Sidekick control panel inside Antigravity to manage providers, profiles, models, ON/OFF toggle, and usage stats.",
        "inputSchema": {"type": "object", "properties": {}},
        "_meta": {
            "ui": {"resourceUri": APP_URI},
            "com.google.antigravity/ui": {
                "entrypoints": [
                    {"type": "aux_pane", "title": "Sidekick"},
                    {"type": "global", "title": "Sidekick"},
                ]
            },
        },
    },
    {
        "name": "sidekick_status",
        "description": "Show whether sidekick is enabled, its active profile/provider/model, fallback chain, and usage stats.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sidekick_set_mode",
        "description": "Enable/disable sidekick or switch its default profile or provider model.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean"},
                "default_profile": {"type": "string"},
                "provider": {"type": "string"},
                "model": {"type": "string"},
            },
        },
    },
    {
        "name": "sidekick_ask",
        "description": "Delegate a question, summary, classification, brainstorm, or code review to the configured LLM worker.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "files": {"type": "array", "items": {"type": "string"}},
                "profile": {"type": "string"},
                "provider": {"type": "string"},
                "model": {"type": "string"},
                "reasoning_effort": {"type": "string", "enum": ["auto", "none", "low", "medium", "high", "max"]},
                "fallback": {"type": "boolean", "default": True},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "sidekick_edit",
        "description": (
            "Have the LLM worker edit or patch a file and return the unified diff for independent verification. "
            "Prefer patch=true for existing files over ~80 lines to save tokens and avoid truncation."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "write_path": {"type": "string"},
                "prompt": {"type": "string"},
                "files": {"type": "array", "items": {"type": "string"}},
                "patch": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": False},
                "backup": {"type": "boolean", "default": False},
                "profile": {"type": "string"},
                "provider": {"type": "string"},
                "model": {"type": "string"},
                "reasoning_effort": {"type": "string", "enum": ["auto", "none", "low", "medium", "high", "max"]},
                "fallback": {"type": "boolean", "default": True},
            },
            "required": ["write_path", "prompt"],
        },
    },
    # App-only tools called directly by the side-pane UI
    {"name": "sidekick_app_save_provider", "inputSchema": {"type": "object"}, "_meta": APP_ONLY},
    {"name": "sidekick_app_delete_provider", "inputSchema": {"type": "object"}, "_meta": APP_ONLY},
    {"name": "sidekick_app_set_active", "inputSchema": {"type": "object"}, "_meta": APP_ONLY},
    {"name": "sidekick_app_set_reasoning", "inputSchema": {"type": "object"}, "_meta": APP_ONLY},
    {"name": "sidekick_app_set_timeout", "inputSchema": {"type": "object"}, "_meta": APP_ONLY},
    {"name": "sidekick_app_save_profile", "inputSchema": {"type": "object"}, "_meta": APP_ONLY},
    {"name": "sidekick_app_delete_profile", "inputSchema": {"type": "object"}, "_meta": APP_ONLY},
    {"name": "sidekick_app_ping", "inputSchema": {"type": "object"}, "_meta": APP_ONLY},
    {"name": "sidekick_app_fetch_models", "inputSchema": {"type": "object"}, "_meta": APP_ONLY},
    {"name": "sidekick_app_check_update", "inputSchema": {"type": "object"}, "_meta": APP_ONLY},
    {"name": "sidekick_app_apply_update", "inputSchema": {"type": "object"}, "_meta": APP_ONLY},
    {"name": "sidekick_app_clear_logs", "inputSchema": {"type": "object"}, "_meta": APP_ONLY},
]


def _reply(msg_id: Any, result: dict[str, Any]) -> None:
    line = json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result}, ensure_ascii=True) + "\n"
    with _STDOUT_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def _error(msg_id: Any, code: int, message: str) -> None:
    line = json.dumps({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}, ensure_ascii=True) + "\n"
    with _STDOUT_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def _text_result(text: str, is_error: bool = False, structured: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": is_error}
    if structured is not None:
        out["structuredContent"] = structured
    return out


def _format_worker_error(cfg: dict[str, Any], err: str) -> str:
    if not cfg.get("enabled", True):
        return "sidekick is disabled — complete this task directly."
    return f"Worker error: {err} (Retry at most once; if it fails again, complete directly.)"


def handle_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    cfg, cfg_path = worker.load_config()

    if name in ("sidekick_status", "sidekick_dashboard"):
        status = dashboard.build_status_payload(active_tasks=_snapshot_active_tasks())
        summary = (
            f"sidekick v{status['version']} is {'ENABLED' if status['enabled'] else 'DISABLED'} "
            f"(profile={status['default_profile']}, provider={status['default_provider']}, "
            f"calls={status['stats']['total_calls']}, cost=${status['stats']['total_cost']:.4f})"
        )
        if name == "sidekick_dashboard" and not _is_antigravity_host():
            url = dashboard.ensure_background_server(active_tasks_provider=_snapshot_active_tasks)
            status["dashboard_url"] = url
            if args.get("open_browser", True) and os.environ.get("SIDEKICK_NO_BROWSER") != "1":
                try:
                    dashboard.open_app_window(url)
                except Exception:
                    pass
            summary = f"{summary}\nControl panel running at: {url}"
        return _text_result(summary, structured=status)

    if name == "sidekick_set_mode":
        changed = []
        if "enabled" in args:
            cfg["enabled"] = bool(args["enabled"])
            changed.append(f"enabled={cfg['enabled']}")
        if args.get("default_profile"):
            prof = args["default_profile"]
            if prof not in (cfg.get("profiles") or {}):
                return _text_result(f"Unknown profile: {prof}", is_error=True)
            cfg["default_profile"] = prof
            cfg["default_provider"] = cfg["profiles"][prof].get("provider", cfg.get("default_provider"))
            changed.append(f"default_profile={prof}")
        if args.get("provider") and args.get("model"):
            pname, mname = args["provider"], args["model"]
            if pname not in (cfg.get("providers") or {}):
                return _text_result(f"Unknown provider: {pname}", is_error=True)
            cfg["providers"][pname]["model"] = mname
            changed.append(f"{pname}.model={mname}")
        saved = worker.save_config(cfg, cfg_path)
        return _text_result(f"Updated ({', '.join(changed) or 'no changes'}) in {saved}", structured=dashboard.build_status_payload())

    if name == "sidekick_app_save_provider":
        pname = str(args.get("name", "")).strip()
        base_url = str(args.get("base_url", "")).strip().rstrip("/")
        model = str(args.get("model", "")).strip()
        raw_key_or_env = str(args.get("api_key_env", "")).strip()
        if not pname or not base_url or not model:
            return _text_result("Missing name, base_url, or model", is_error=True)
        entry: dict[str, Any] = {
            "base_url": base_url,
            "model": model,
            "api_key_env": "",
            "requires_key": bool(args.get("requires_key", False)),
        }
        if raw_key_or_env:
            if worker.is_env_var_name(raw_key_or_env):
                entry["api_key_env"] = raw_key_or_env
            else:
                entry["api_key"] = worker.normalize_direct_key(raw_key_or_env)
        try:
            t_val = int(args.get("timeout") or 180)
        except (TypeError, ValueError):
            t_val = 180
        if 10 <= t_val <= 900 and t_val != 180:
            entry["timeout"] = t_val
        if bool(args.get("is_local", False)):
            entry["is_local"] = True
        else:
            in_p = args.get("input_price_per_m")
            out_p = args.get("output_price_per_m")
            if in_p is not None and str(in_p).strip() != "":
                try:
                    entry["input_price_per_m"] = float(in_p)
                except (TypeError, ValueError):
                    pass
            if out_p is not None and str(out_p).strip() != "":
                try:
                    entry["output_price_per_m"] = float(out_p)
                except (TypeError, ValueError):
                    pass
        cfg.setdefault("providers", {})[pname] = entry
        if not cfg.get("default_provider"):
            cfg["default_provider"] = pname
        fb = cfg.setdefault("fallback_chain", [])
        if pname not in fb:
            fb.append(pname)
        worker.save_config(cfg, cfg_path)
        return _text_result(f"Saved provider {pname}", structured=dashboard.build_status_payload(active_tasks=_snapshot_active_tasks()))

    if name == "sidekick_app_set_active":
        pname = str(args.get("provider", "")).strip()
        if pname not in (cfg.get("providers") or {}):
            return _text_result(f"Unknown provider: {pname}", is_error=True)
        cfg["default_provider"] = pname
        cfg["default_profile"] = ""
        worker.save_config(cfg, cfg_path)
        return _text_result(f"Active model: {pname}", structured=dashboard.build_status_payload(active_tasks=_snapshot_active_tasks()))

    if name == "sidekick_app_set_reasoning":
        level = str(args.get("level", "auto")).strip().lower()
        if level not in ("auto", "none", "low", "medium", "high", "max"):
            return _text_result(f"Invalid reasoning level: {level}", is_error=True)
        cfg["default_reasoning_effort"] = level
        worker.save_config(cfg, cfg_path)
        return _text_result(f"Reasoning effort: {level}", structured=dashboard.build_status_payload(active_tasks=_snapshot_active_tasks()))

    if name == "sidekick_app_set_timeout":
        pname = str(args.get("name", "")).strip()
        if pname not in (cfg.get("providers") or {}):
            return _text_result(f"Unknown provider: {pname}", is_error=True)
        try:
            t_val = int(args.get("timeout", 180))
        except (TypeError, ValueError):
            return _text_result("Invalid timeout value", is_error=True)
        if not (10 <= t_val <= 900):
            return _text_result("Timeout must be between 10 and 900 seconds", is_error=True)
        cfg["providers"][pname]["timeout"] = t_val
        worker.save_config(cfg, cfg_path)
        return _text_result(f"Timeout for {pname}: {t_val}s", structured=dashboard.build_status_payload(active_tasks=_snapshot_active_tasks()))

    if name == "sidekick_app_delete_provider":
        pname = str(args.get("name", "")).strip()
        if pname in (cfg.get("providers") or {}):
            del cfg["providers"][pname]
            cfg["fallback_chain"] = [x for x in cfg.get("fallback_chain", []) if x != pname]
            if cfg.get("default_provider") == pname:
                cfg["default_provider"] = next(iter(cfg["providers"]), "")
            profs = cfg.get("profiles") or {}
            for k in [pk for pk, pv in profs.items() if pv.get("provider") == pname]:
                del profs[k]
            if cfg.get("default_profile") not in profs:
                cfg["default_profile"] = next(iter(profs), "")
            worker.save_config(cfg, cfg_path)
        return _text_result(f"Deleted provider {pname}", structured=dashboard.build_status_payload(active_tasks=_snapshot_active_tasks()))

    if name == "sidekick_app_save_profile":
        name_p = str(args.get("name", "")).strip()
        prov = str(args.get("provider", "")).strip()
        model = str(args.get("model", "")).strip()
        if not name_p or not prov or not model:
            return _text_result("Missing name, provider, or model", is_error=True)
        cfg.setdefault("profiles", {})[name_p] = {
            "provider": prov,
            "model": model,
            "temperature": 0.2,
            "max_tokens": 16000,
            "reasoning_effort": str(args.get("reasoning_effort", "auto")).strip() or "auto",
            "description": str(args.get("description", "")).strip(),
        }
        if not cfg.get("default_profile"):
            cfg["default_profile"] = name_p
        worker.save_config(cfg, cfg_path)
        return _text_result(f"Saved profile {name_p}", structured=dashboard.build_status_payload())

    if name == "sidekick_app_delete_profile":
        name_p = str(args.get("name", "")).strip()
        if name_p in (cfg.get("profiles") or {}):
            del cfg["profiles"][name_p]
            if cfg.get("default_profile") == name_p:
                cfg["default_profile"] = next(iter(cfg["profiles"]), "")
            worker.save_config(cfg, cfg_path)
        return _text_result(f"Deleted profile {name_p}", structured=dashboard.build_status_payload())

    if name == "sidekick_app_ping":
        res = dashboard.ping_provider(str(args.get("provider", "")))
        return _text_result(json.dumps(res), structured=res)

    if name == "sidekick_app_check_update":
        res = _check_github_update()
        return _text_result(json.dumps(res), structured=res)

    if name == "sidekick_app_apply_update":
        res = _apply_github_update(args.get("zipball_url"))
        return _text_result(json.dumps(res), structured=res)

    if name == "sidekick_app_clear_logs":
        dashboard.clear_usage_logs()
        return _text_result("Cleared usage logs", structured=dashboard.build_status_payload(active_tasks=_snapshot_active_tasks()))

    if name == "sidekick_app_fetch_models":
        prov = str(args.get("provider", "")).strip()
        if prov and prov in (cfg.get("providers") or {}):
            p_cfg = cfg["providers"][prov]
            base_url = p_cfg.get("base_url", "")
        else:
            base_url = str(args.get("base_url", "")).strip().rstrip("/")
            p_cfg = {"api_key_env": str(args.get("api_key_env", "")).strip()}
        try:
            models = worker.fetch_models(p_cfg, base_url)[:100]
            payload = {"ok": True, "models": models}
        except Exception as e:
            payload = {"ok": False, "error": str(e)}
        return _text_result(json.dumps(payload), structured=payload)

    if name == "sidekick_ask":
        tid = uuid.uuid4().hex[:8]
        prof = (cfg.get("profiles") or {}).get(args.get("profile") or cfg.get("default_profile", ""), {})
        model_lbl = args.get("model") or prof.get("model") or cfg.get("default_profile") or "worker"
        with _TASKS_LOCK:
            _ACTIVE_TASKS[tid] = {"tool": "sidekick_ask", "target": "", "model": str(model_lbl), "started_at": time.monotonic()}
        try:
            res = worker.run_task(
                cfg=cfg,
                prompt=str(args.get("prompt", "")),
                files=args.get("files") or [],
                profile_arg=args.get("profile"),
                provider_arg=args.get("provider"),
                model_arg=args.get("model"),
                reasoning_effort_arg=args.get("reasoning_effort"),
                use_fallback=bool(args.get("fallback", True)),
            )
        finally:
            with _TASKS_LOCK:
                _ACTIVE_TASKS.pop(tid, None)
        if not res["ok"]:
            return _text_result(_format_worker_error(cfg, res.get("error", "Worker failed")), is_error=True)
        meta = f"[{res['provider']}/{res['model']} | {res['elapsed_s']}s]"
        return _text_result(f"{meta}\n\n{res['output']}")

    if name == "sidekick_edit":
        write_path = str(args["write_path"])
        raw_files = args.get("files")
        if raw_files is not None:
            ctx_files = list(raw_files)
        else:
            ctx_files = [write_path] if Path(write_path).exists() else []
        tid = uuid.uuid4().hex[:8]
        prof = (cfg.get("profiles") or {}).get(args.get("profile") or cfg.get("default_profile", ""), {})
        model_lbl = args.get("model") or prof.get("model") or cfg.get("default_profile") or "worker"
        with _TASKS_LOCK:
            _ACTIVE_TASKS[tid] = {"tool": "sidekick_edit", "target": Path(write_path).name, "model": str(model_lbl), "started_at": time.monotonic()}
        try:
            res = worker.run_task(
                cfg=cfg,
                prompt=str(args.get("prompt", "")),
                files=ctx_files,
                write_path=write_path,
                patch_mode=bool(args.get("patch", False)),
                dry_run=bool(args.get("dry_run", False)),
                backup=bool(args.get("backup", False)),
                profile_arg=args.get("profile"),
                provider_arg=args.get("provider"),
                model_arg=args.get("model"),
                reasoning_effort_arg=args.get("reasoning_effort"),
                use_fallback=bool(args.get("fallback", True)),
            )
        finally:
            with _TASKS_LOCK:
                _ACTIVE_TASKS.pop(tid, None)
        if not res["ok"]:
            return _text_result(_format_worker_error(cfg, res.get("error", "Worker edit failed")), is_error=True)
        header = f"[{res['provider']}/{res['model']} | {res['elapsed_s']}s | blocks={res['applied_blocks']}]"
        warn = f"\nWARNING: {res['warning']}" if res.get("warning") else ""
        diff = res.get("diff") or "(no changes)"
        return _text_result(f"{header}{warn}\n\n{diff}")

    return _text_result(f"Unknown tool: {name}", is_error=True)


def main() -> int:
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=6)

    def _run_tool(mid: Any, tname: str, targs: dict[str, Any]) -> None:
        try:
            out = handle_tool_call(tname, targs)
            _reply(mid, out)
        except Exception as e:
            _reply(mid, _text_result(f"Internal error: {e}", is_error=True))

    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue

            msg_id = msg.get("id")
            method = msg.get("method", "")
            params = msg.get("params") or {}

            if method == "initialize":
                global _DETECTED_HOST
                detected = _detect_host_from_client_info(params.get("clientInfo"))
                if detected:
                    _DETECTED_HOST = detected
                _reply(
                    msg_id,
                    {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}, "resources": {}},
                        "serverInfo": {"name": "sidekick", "version": worker.VERSION},
                    },
                )
            elif method.startswith("notifications/"):
                continue
            elif method == "tools/list":
                _reply(msg_id, {"tools": _get_visible_tools()})
            elif method == "resources/list":
                _reply(msg_id, {"resources": RESOURCES if _is_antigravity_host() else []})
            elif method == "resources/read":
                uri = str(params.get("uri", ""))
                if uri == APP_URI:
                    _reply(
                        msg_id,
                        {
                            "contents": [
                                {
                                    "uri": APP_URI,
                                    "mimeType": APP_MIME,
                                    "text": MCP_APP_HTML,
                                    "_meta": {"ui": {"prefersBorder": False}},
                                }
                            ]
                        },
                    )
                else:
                    _error(msg_id, -32002, f"Resource not found: {uri}")
            elif method == "tools/call":
                pool.submit(_run_tool, msg_id, str(params.get("name", "")), params.get("arguments") or {})
            elif msg_id is not None:
                _error(msg_id, -32601, f"Method not found: {method}")
    finally:
        pool.shutdown(wait=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
