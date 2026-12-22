#!/usr/bin/env python3
"""
Zero-dependency local web dashboard for sidekick.
Serves a modern dark-glass control panel on http://127.0.0.1:8787 (or next free port)
to toggle enable/disable, switch profiles & models, search live models, test
provider connectivity, and view token/cost stats — without editing JSON or using PowerShell.
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import worker  # noqa: E402
import integrations  # noqa: E402


_STATS_CACHE: dict[str, Any] = {"path": None, "sig": None, "data": None}


def clear_usage_logs(log_path: Path = worker.DEFAULT_LOG_PATH) -> bool:
    try:
        if log_path.exists():
            log_path.write_text("", encoding="utf-8")
        _STATS_CACHE["sig"] = None
        _STATS_CACHE["data"] = None
        return True
    except OSError:
        return False


def collect_stats(log_path: Path = worker.DEFAULT_LOG_PATH) -> dict[str, Any]:
    if not log_path.exists():
        return {
            "total_calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "total_cost": 0.0,
            "total_elapsed_s": 0.0,
            "by_model": [],
            "recent": [],
        }

    try:
        st = log_path.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None

    if sig is not None and _STATS_CACHE["path"] == str(log_path) and _STATS_CACHE["sig"] == sig and _STATS_CACHE["data"] is not None:
        return _STATS_CACHE["data"]

    total_calls = 0
    total_prompt = 0
    total_completion = 0
    total_cost = 0.0
    total_elapsed = 0.0
    buckets: dict[str, dict[str, Any]] = {}
    recent: list[dict[str, Any]] = []

    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        total_calls += 1
        p_tok = int(rec.get("prompt_tokens") or 0)
        c_tok = int(rec.get("completion_tokens") or 0)
        cost = float(rec.get("cost") or 0.0)
        elapsed_s = float(rec.get("elapsed_s") or 0.0)
        total_prompt += p_tok
        total_completion += c_tok
        total_cost += cost
        total_elapsed += elapsed_s
        key = f"{rec.get('provider', '?')}/{rec.get('model', '?')}"
        b = buckets.setdefault(key, {"key": key, "calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "tokens": 0, "cost": 0.0, "elapsed_s": 0.0})
        b["calls"] += 1
        b["prompt_tokens"] += p_tok
        b["completion_tokens"] += c_tok
        b["tokens"] += p_tok + c_tok
        b["cost"] += cost
        b["elapsed_s"] += elapsed_s
        recent.append({
            "index": total_calls,
            "ts": rec.get("ts", ""),
            "provider": rec.get("provider", "?"),
            "model": rec.get("model", "?"),
            "profile": rec.get("profile", ""),
            "target": rec.get("target", ""),
            "prompt_tokens": p_tok,
            "completion_tokens": c_tok,
            "total_tokens": p_tok + c_tok,
            "cost": round(cost, 6),
            "cost_estimated": bool(rec.get("cost_estimated", False)),
            "cost_source": rec.get("cost_source", ""),
            "gen_tps": round(float(rec.get("gen_tps") or 0.0), 1),
            "elapsed_s": round(elapsed_s, 2),
            "finish_reason": rec.get("finish_reason", ""),
            "patch_mode": bool(rec.get("patch_mode", False)),
            "wrote_file": bool(rec.get("wrote_file", False)),
        })

    by_model = sorted(buckets.values(), key=lambda x: x["tokens"], reverse=True)
    for b in by_model:
        b["cost"] = round(b["cost"], 6)
        b["elapsed_s"] = round(b["elapsed_s"], 2)

    data = {
        "total_calls": total_calls,
        "prompt_tokens": total_prompt,
        "completion_tokens": total_completion,
        "total_tokens": total_prompt + total_completion,
        "total_cost": round(total_cost, 6),
        "total_elapsed_s": round(total_elapsed, 2),
        "by_model": by_model,
        "recent": list(reversed(recent[-50:])),
    }
    _STATS_CACHE["path"] = str(log_path)
    _STATS_CACHE["sig"] = sig
    _STATS_CACHE["data"] = data
    return data


def build_status_payload(active_tasks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    cfg, cfg_path = worker.load_config()
    providers_out: dict[str, Any] = {}
    for name, info in (cfg.get("providers") or {}).items():
        env_name, val = worker.get_api_key(info)
        providers_out[name] = {
            "base_url": info.get("base_url", ""),
            "model": info.get("model", ""),
            "api_key_env": env_name,
            "requires_key": bool(info.get("requires_key", False)),
            "key_set": bool(val),
            "timeout": int(info.get("timeout") or 180),
            "is_local": bool(info.get("is_local", False)),
            "input_price_per_m": info.get("input_price_per_m"),
            "output_price_per_m": info.get("output_price_per_m"),
        }
    return {
        "version": worker.VERSION,
        "enabled": bool(cfg.get("enabled", True)),
        "config_file": str(cfg_path) if cfg_path else "built-in defaults",
        "default_profile": cfg.get("default_profile", ""),
        "default_provider": cfg.get("default_provider", ""),
        "default_reasoning_effort": cfg.get("default_reasoning_effort", "auto"),
        "fallback_chain": cfg.get("fallback_chain", []),
        "providers": providers_out,
        "profiles": cfg.get("profiles") or {},
        "stats": collect_stats(),
        "active_tasks": active_tasks or [],
    }


def ping_provider(name: str) -> dict[str, Any]:
    cfg, _ = worker.load_config()
    p_cfg = (cfg.get("providers") or {}).get(name)
    if not p_cfg:
        return {"ok": False, "error": f"Unknown provider: {name}"}
    base_url = p_cfg.get("base_url", "").rstrip("/")
    _, api_key = worker.get_api_key(p_cfg)
    req = urllib.request.Request(
        base_url + "/models",
        headers=worker.build_headers(p_cfg, api_key),
        method="GET",
    )
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            count = len(data.get("data", [])) if isinstance(data, dict) else 0
            return {
                "ok": True,
                "status": resp.status,
                "models_count": count,
                "latency_ms": int((time.monotonic() - t0) * 1000),
            }
    except urllib.error.HTTPError as e:
        return {"ok": False, "status": e.code, "error": str(e.reason), "latency_ms": int((time.monotonic() - t0) * 1000)}
    except Exception as e:
        return {"ok": False, "error": str(e), "latency_ms": int((time.monotonic() - t0) * 1000)}


DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Sidekick — Multi-Model Worker</title>
<style>
  :root {
    --bg: #0b1016;
    --card: rgba(20, 29, 40, 0.72);
    --card-border: rgba(255, 255, 255, 0.08);
    --text: #e8f0f6;
    --muted: #8ea1b4;
    --accent: #38d39f;
    --accent-dim: rgba(56, 211, 159, 0.16);
    --blue: #58a6ff;
    --danger: #f46c6c;
    --warn: #f0b44c;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background:
      radial-gradient(circle at 12% 10%, rgba(56,211,159,0.12), transparent 38%),
      radial-gradient(circle at 88% 8%, rgba(88,166,255,0.12), transparent 40%),
      var(--bg);
    color: var(--text);
    min-height: 100vh;
    padding: 22px;
  }
  .container { max-width: 1040px; margin: 0 auto; display: grid; gap: 16px; }
  .header {
    display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px;
    background: var(--card); border: 1px solid var(--card-border); border-radius: 16px;
    padding: 16px 20px; backdrop-filter: blur(16px);
  }
  .brand { display: flex; align-items: center; gap: 12px; }
  .logo {
    width: 38px; height: 38px; border-radius: 11px;
    background: linear-gradient(135deg, #38d39f, #2a8bf2);
    display: grid; place-items: center; font-weight: 800; color: #07131a; font-size: 15px;
  }
  .brand h1 { font-size: 17px; letter-spacing: -0.2px; }
  .brand .sub { font-size: 12px; color: var(--muted); }
  .toggle-wrap { display: flex; align-items: center; gap: 10px; }
  .pill {
    padding: 5px 10px; border-radius: 999px; font-size: 11px; font-weight: 700; letter-spacing: 0.4px;
    border: 1px solid transparent;
  }
  .pill.on { background: var(--accent-dim); color: var(--accent); border-color: rgba(56,211,159,0.4); }
  .pill.off { background: rgba(244,108,108,0.14); color: var(--danger); border-color: rgba(244,108,108,0.35); }
  .switch {
    position: relative; width: 48px; height: 26px; background: #263241; border-radius: 999px;
    cursor: pointer; border: 1px solid var(--card-border); transition: background 0.2s;
  }
  .switch.on { background: var(--accent); }
  .switch::after {
    content: ""; position: absolute; top: 3px; left: 3px; width: 18px; height: 18px;
    background: #fff; border-radius: 50%; transition: transform 0.2s;
  }
  .switch.on::after { transform: translateX(22px); }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
  .card {
    background: var(--card); border: 1px solid var(--card-border); border-radius: 16px;
    padding: 16px 18px; backdrop-filter: blur(14px);
  }
  .card h2 { font-size: 13px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.7px; margin-bottom: 12px; }
  .profile-card {
    border: 1px solid var(--card-border); border-radius: 12px; padding: 12px 14px;
    cursor: pointer; background: rgba(255,255,255,0.02); transition: all 0.16s ease;
  }
  .profile-card:hover { background: rgba(255,255,255,0.06); transform: translateY(-1px); }
  .profile-card.active {
    border-color: var(--accent); background: var(--accent-dim);
    box-shadow: 0 0 18px rgba(56,211,159,0.14);
  }
  .profile-card .name { font-weight: 700; font-size: 14px; display: flex; justify-content: space-between; }
  .profile-card .model { font-size: 11.5px; color: var(--blue); margin-top: 4px; word-break: break-all; }
  .profile-card .desc { font-size: 11.5px; color: var(--muted); margin-top: 6px; }
  .stat-val { font-size: 24px; font-weight: 800; letter-spacing: -0.5px; }
  .stat-lbl { font-size: 11.5px; color: var(--muted); margin-top: 2px; }
  table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  th, td { text-align: left; padding: 9px 8px; border-bottom: 1px solid rgba(255,255,255,0.06); }
  th { color: var(--muted); font-size: 11px; text-transform: uppercase; font-weight: 600; }
  .btn {
    border: 1px solid var(--card-border); background: rgba(255,255,255,0.07); color: var(--text);
    padding: 6px 11px; border-radius: 8px; cursor: pointer; font-size: 12px; font-weight: 600;
    transition: background 0.15s;
  }
  .btn:hover { background: rgba(255,255,255,0.15); }
  .btn.primary { background: var(--accent); color: #051812; border-color: transparent; }
  .btn.primary:hover { filter: brightness(1.08); }
  input, select {
    background: rgba(6, 11, 16, 0.7); border: 1px solid var(--card-border); color: var(--text);
    border-radius: 8px; padding: 7px 10px; font-size: 12.5px; outline: none;
  }
  input:focus, select:focus { border-color: var(--accent); }
  .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  .badge { font-size: 11px; padding: 3px 7px; border-radius: 6px; font-weight: 600; }
  .badge.ok { background: var(--accent-dim); color: var(--accent); }
  .badge.err { background: rgba(244,108,108,0.15); color: var(--danger); }
  .badge.opt { background: rgba(240,180,76,0.15); color: var(--warn); }
  .toast {
    position: fixed; bottom: 18px; right: 18px; background: #14222c; border: 1px solid var(--accent);
    color: var(--text); padding: 10px 14px; border-radius: 10px; font-size: 12.5px;
    opacity: 0; pointer-events: none; transition: opacity 0.2s; z-index: 99;
  }
  .toast.show { opacity: 1; }
  .model-results { max-height: 180px; overflow-y: auto; margin-top: 10px; display: grid; gap: 4px; }
  .model-item {
    display: flex; justify-content: space-between; align-items: center; gap: 8px;
    padding: 6px 9px; border-radius: 8px; background: rgba(255,255,255,0.03); font-size: 12px;
  }
  .model-item:hover { background: rgba(255,255,255,0.08); }
  .bar-bg { height: 6px; background: rgba(255,255,255,0.08); border-radius: 999px; overflow: hidden; margin-top: 4px; }
  .bar-fill { height: 100%; background: linear-gradient(90deg, var(--accent), var(--blue)); }
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <div class="brand">
      <svg width="36" height="36" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg" style="flex-shrink:0;border-radius:10px;">
        <defs><linearGradient id="lwg" x1="0" y1="0" x2="64" y2="64" gradientUnits="userSpaceOnUse"><stop offset="0%" stop-color="#38d39f"/><stop offset="100%" stop-color="#2a8bf2"/></linearGradient></defs>
        <rect width="64" height="64" rx="16" fill="url(#lwg)"/>
        <rect x="12" y="16" width="16" height="32" rx="4" fill="#07131a" fill-opacity="0.88"/>
        <rect x="36" y="16" width="16" height="14" rx="4" fill="#07131a" fill-opacity="0.88"/>
        <rect x="36" y="34" width="16" height="14" rx="4" fill="#07131a" fill-opacity="0.88"/>
        <path d="M28 23h8M28 41h8" stroke="#eaf6ff" stroke-width="3" stroke-linecap="round"/>
      </svg>
      <div>
        <h1>Sidekick <span id="ver" style="color:var(--muted);font-weight:500;font-size:12px;"></span></h1>
        <div class="sub">Multi-Model Worker for AI Agents <span id="cfgPath" style="opacity:.6;font-size:10.5px;"></span></div>
      </div>
    </div>
    <div class="toggle-wrap">
      <button class="btn" id="updateBtn" onclick="checkUpdates()" title="Check GitHub for updates">↑ Updates</button>
      <span id="statePill" class="pill on">ACTIVE</span>
      <div id="enableSwitch" class="switch on" title="Enable / Disable"></div>
    </div>
  </div>

  <div class="grid">
    <div class="card"><div class="stat-val" id="sCalls">0</div><div class="stat-lbl">Delegated Tasks</div></div>
    <div class="card"><div class="stat-val" id="sTokens">0</div><div class="stat-lbl">Total Tokens</div></div>
    <div class="card"><div class="stat-val" id="sCost">$0.0000</div><div class="stat-lbl">Total Cost</div></div>
    <div class="card"><div class="stat-val" id="sFallback" style="font-size:15px;padding-top:6px;">-</div><div class="stat-lbl">Fallback Chain</div></div>
  </div>

  <div class="card">
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;">
      <div>
        <h2 style="margin:0 0 2px;">Reasoning / Thinking Effort</h2>
        <div id="reasonHint" style="font-size:12px;color:var(--muted);">Auto: lead agent / worker selects thinking level by task difficulty.</div>
      </div>
      <div id="reasonBtns" style="display:flex;gap:6px;flex-wrap:wrap;"></div>
    </div>
  </div>

  <div class="card">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;">
      <h2 style="margin:0;">1. Providers &amp; Live Connectivity</h2>
      <button class="btn primary" onclick="toggleForm('addProvForm')">+ Add Provider</button>
    </div>
    <div id="addProvForm" style="display:none;margin-bottom:12px;padding:12px;border:1px solid var(--card-border);border-radius:10px;background:rgba(255,255,255,0.02);">
      <div class="row" style="margin-bottom:8px;">
        <select id="pvPreset" onchange="applyProviderPreset()" style="min-width:190px;">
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
        <input id="pvName" placeholder="Name (e.g. openrouter)" style="width:140px;">
        <input id="pvUrl" placeholder="Base URL" style="flex:1;min-width:220px;" oninput="scheduleAutoFetchModels()" onblur="scheduleAutoFetchModels(true)">
        <input id="pvEnv" placeholder="API Key or env var (optional)" style="width:220px;" oninput="scheduleAutoFetchModels()" onblur="scheduleAutoFetchModels(true)">
        <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:4px;">
          <input type="checkbox" id="pvReq"> Key required
        </label>
      </div>
      <div class="row">
        <input id="pvModel" placeholder="Model ID (or fetch live)" style="flex:1;min-width:220px;">
        <input id="pvTimeout" type="number" min="10" max="900" placeholder="Timeout s (180)" title="Request timeout in seconds (default: 180)" style="width:130px;">
        <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:4px;">
          <input type="checkbox" id="pvLocal" onchange="togglePriceInputs()"> Local LLM (FREE)
        </label>
        <input id="pvInPrice" type="number" step="0.01" min="0" placeholder="In $/1M" title="Optional manual input cost per 1M tokens" style="width:95px;">
        <input id="pvOutPrice" type="number" step="0.01" min="0" placeholder="Out $/1M" title="Optional manual output cost per 1M tokens" style="width:95px;">
        <button class="btn" type="button" onclick="fetchPreviewModels()">Fetch Models</button>
        <select id="pvModelPick" style="display:none;max-width:280px;" onchange="if(this.value) document.getElementById('pvModel').value=this.value;"></select>
        <button class="btn primary" onclick="addProvider()">Save</button>
      </div>
      <div id="pvPreviewMsg" style="font-size:11.5px;color:var(--muted);margin-top:6px;"></div>
    </div>
    <div style="overflow-x:auto;">
      <table>
        <thead>
          <tr><th>Provider</th><th>Model</th><th>Key</th><th>Timeout</th><th>Status</th><th>Actions</th></tr>
        </thead>
        <tbody id="providersBody"></tbody>
      </table>
    </div>
  </div>

  <div class="card">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;">
      <h2 style="margin:0;">2. Active Model (Click to Switch)</h2>
      <span id="activeModelHint" style="font-size:11.5px;color:var(--muted);">Selected model is used for all delegated tasks</span>
    </div>
    <div class="grid" id="activeModelsGrid"></div>
  </div>

  <div class="card">
    <h2>Search &amp; Switch Model</h2>
    <div class="row">
      <select id="searchProv"></select>
      <input id="searchQ" placeholder="Search model (e.g. deepseek, qwen, llama)..." style="flex:1;min-width:200px;">
      <button class="btn primary" onclick="searchModels()">Search</button>
    </div>
    <div id="modelResults" class="model-results"></div>
  </div>

  <div class="card">
    <h2>Usage Breakdown</h2>
    <div id="usageBars" style="display:grid;gap:10px;font-size:12.5px;"></div>
  </div>

  <div class="card">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;">
      <h2 style="margin:0;">Platform Integrations (1-Click Setup)</h2>
      <span style="font-size:11.5px;color:var(--muted);">No CLI or JSON editing required</span>
    </div>
    <div id="integrationsGrid" class="grid"></div>
  </div>
</div>

<div id="toast" class="toast"></div>

<script>
let STATE = null;

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  setTimeout(() => el.classList.remove('show'), 2200);
}

async function api(path, body) {
  const opts = body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {};
  const r = await fetch(path, opts);
  return r.json();
}

function render(s) {
  STATE = s;
  document.getElementById('ver').textContent = 'v' + s.version;
  document.getElementById('cfgPath').textContent = s.config_file;

  const pill = document.getElementById('statePill');
  const sw = document.getElementById('enableSwitch');
  pill.textContent = s.enabled ? 'ACTIVE' : 'DISABLED';
  pill.className = 'pill ' + (s.enabled ? 'on' : 'off');
  sw.className = 'switch ' + (s.enabled ? 'on' : '');

  document.getElementById('sCalls').textContent = s.stats.total_calls;
  document.getElementById('sTokens').textContent = s.stats.total_tokens.toLocaleString('en-US');
  document.getElementById('sCost').textContent = '$' + Number(s.stats.total_cost).toFixed(4);
  document.getElementById('sFallback').textContent = (s.fallback_chain || []).join(' → ') || 'None';
  renderReasoning(s.default_reasoning_effort || 'auto');

  const amg = document.getElementById('activeModelsGrid');
  amg.innerHTML = '';
  const pvEntries = Object.entries(s.providers || {});
  const activeProv = s.default_provider || (pvEntries[0] ? pvEntries[0][0] : '');
  const activeHint = document.getElementById('activeModelHint');
  if (activeHint && activeProv && s.providers[activeProv]) {
    activeHint.textContent = `Active: ${activeProv} (${s.providers[activeProv].model})`;
  }
  if (!pvEntries.length) {
    amg.innerHTML = `<div style="color:var(--muted);font-size:12.5px;">No models yet. Add a provider above to select it here.</div>`;
  }
  pvEntries.forEach(([name, p]) => {
    const isAct = name === activeProv && !s.default_profile || (s.default_profile && s.profiles && s.profiles[s.default_profile] && s.profiles[s.default_profile].provider === name);
    const div = document.createElement('div');
    div.className = 'profile-card' + (isAct ? ' active' : '');
    div.onclick = async () => {
      const res = await api('/api/active', { provider: name });
      if (res.ok) {
        toast(`Active model set to '${name}' (${p.model})`);
        load();
      } else {
        toast(res.error || 'Error');
      }
    };
    const keyLbl = p.key_set ? 'key OK' : (p.requires_key ? 'key missing' : 'local / optional');
    div.innerHTML = `<div class="name"><span>${esc(name)}</span>${isAct ? '<span class="badge ok">ACTIVE</span>' : '<span style="font-size:11px;color:var(--muted)">click to use</span>'}</div>` +
      `<div class="model">${esc(p.model)}</div>` +
      `<div class="desc">${Number(p.timeout || 180)}s timeout · ${keyLbl}</div>`;
    amg.appendChild(div);
  });

  const pb = document.getElementById('providersBody');
  const sel = document.getElementById('searchProv');
  const prevSel = sel.value || s.default_provider;
  pb.innerHTML = '';
  sel.innerHTML = '';
  if (!pvEntries.length) {
    pb.innerHTML = `<tr><td colspan="6" style="color:var(--muted);">No providers yet. Click "+ Add Provider" to connect a local or cloud endpoint.</td></tr>`;
  }
  pvEntries.forEach(([name, p]) => {
    const opt = document.createElement('option');
    opt.value = name; opt.textContent = name;
    if (name === prevSel) opt.selected = true;
    sel.appendChild(opt);

    const keyBadge = p.key_set
      ? `<span class="badge ok">SET</span>`
      : (p.requires_key ? `<span class="badge err">${esc(p.api_key_env)}</span>` : `<span class="badge opt">optional</span>`);

    const tr = document.createElement('tr');
    const provTimeout = Number(p.timeout || 180);
    tr.innerHTML = `<td><strong>${esc(name)}</strong></td>` +
      `<td style="font-family:monospace;font-size:12px;">${esc(p.model)}</td>` +
      `<td>${keyBadge}</td>` +
      `<td class="timeout-cell"></td>` +
      `<td class="ping-cell"><span style="color:var(--muted)">—</span></td>` +
      `<td class="act-cell" style="display:flex;gap:6px;"></td>`;
    const timeoutCell = tr.querySelector('.timeout-cell');
    const tInput = document.createElement('input');
    tInput.type = 'number'; tInput.min = '10'; tInput.max = '900'; tInput.value = provTimeout;
    tInput.style.cssText = 'width:68px;padding:3px 6px;font-size:11.5px;';
    tInput.title = 'Timeout in seconds (for slow local LLM cold starts)';
    tInput.onchange = () => updateProviderTimeout(name, tInput.value);
    timeoutCell.appendChild(tInput);
    const pingCell = tr.querySelector('.ping-cell');
    const actCell = tr.querySelector('.act-cell');
    const bPing = document.createElement('button');
    bPing.className = 'btn'; bPing.textContent = 'Test';
    bPing.onclick = () => ping(name, pingCell);
    const bDel = document.createElement('button');
    bDel.className = 'btn'; bDel.textContent = 'Remove';
    bDel.onclick = () => deleteProvider(name);
    actCell.append(bPing, bDel);
    pb.appendChild(tr);
  });

  const ub = document.getElementById('usageBars');
  const models = s.stats.by_model || [];
  if (!models.length) {
    ub.innerHTML = `<div style="color:var(--muted)">No recorded calls yet.</div>`;
  } else {
    const maxTok = Math.max(...models.map(m => m.tokens), 1);
    ub.innerHTML = models.map(m => `
      <div>
        <div style="display:flex;justify-content:space-between;">
          <span><strong>${esc(m.key)}</strong> (${m.calls} calls)</span>
          <span style="color:var(--muted)">${m.tokens.toLocaleString('en-US')} tok · $${Number(m.cost).toFixed(4)}</span>
        </div>
        <div class="bar-bg"><div class="bar-fill" style="width:${Math.max(3, (m.tokens / maxTok) * 100)}%"></div></div>
      </div>`).join('');
  }
}

async function load() {
  const s = await api('/api/status');
  render(s);
  loadIntegrations();
}

async function loadIntegrations() {
  const grid = document.getElementById('integrationsGrid');
  if (!grid) return;
  try {
    const res = await api('/api/integrations');
    const items = res.integrations || [];
    grid.innerHTML = '';
    items.forEach(it => {
      const card = document.createElement('div');
      card.className = 'profile-card' + (it.connected ? ' active' : '');
      card.style.cursor = 'default';
      const badge = it.connected
        ? `<span class="badge ok">Connected</span>`
        : `<span class="badge opt">${it.detected ? 'Detected' : 'Not connected'}</span>`;
      const btn = document.createElement('button');
      btn.className = it.connected ? 'btn' : 'btn primary';
      btn.textContent = it.connected ? 'Disconnect' : 'Connect';
      btn.onclick = () => toggleIntegration(it.id, !it.connected);
      const subBadges = [
        `<span class="badge ${it.connected ? 'ok' : 'opt'}">MCP ${it.connected ? '✓' : '—'}</span>`,
        `<span class="badge ${it.skill_installed ? 'ok' : 'opt'}">Skill ${it.skill_installed ? '✓' : '—'}</span>`,
        `<span class="badge ${it.rules_installed ? 'ok' : 'opt'}">Rules ${it.rules_installed ? '✓' : '—'}</span>`,
      ].join(' ');
      card.innerHTML =
        `<div class="name"><span>${esc(it.name)}</span>${badge}</div>` +
        `<div style="display:flex;gap:6px;flex-wrap:wrap;margin:6px 0;">${subBadges}</div>` +
        `<div class="model" style="word-break:break-all;">${esc(it.config_path)}</div>` +
        `<div class="desc" style="margin-bottom:10px;">${esc(it.note)}</div>` +
        `<div class="int-actions" style="display:flex;gap:6px;flex-wrap:wrap;"></div>`;
      const actBox = card.querySelector('.int-actions');
      if (it.connected) {
        const syncBtn = document.createElement('button');
        syncBtn.className = 'btn primary';
        syncBtn.textContent = 'Sync';
        syncBtn.title = 'Refresh MCP config, Skill, and delegation rules';
        syncBtn.onclick = () => toggleIntegration(it.id, true);
        actBox.appendChild(syncBtn);
      }
      actBox.appendChild(btn);
      grid.appendChild(card);
    });
  } catch (e) {
    grid.innerHTML = `<div style="color:var(--muted);font-size:12px;">Could not load integrations status.</div>`;
  }
}

async function toggleIntegration(target, install) {
  const path = install ? '/api/integrations/install' : '/api/integrations/remove';
  const res = await api(path, { target });
  toast(res.ok ? (res.message || 'Updated!') : (res.error || 'Failed'));
  loadIntegrations();
}

document.getElementById('enableSwitch').onclick = async () => {
  const next = !STATE.enabled;
  await api('/api/toggle', { enabled: next });
  toast(next ? 'sidekick ENABLED' : 'sidekick DISABLED');
  load();
};

async function ping(name, cell) {
  cell.innerHTML = `<span style="color:var(--muted)">testing...</span>`;
  const res = await api('/api/check', { provider: name });
  if (res.ok) {
    cell.innerHTML = `<span class="badge ok">OK · ${res.latency_ms}ms · ${res.models_count} models</span>`;
  } else {
    cell.innerHTML = `<span class="badge err">ERROR${res.status ? ' ' + res.status : ''}</span>`;
  }
}

async function searchModels() {
  const prov = document.getElementById('searchProv').value;
  const q = document.getElementById('searchQ').value.trim();
  const box = document.getElementById('modelResults');
  box.innerHTML = `<div style="color:var(--muted);font-size:12px;">Searching...</div>`;
  const res = await api(`/api/models?provider=${encodeURIComponent(prov)}&q=${encodeURIComponent(q)}`);
  if (!res.ok) {
    box.innerHTML = `<div style="color:var(--danger);font-size:12px;">${esc(res.error)}</div>`;
    return;
  }
  if (!res.models.length) {
    box.innerHTML = `<div style="color:var(--muted);font-size:12px;">No matching models found.</div>`;
    return;
  }
  box.innerHTML = '';
  res.models.forEach(m => {
    const item = document.createElement('div');
    item.className = 'model-item';
    const span = document.createElement('span');
    span.style.fontFamily = 'monospace';
    span.textContent = m[0];
    const btn = document.createElement('button');
    btn.className = 'btn primary';
    btn.textContent = 'Select';
    btn.onclick = () => pickModel(prov, m[0]);
    item.append(span, btn);
    box.appendChild(item);
  });
}

async function pickModel(provider, model) {
  await api('/api/model', { provider, model });
  toast(`Set ${provider} model to '${model}'`);
  load();
}

const PROVIDER_PRESETS = {
  openrouter: { name: 'openrouter', url: 'https://openrouter.ai/api/v1', env: 'OPENROUTER_API_KEY', req: true },
  ollama:     { name: 'ollama',     url: 'http://localhost:11434/v1',  env: '',                   req: false },
  lmstudio:   { name: 'lmstudio',   url: 'http://localhost:1234/v1',   env: '',                   req: false },
  deepseek:   { name: 'deepseek',   url: 'https://api.deepseek.com/v1', env: 'DEEPSEEK_API_KEY',  req: true },
  openai:     { name: 'openai',     url: 'https://api.openai.com/v1',  env: 'OPENAI_API_KEY',     req: true },
  groq:       { name: 'groq',       url: 'https://api.groq.com/openai/v1', env: 'GROQ_API_KEY',   req: true },
  together:   { name: 'together',   url: 'https://api.together.xyz/v1', env: 'TOGETHER_API_KEY',  req: true },
  custom:     { name: '',           url: 'http://localhost:8000/v1',   env: '',                   req: false }
};

function applyProviderPreset() {
  const key = document.getElementById('pvPreset').value;
  const p = PROVIDER_PRESETS[key];
  if (!p) return;
  document.getElementById('pvName').value = p.name;
  document.getElementById('pvUrl').value = p.url;
  document.getElementById('pvEnv').value = p.env;
  document.getElementById('pvReq').checked = p.req;
  document.getElementById('pvModelPick').style.display = 'none';
  document.getElementById('pvPreviewMsg').textContent = p.req && p.env
    ? `Enter env var (${p.env}) or paste your API key, then click "Fetch Models".`
    : 'Local / custom mode. Paste an API key if required, then click "Fetch Models".';
}

let _autoFetchTimer = null;
let _lastPreviewKey = '';

function scheduleAutoFetchModels(immediate) {
  if (_autoFetchTimer) clearTimeout(_autoFetchTimer);
  const run = () => {
    const base_url = document.getElementById('pvUrl').value.trim();
    const api_key_env = document.getElementById('pvEnv').value.trim();
    if (!/^https?:\/\/\S+/i.test(base_url)) return;
    const key = base_url + '|' + api_key_env;
    if (key === _lastPreviewKey) return;
    fetchPreviewModels(true);
  };
  if (immediate) run();
  else _autoFetchTimer = setTimeout(run, 650);
}

async function fetchPreviewModels(auto) {
  const base_url = document.getElementById('pvUrl').value.trim();
  const api_key_env = document.getElementById('pvEnv').value.trim();
  const msg = document.getElementById('pvPreviewMsg');
  const sel = document.getElementById('pvModelPick');
  if (!base_url) { if (!auto) msg.textContent = 'Select a preset or enter Base URL first.'; return; }
  _lastPreviewKey = base_url + '|' + api_key_env;
  msg.textContent = 'Fetching models...';
  const res = await api('/api/models/preview', { base_url, api_key_env });
  if (!res.ok) {
    sel.style.display = 'none';
    if (auto) {
      msg.textContent = 'Could not auto-load models yet (add API key if required, or click Fetch Models).';
    } else {
      msg.textContent = 'Connection failed: ' + (res.error || 'unknown error');
    }
    return;
  }
  const models = res.models || [];
  sel.innerHTML = `<option value="">${models.length} models found — pick one...</option>` +
    models.map(m => `<option value="${esc(m[0])}">${esc(m[0])}</option>`).join('');
  sel.style.display = models.length ? 'inline-block' : 'none';
  if (models.length === 1) {
    document.getElementById('pvModel').value = models[0][0];
    sel.value = models[0][0];
    msg.textContent = `Auto-selected model: ${models[0][0]}`;
  } else {
    msg.textContent = `Loaded ${models.length} live models — pick one from the dropdown.`;
  }
}

async function fetchProfileModels() {
  const provider = document.getElementById('pfProv').value;
  const sel = document.getElementById('pfModelPick');
  if (!provider) return;
  sel.style.display = 'inline-block';
  sel.innerHTML = `<option value="">Loading...</option>`;
  const res = await api(`/api/models?provider=${encodeURIComponent(provider)}&q=`);
  if (!res.ok) {
    sel.innerHTML = `<option value="">Error: ${esc(res.error)}</option>`;
    return;
  }
  sel.innerHTML = `<option value="">${res.models.length} models — pick one...</option>` +
    res.models.map(m => `<option value="${esc(m[0])}">${esc(m[0])}</option>`).join('');
}

function renderReasoning(active) {
  const levels = [
    ['auto', 'Auto'],
    ['none', 'Off'],
    ['low', 'Low'],
    ['medium', 'Medium'],
    ['high', 'High'],
    ['max', 'Max']
  ];
  const hints = {
    auto: 'Auto: lead agent / worker selects thinking level by task difficulty.',
    none: 'Off: disables thinking for fastest responses (overrides agent).',
    low: 'Low: light reasoning for quick tasks (overrides agent).',
    medium: 'Medium: balanced reasoning (overrides agent).',
    high: 'High: deep reasoning for hard tasks (overrides agent).',
    max: 'Max: maximum reasoning effort (overrides agent).'
  };
  const wrap = document.getElementById('reasonBtns');
  if (!wrap) return;
  wrap.innerHTML = '';
  levels.forEach(([val, lbl]) => {
    const b = document.createElement('button');
    b.className = 'btn' + (val === active ? ' primary' : '');
    b.textContent = lbl;
    b.onclick = () => setReasoning(val);
    wrap.appendChild(b);
  });
  const hint = document.getElementById('reasonHint');
  if (hint) hint.textContent = hints[active] || hints.auto;
}

async function setReasoning(level) {
  const res = await api('/api/reasoning', { level });
  if (res.ok) {
    toast(`Reasoning effort set to '${level}'`);
    renderReasoning(res.default_reasoning_effort);
  } else {
    toast(res.error || 'Error');
  }
}

function toggleForm(id) {
  const el = document.getElementById(id);
  el.style.display = el.style.display === 'none' ? 'block' : 'none';
}

function togglePriceInputs() {
  const isLocal = document.getElementById('pvLocal').checked;
  document.getElementById('pvInPrice').style.display = isLocal ? 'none' : 'inline-block';
  document.getElementById('pvOutPrice').style.display = isLocal ? 'none' : 'inline-block';
}

async function addProvider() {
  const name = document.getElementById('pvName').value.trim();
  const base_url = document.getElementById('pvUrl').value.trim();
  const model = document.getElementById('pvModel').value.trim();
  const api_key_env = document.getElementById('pvEnv').value.trim();
  const requires_key = document.getElementById('pvReq').checked;
  const timeoutVal = document.getElementById('pvTimeout').value.trim();
  const timeout = timeoutVal ? Number(timeoutVal) : 180;
  const is_local = document.getElementById('pvLocal').checked;
  const inRaw = document.getElementById('pvInPrice').value.trim();
  const outRaw = document.getElementById('pvOutPrice').value.trim();
  const input_price_per_m = (!is_local && inRaw !== '') ? Number(inRaw) : null;
  const output_price_per_m = (!is_local && outRaw !== '') ? Number(outRaw) : null;
  if (!name || !base_url || !model) { toast('Name, Base URL, and Model are required'); return; }
  const res = await api('/api/provider/add', { name, base_url, model, api_key_env, requires_key, timeout, is_local, input_price_per_m, output_price_per_m });
  if (res.ok) {
    toast(`Added '${name}'`);
    document.getElementById('addProvForm').style.display = 'none';
    load();
  } else toast(res.error || 'Error');
}

async function updateProviderTimeout(name, val) {
  const timeout = Number(val);
  if (!Number.isFinite(timeout) || timeout < 10 || timeout > 900) {
    toast('Timeout must be between 10 and 900 seconds');
    load();
    return;
  }
  const res = await api('/api/provider/timeout', { name, timeout });
  if (res.ok) toast(`Timeout for '${name}' set to ${res.timeout}s`);
  else toast(res.error || 'Error');
}

async function deleteProvider(name) {
  if (!confirm(`Remove provider '${name}' and any profiles linked to it?`)) return;
  await api('/api/provider/delete', { name });
  toast(`Removed '${name}'`);
  load();
}

async function addProfile() {
  const name = document.getElementById('pfName').value.trim();
  const provider = document.getElementById('pfProv').value;
  const model = document.getElementById('pfModel').value.trim();
  const reasoning_effort = document.getElementById('pfReason').value;
  const description = document.getElementById('pfDesc').value.trim();
  if (!name || !provider || !model) { toast('Profile name, provider, and model are required'); return; }
  const res = await api('/api/profile/add', { name, provider, model, reasoning_effort, description });
  if (res.ok) {
    toast(`Added profile '${name}'`);
    document.getElementById('addProfileForm').style.display = 'none';
    load();
  } else toast(res.error || 'Error');
}

async function deleteProfile(name) {
  if (!confirm(`Remove profile '${name}'?`)) return;
  await api('/api/profile/delete', { name });
  toast(`Removed '${name}'`);
  load();
}

let _latestUpdate = null;
async function checkUpdates() {
  const btn = document.getElementById('updateBtn');
  if (!btn) return;
  if (_latestUpdate && _latestUpdate.update_available) {
    if (!confirm(`Update to v${_latestUpdate.latest}?`)) return;
    btn.textContent = 'Updating...';
    const r = await api('/api/update/apply', { zipball_url: _latestUpdate.zipball_url || '' });
    if (r.ok) {
      toast(`Updated to v${r.version || _latestUpdate.latest} — restart dashboard to reload.`);
      btn.textContent = 'Updated!';
      _latestUpdate = null;
    } else {
      toast(r.error || 'Update failed');
      btn.textContent = `↑ v${_latestUpdate.latest}`;
    }
    return;
  }
  btn.textContent = 'Checking...';
  const info = await api('/api/update/check', {});
  if (info && info.update_available) {
    _latestUpdate = info;
    btn.textContent = `↑ v${info.latest}`;
    btn.classList.add('primary');
    toast(`Update available: v${info.latest}`);
  } else if (info && info.ok !== false) {
    btn.textContent = 'Up to date';
    toast(`You are on the latest version (v${info.current || ''})`);
    setTimeout(() => { btn.textContent = '↑ Updates'; }, 2500);
  } else {
    btn.textContent = '↑ Updates';
    toast((info && info.error) || 'Update check failed');
  }
}

load();
</script>
</body>
</html>
"""


class DashboardHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, data: dict[str, Any], status: int = 200) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8"))

    def _own_hosts(self) -> set[str]:
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:  # browsers omit the default port
            hosts |= {"127.0.0.1", "localhost"}
        return hosts

    def _reject_untrusted(self, is_post: bool = False) -> bool:
        """Refuse DNS-rebinding and cross-site requests; True if a response was already sent."""
        hosts = self._own_hosts()
        origin = self.headers.get("Origin")
        status, error = 0, ""
        if self.headers.get("Host", "").strip().lower() not in hosts:
            status, error = 403, "Forbidden host"
        elif is_post and origin is not None and origin.strip().lower() not in {f"http://{h}" for h in hosts}:
            status, error = 403, "Forbidden origin"
        elif is_post and self.headers.get_content_type() != "application/json":
            status, error = 415, "Content-Type must be application/json"
        if not status:
            return False
        if is_post:
            # Drain a small body: closing with unread data can reset the connection before the reply arrives.
            length = self.headers.get("Content-Length", "")
            if length.isdecimal() and int(length) <= 1_000_000:
                self.rfile.read(int(length))
        self._send_json({"ok": False, "error": error}, status)
        return True

    def do_GET(self) -> None:
        if self._reject_untrusted():
            return
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            raw = DASHBOARD_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if parsed.path == "/api/status":
            provider = getattr(self.server, "active_tasks_provider", None)
            active = provider() if callable(provider) else None
            self._send_json(build_status_payload(active_tasks=active))
            return

        if parsed.path == "/api/integrations":
            self._send_json({"ok": True, "integrations": integrations.get_integrations_status()})
            return

        if parsed.path == "/api/models":
            qs = urllib.parse.parse_qs(parsed.query)
            prov = (qs.get("provider") or [""])[0]
            q = (qs.get("q") or [""])[0].lower().strip()
            cfg, _ = worker.load_config()
            p_cfg = (cfg.get("providers") or {}).get(prov)
            if not p_cfg:
                self._send_json({"ok": False, "error": f"Unknown provider: {prov}"}, 400)
                return
            try:
                all_models = worker.fetch_models(p_cfg, p_cfg.get("base_url", ""))
                filtered = [m for m in all_models if not q or q in m[0].lower() or q in m[1].lower()][:40]
                self._send_json({"ok": True, "models": filtered})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 502)
            return

        if parsed.path == "/api/integrations/install":
            res = integrations.install_integration(str(body.get("target", "")))
            self._send_json(res, 200 if res.get("ok") else 400)
            return

        if parsed.path == "/api/integrations/remove":
            res = integrations.remove_integration(str(body.get("target", "")))
            self._send_json(res, 200 if res.get("ok") else 400)
            return

        self._send_json({"error": "Not found"}, 404)

    def do_POST(self) -> None:
        if self._reject_untrusted(is_post=True):
            return
        parsed = urllib.parse.urlparse(self.path)
        body = self._read_json()
        cfg, cfg_path = worker.load_config()

        if parsed.path == "/api/reasoning":
            level = str(body.get("level", "auto")).strip().lower()
            allowed = ("auto", "none", "low", "medium", "high", "max")
            if level not in allowed:
                self._send_json({"ok": False, "error": f"Invalid level: {level}"}, 400)
                return
            cfg["default_reasoning_effort"] = level
            worker.save_config(cfg, cfg_path)
            self._send_json({"ok": True, "default_reasoning_effort": level})
            return

        if parsed.path == "/api/toggle":
            cfg["enabled"] = bool(body.get("enabled", True))
            worker.save_config(cfg, cfg_path)
            self._send_json({"ok": True, "enabled": cfg["enabled"]})
            return

        if parsed.path == "/api/active":
            prov = str(body.get("provider", "")).strip()
            if prov not in (cfg.get("providers") or {}):
                self._send_json({"ok": False, "error": f"Unknown provider: {prov}"}, 400)
                return
            cfg["default_provider"] = prov
            cfg["default_profile"] = ""
            worker.save_config(cfg, cfg_path)
            self._send_json({"ok": True, "default_provider": prov})
            return

        if parsed.path == "/api/profile":
            prof = str(body.get("profile", ""))
            if prof not in (cfg.get("profiles") or {}):
                self._send_json({"ok": False, "error": f"Unknown profile: {prof}"}, 400)
                return
            cfg["default_profile"] = prof
            cfg["default_provider"] = cfg["profiles"][prof].get("provider", cfg.get("default_provider"))
            worker.save_config(cfg, cfg_path)
            self._send_json({"ok": True, "default_profile": prof})
            return

        if parsed.path == "/api/model":
            prov = str(body.get("provider", ""))
            model = str(body.get("model", "")).strip()
            if prov not in (cfg.get("providers") or {}) or not model:
                self._send_json({"ok": False, "error": "Invalid provider or model"}, 400)
                return
            cfg["providers"][prov]["model"] = model
            for pinfo in (cfg.get("profiles") or {}).values():
                if pinfo.get("provider") == prov:
                    pinfo["model"] = model
            worker.save_config(cfg, cfg_path)
            self._send_json({"ok": True, "provider": prov, "model": model})
            return

        if parsed.path == "/api/check":
            prov = str(body.get("provider", ""))
            self._send_json(ping_provider(prov))
            return

        if parsed.path == "/api/models/preview":
            base_url = str(body.get("base_url", "")).strip().rstrip("/")
            api_key_env = str(body.get("api_key_env", "")).strip()
            if not base_url:
                self._send_json({"ok": False, "error": "Base URL is required"}, 400)
                return
            try:
                tmp_cfg = {"api_key_env": api_key_env}
                models = worker.fetch_models(tmp_cfg, base_url)[:100]
                self._send_json({"ok": True, "models": models})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 502)
            return

        if parsed.path == "/api/provider/add":
            name = str(body.get("name", "")).strip()
            base_url = str(body.get("base_url", "")).strip().rstrip("/")
            model = str(body.get("model", "")).strip()
            raw_key_or_env = str(body.get("api_key_env", "")).strip()
            requires_key = bool(body.get("requires_key", False))
            if not name or not base_url or not model:
                self._send_json({"ok": False, "error": "name, base_url, and model are required"}, 400)
                return
            provider_entry: dict[str, Any] = {
                "base_url": base_url,
                "model": model,
                "api_key_env": "",
                "requires_key": requires_key,
            }
            if raw_key_or_env:
                if worker.is_env_var_name(raw_key_or_env):
                    provider_entry["api_key_env"] = raw_key_or_env
                else:
                    provider_entry["api_key"] = worker.normalize_direct_key(raw_key_or_env)
            try:
                t_val = int(body.get("timeout") or 180)
            except (TypeError, ValueError):
                t_val = 180
            if 10 <= t_val <= 900 and t_val != 180:
                provider_entry["timeout"] = t_val
            if bool(body.get("is_local", False)):
                provider_entry["is_local"] = True
            else:
                in_p = body.get("input_price_per_m")
                out_p = body.get("output_price_per_m")
                if in_p is not None and str(in_p).strip() != "":
                    try:
                        provider_entry["input_price_per_m"] = float(in_p)
                    except (TypeError, ValueError):
                        pass
                if out_p is not None and str(out_p).strip() != "":
                    try:
                        provider_entry["output_price_per_m"] = float(out_p)
                    except (TypeError, ValueError):
                        pass
            cfg.setdefault("providers", {})[name] = provider_entry
            if not cfg.get("default_provider"):
                cfg["default_provider"] = name
            fb = cfg.setdefault("fallback_chain", [])
            if name not in fb:
                fb.append(name)
            worker.save_config(cfg, cfg_path)
            self._send_json({"ok": True, "name": name})
            return

        if parsed.path == "/api/provider/timeout":
            name = str(body.get("name", "")).strip()
            if name not in (cfg.get("providers") or {}):
                self._send_json({"ok": False, "error": f"Unknown provider: {name}"}, 404)
                return
            try:
                t_val = int(body.get("timeout", 180))
            except (TypeError, ValueError):
                self._send_json({"ok": False, "error": "Invalid timeout value"}, 400)
                return
            if not (10 <= t_val <= 900):
                self._send_json({"ok": False, "error": "Timeout must be between 10 and 900 seconds"}, 400)
                return
            cfg["providers"][name]["timeout"] = t_val
            worker.save_config(cfg, cfg_path)
            self._send_json({"ok": True, "name": name, "timeout": t_val})
            return

        if parsed.path == "/api/update/check":
            import mcp_server  # lazy import to avoid circular dependency
            res = mcp_server._check_github_update()
            self._send_json(res, 200 if res.get("ok", True) else 502)
            return

        if parsed.path == "/api/update/apply":
            import mcp_server  # lazy import to avoid circular dependency
            res = mcp_server._apply_github_update(str(body.get("zipball_url", "")).strip() or None)
            self._send_json(res, 200 if res.get("ok") else 500)
            return

        if parsed.path == "/api/provider/delete":
            name = str(body.get("name", "")).strip()
            if name in (cfg.get("providers") or {}):
                del cfg["providers"][name]
                cfg["fallback_chain"] = [x for x in cfg.get("fallback_chain", []) if x != name]
                if cfg.get("default_provider") == name:
                    cfg["default_provider"] = next(iter(cfg["providers"]), "")
                # Remove orphaned profiles linked to the deleted provider
                profs = cfg.get("profiles") or {}
                for pname in [k for k, v in profs.items() if v.get("provider") == name]:
                    del profs[pname]
                if cfg.get("default_profile") not in profs:
                    cfg["default_profile"] = next(iter(profs), "")
                worker.save_config(cfg, cfg_path)
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/profile/add":
            name = str(body.get("name", "")).strip()
            provider = str(body.get("provider", "")).strip()
            model = str(body.get("model", "")).strip()
            reasoning_effort = str(body.get("reasoning_effort", "auto")).strip()
            description = str(body.get("description", "")).strip()
            if not name or not provider or not model:
                self._send_json({"ok": False, "error": "name, provider, and model are required"}, 400)
                return
            cfg.setdefault("profiles", {})[name] = {
                "provider": provider,
                "model": model,
                "temperature": 0.2,
                "max_tokens": 16000,
                "reasoning_effort": reasoning_effort,
                "description": description,
            }
            if not cfg.get("default_profile"):
                cfg["default_profile"] = name
            worker.save_config(cfg, cfg_path)
            self._send_json({"ok": True, "name": name})
            return

        if parsed.path == "/api/profile/delete":
            name = str(body.get("name", "")).strip()
            if name in (cfg.get("profiles") or {}):
                del cfg["profiles"][name]
                if cfg.get("default_profile") == name:
                    cfg["default_profile"] = next(iter(cfg["profiles"]), "")
                worker.save_config(cfg, cfg_path)
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/integrations/install":
            res = integrations.install_integration(str(body.get("target", "")))
            self._send_json(res, 200 if res.get("ok") else 400)
            return

        if parsed.path == "/api/integrations/remove":
            res = integrations.remove_integration(str(body.get("target", "")))
            self._send_json(res, 200 if res.get("ok") else 400)
            return

        self._send_json({"error": "Not found"}, 404)


