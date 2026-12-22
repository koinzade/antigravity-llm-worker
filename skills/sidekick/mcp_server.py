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

MCP_APP_HTML = dashboard.load_ui("mcp")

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
            for pinfo in (cfg.get("profiles") or {}).values():
                if pinfo.get("provider") == pname:
                    pinfo["model"] = mname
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
            if cfg.get("default_profile") and cfg["default_profile"] not in profs:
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
            models = dashboard.filter_models(worker.fetch_models(p_cfg, base_url), str(args.get("q", "")), 100)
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
