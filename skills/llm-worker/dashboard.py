#!/usr/bin/env python3
"""
Zero-dependency local web dashboard for antigravity-llm-worker.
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
        }
    return {
        "version": worker.VERSION,
        "enabled": bool(cfg.get("enabled", True)),
        "config_file": str(cfg_path) if cfg_path else "built-in defaults",
        "default_profile": cfg.get("default_profile", ""),
        "default_provider": cfg.get("default_provider", ""),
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
<title>LLM Worker Control Panel</title>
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
      <div class="logo">LW</div>
      <div>
        <h1>antigravity-llm-worker <span id="ver" style="color:var(--muted);font-weight:500;font-size:12px;"></span></h1>
        <div class="sub" id="cfgPath">Loading...</div>
      </div>
    </div>
    <div class="toggle-wrap">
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
        <input id="pvUrl" placeholder="Base URL" style="flex:1;min-width:220px;">
        <input id="pvEnv" placeholder="API Key env (blank for local)" style="width:200px;">
        <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:4px;">
          <input type="checkbox" id="pvReq"> Key required
        </label>
      </div>
      <div class="row">
        <input id="pvModel" placeholder="Model ID (or fetch live)" style="flex:1;min-width:220px;">
        <button class="btn" type="button" onclick="fetchPreviewModels()">Fetch Models</button>
        <select id="pvModelPick" style="display:none;max-width:280px;" onchange="if(this.value) document.getElementById('pvModel').value=this.value;"></select>
        <button class="btn primary" onclick="addProvider()">Save</button>
      </div>
      <div id="pvPreviewMsg" style="font-size:11.5px;color:var(--muted);margin-top:6px;"></div>
    </div>
    <div style="overflow-x:auto;">
      <table>
        <thead>
          <tr><th>Provider</th><th>Model</th><th>Key</th><th>Status</th><th>Actions</th></tr>
        </thead>
        <tbody id="providersBody"></tbody>
      </table>
    </div>
  </div>

  <div class="card">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;">
      <h2 style="margin:0;">2. Profiles (Active Model for Antigravity)</h2>
      <button class="btn primary" onclick="toggleForm('addProfileForm')">+ Add Profile</button>
    </div>
    <div id="addProfileForm" style="display:none;margin-bottom:12px;padding:12px;border:1px solid var(--card-border);border-radius:10px;background:rgba(255,255,255,0.02);">
      <div class="row" style="margin-bottom:8px;">
        <input id="pfName" placeholder="Profile name (e.g. coder)" style="width:150px;">
        <select id="pfProv"></select>
        <input id="pfModel" placeholder="Model ID" style="flex:1;min-width:190px;">
        <button class="btn" type="button" onclick="fetchProfileModels()">Fetch Models</button>
        <select id="pfModelPick" style="display:none;max-width:260px;" onchange="if(this.value) document.getElementById('pfModel').value=this.value;"></select>
      </div>
      <div class="row">
        <select id="pfReason">
          <option value="auto" selected>reasoning: auto (recommended)</option>
          <option value="none">reasoning: none</option>
          <option value="low">reasoning: low</option>
          <option value="medium">reasoning: medium</option>
          <option value="high">reasoning: high</option>
        </select>
        <input id="pfDesc" placeholder="Short description" style="flex:1;min-width:160px;">
        <button class="btn primary" onclick="addProfile()">Save</button>
      </div>
    </div>
    <div class="grid" id="profilesGrid"></div>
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

  const pg = document.getElementById('profilesGrid');
  pg.innerHTML = '';
  const pfEntries = Object.entries(s.profiles || {});
  if (!pfEntries.length) {
    pg.innerHTML = `<div style="color:var(--muted);font-size:12.5px;">No profiles yet. Click "+ Add Profile" to create one.</div>`;
  }
  pfEntries.forEach(([name, p]) => {
    const div = document.createElement('div');
    div.className = 'profile-card' + (name === s.default_profile ? ' active' : '');
    div.onclick = async () => {
      await api('/api/profile', { profile: name });
      toast(`Active profile set to '${name}'`);
      load();
    };
    const delBtn = document.createElement('button');
    delBtn.className = 'btn';
    delBtn.style.cssText = 'padding:2px 6px;font-size:10px;';
    delBtn.textContent = 'Remove';
    delBtn.onclick = (e) => { e.stopPropagation(); deleteProfile(name); };
    div.innerHTML = `<div class="name"><span>${esc(name)}</span><span class="pf-right" style="display:flex;gap:6px;align-items:center;"><span style="font-size:11px;color:var(--muted)">${esc(p.provider)}</span></span></div>` +
      `<div class="model">${esc(p.model)}</div>` +
      `<div class="desc">${esc(p.description || '')}</div>`;
    div.querySelector('.pf-right').appendChild(delBtn);
    pg.appendChild(div);
  });

  const pb = document.getElementById('providersBody');
  const sel = document.getElementById('searchProv');
  const pfSel = document.getElementById('pfProv');
  const prevSel = sel.value || s.default_provider;
  pb.innerHTML = '';
  sel.innerHTML = '';
  pfSel.innerHTML = '';
  const pvEntries = Object.entries(s.providers || {});
  if (!pvEntries.length) {
    pb.innerHTML = `<tr><td colspan="5" style="color:var(--muted);">No providers yet. Click "+ Add Provider" to connect a local or cloud endpoint.</td></tr>`;
  }
  pvEntries.forEach(([name, p]) => {
    const opt = document.createElement('option');
    opt.value = name; opt.textContent = name;
    if (name === prevSel) opt.selected = true;
    sel.appendChild(opt);
    pfSel.appendChild(opt.cloneNode(true));

    const keyBadge = p.key_set
      ? `<span class="badge ok">SET</span>`
      : (p.requires_key ? `<span class="badge err">${esc(p.api_key_env)}</span>` : `<span class="badge opt">optional</span>`);

    const tr = document.createElement('tr');
    tr.innerHTML = `<td><strong>${esc(name)}</strong></td>` +
      `<td style="font-family:monospace;font-size:12px;">${esc(p.model)}</td>` +
      `<td>${keyBadge}</td>` +
      `<td class="ping-cell"><span style="color:var(--muted)">—</span></td>` +
      `<td class="act-cell" style="display:flex;gap:6px;"></td>`;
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
}

document.getElementById('enableSwitch').onclick = async () => {
  const next = !STATE.enabled;
  await api('/api/toggle', { enabled: next });
  toast(next ? 'llm-worker ENABLED' : 'llm-worker DISABLED');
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
    ? `Environment variable: ${p.env} (click "Fetch Models" to load live list)`
    : 'Local / keyless mode. Start your server and click "Fetch Models".';
}

async function fetchPreviewModels() {
  const base_url = document.getElementById('pvUrl').value.trim();
  const api_key_env = document.getElementById('pvEnv').value.trim();
  const msg = document.getElementById('pvPreviewMsg');
  const sel = document.getElementById('pvModelPick');
  if (!base_url) { msg.textContent = 'Select a preset or enter Base URL first.'; return; }
  msg.textContent = 'Fetching models...';
  const res = await api('/api/models/preview', { base_url, api_key_env });
  if (!res.ok) {
    sel.style.display = 'none';
    msg.textContent = 'Connection failed: ' + (res.error || 'unknown error');
    return;
  }
  sel.innerHTML = `<option value="">${res.models.length} models found — pick one...</option>` +
    res.models.map(m => `<option value="${esc(m[0])}">${esc(m[0])}</option>`).join('');
  sel.style.display = 'inline-block';
  msg.textContent = `Loaded ${res.models.length} live models.`;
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

function toggleForm(id) {
  const el = document.getElementById(id);
  el.style.display = el.style.display === 'none' ? 'block' : 'none';
}

async function addProvider() {
  const name = document.getElementById('pvName').value.trim();
  const base_url = document.getElementById('pvUrl').value.trim();
  const model = document.getElementById('pvModel').value.trim();
  const api_key_env = document.getElementById('pvEnv').value.trim();
  const requires_key = document.getElementById('pvReq').checked;
  if (!name || !base_url || !model) { toast('Name, Base URL, and Model are required'); return; }
  const res = await api('/api/provider/add', { name, base_url, model, api_key_env, requires_key });
  if (res.ok) {
    toast(`Added '${name}'`);
    document.getElementById('addProvForm').style.display = 'none';
    load();
  } else toast(res.error || 'Error');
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

    def do_GET(self) -> None:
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
            self._send_json(build_status_payload())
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

        self._send_json({"error": "Not found"}, 404)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        body = self._read_json()
        cfg, cfg_path = worker.load_config()

        if parsed.path == "/api/toggle":
            cfg["enabled"] = bool(body.get("enabled", True))
            worker.save_config(cfg, cfg_path)
            self._send_json({"ok": True, "enabled": cfg["enabled"]})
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
            api_key_env = str(body.get("api_key_env", "")).strip()
            requires_key = bool(body.get("requires_key", False))
            if not name or not base_url or not model:
                self._send_json({"ok": False, "error": "name, base_url, and model are required"}, 400)
                return
            cfg.setdefault("providers", {})[name] = {
                "base_url": base_url,
                "model": model,
                "api_key_env": api_key_env,
                "requires_key": requires_key,
            }
            if not cfg.get("default_provider"):
                cfg["default_provider"] = name
            fb = cfg.setdefault("fallback_chain", [])
            if name not in fb:
                fb.append(name)
            worker.save_config(cfg, cfg_path)
            self._send_json({"ok": True, "name": name})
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

        self._send_json({"error": "Not found"}, 404)


def find_free_port(preferred: int = 8787) -> int:
    for port in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return 0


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


def main() -> int:
    parser = argparse.ArgumentParser(description="Launch the local web control panel for antigravity-llm-worker.")
    parser.add_argument("--port", type=int, default=8787, help="Preferred localhost port (default: 8787)")
    parser.add_argument("--no-open", action="store_true", help="Do not open browser automatically")
    args = parser.parse_args()

    port = find_free_port(args.port)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), DashboardHandler)
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"LLM Worker Control Panel running at {url} (Ctrl+C to stop)")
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