def find_free_port(preferred: int = 8787) -> int:
    for port in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return 0


_BG_SERVER_LOCK = threading.Lock()
_BG_SERVER: http.server.ThreadingHTTPServer | None = None
_BG_SERVER_URL: str | None = None


def ensure_background_server(
    preferred_port: int = 8787,
    active_tasks_provider: Any = None,
) -> str:
    """Start the local web dashboard on a daemon thread (or reuse if already running)."""
    global _BG_SERVER, _BG_SERVER_URL
    with _BG_SERVER_LOCK:
        if _BG_SERVER is not None and _BG_SERVER_URL:
            if active_tasks_provider is not None:
                setattr(_BG_SERVER, "active_tasks_provider", active_tasks_provider)
            return _BG_SERVER_URL
        port = find_free_port(preferred_port)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", port), DashboardHandler)
        if active_tasks_provider is not None:
            setattr(server, "active_tasks_provider", active_tasks_provider)
        url = f"http://127.0.0.1:{server.server_port}"
        t = threading.Thread(target=server.serve_forever, name="sidekick-dashboard", daemon=True)
        t.start()
        _BG_SERVER = server
        _BG_SERVER_URL = url
        return url


def stop_background_server() -> None:
    """Stop the background dashboard server if running (useful in tests)."""
    global _BG_SERVER, _BG_SERVER_URL
    with _BG_SERVER_LOCK:
        if _BG_SERVER is not None:
            _BG_SERVER.shutdown()
            _BG_SERVER.server_close()
            _BG_SERVER = None
            _BG_SERVER_URL = None


def open_app_window(url: str) -> None:
    """Try opening in Edge/Chrome --app mode for a clean desktop app feel, else default browser."""
    if os.name == "nt":
        candidates = [
            shutil.which("msedge"),
            shutil.which("chrome"),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        ]
        for exe in candidates:
            if exe and Path(exe).exists():
                subprocess.Popen([exe, f"--app={url}"])
                return
    webbrowser.open(url)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Launch the local web control panel for sidekick.")
    parser.add_argument("--port", type=int, default=8787, help="Preferred localhost port (default: 8787)")
    parser.add_argument("--no-open", action="store_true", help="Do not open browser automatically")
    args = parser.parse_args(argv)

    port = find_free_port(args.port)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), DashboardHandler)
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"Sidekick Control Panel running at {url} (Ctrl+C to stop)")
    if not args.no_open:
        open_app_window(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
