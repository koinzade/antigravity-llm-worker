#!/usr/bin/env python3
"""
Zero-dependency local web dashboard for sidekick.
Serves the control panel (ui.html) on http://127.0.0.1:8787 (or next free port)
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


def load_ui(host: str) -> str:
    """Return the shared UI for ``host``: "web" (this server) or "mcp" (Antigravity side pane)."""
    return (SCRIPT_DIR / "ui.html").read_text(encoding="utf-8").replace("__SIDEKICK_HOST__", host, 1)


def filter_models(models: list[tuple[str, str]], query: str, limit: int) -> list[tuple[str, str]]:
    q = query.lower().strip()
    return [m for m in models if not q or q in m[0].lower() or q in m[1].lower()][:limit]


DASHBOARD_HTML = load_ui("web")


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
            q = (qs.get("q") or [""])[0]
            cfg, _ = worker.load_config()
            p_cfg = (cfg.get("providers") or {}).get(prov)
            if not p_cfg:
                self._send_json({"ok": False, "error": f"Unknown provider: {prov}"}, 400)
                return
            try:
                all_models = worker.fetch_models(p_cfg, p_cfg.get("base_url", ""))
                filtered = filter_models(all_models, q, 40)
                self._send_json({"ok": True, "models": filtered})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 502)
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

        if parsed.path == "/api/logs/clear":
            ok = clear_usage_logs()
            self._send_json({"ok": True} if ok else {"ok": False, "error": "Could not clear the usage log"}, 200 if ok else 500)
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
                models = filter_models(worker.fetch_models(tmp_cfg, base_url), str(body.get("q", "")), 100)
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
                if cfg.get("default_profile") and cfg["default_profile"] not in profs:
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
