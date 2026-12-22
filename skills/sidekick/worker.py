#!/usr/bin/env python3
"""
sidekick (v1.4.0)
Zero-dependency CLI that delegates routine coding, refactoring, summarization,
classification, and review tasks from Antigravity to Local LLMs (Ollama, LM Studio)
or any OpenAI-compatible external API (OpenRouter, DeepSeek, OpenAI, Groq, Together).

v1.4.0 features:
  - --patch        Search/Replace block patching with CRLF/LF preservation
  - --stream       Live SSE streaming output for long generations
  - --batch        Parallel multi-task execution via ThreadPoolExecutor
  - --enable / --disable / --status   Instant on/off switch
  - --set-default-profile / --set-default-provider / --set-model
  - --menu / --ui  Interactive terminal wizard & local web dashboard
  - Atomic config writes, thread-safe usage logging, and estimated cost fallback

Security:
  - API keys are read strictly from environment variables.
  - Never hardcode, log, or print API keys.
  - Treat worker output as untrusted suggestions; verify diffs and run tests.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import difflib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

VERSION = "1.6.1"
_LOG_LOCK = threading.Lock()
_CONFIG_LOCK = threading.Lock()

# Approximate fallback pricing ($ per 1M input / output tokens) when a provider
# does not return usage.cost directly (OpenRouter returns exact cost natively).
ESTIMATED_PRICING: list[tuple[str, float, float]] = [
    ("deepseek-chat", 0.27, 1.10),
    ("deepseek-reasoner", 0.55, 2.19),
    ("deepseek-v4", 0.20, 0.80),
    ("gpt-4o-mini", 0.15, 0.60),
    ("gpt-4o", 2.50, 10.00),
    ("gpt-4.1-mini", 0.40, 1.60),
    ("gpt-4.1", 2.00, 8.00),
    ("o4-mini", 1.10, 4.40),
    ("o3-mini", 1.10, 4.40),
    ("llama-3.3-70b", 0.59, 0.79),
    ("llama-3.1-8b", 0.05, 0.08),
    ("qwen", 0.20, 0.60),
]
SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATHS = [
    SCRIPT_DIR / "config.json",
    SCRIPT_DIR.parent.parent / "config.json",
    SCRIPT_DIR.parent.parent / "config.example.json",
    SCRIPT_DIR / "config.example.json",
]
DEFAULT_LOG_PATH = Path(os.environ.get("SIDEKICK_LOG_PATH", str(SCRIPT_DIR / "logs" / "usage.jsonl")))
EXIT_DISABLED = 3

FALLBACK_CONFIG: dict[str, Any] = {
    "enabled": True,
    "default_provider": "openrouter",
    "default_profile": "coder",
    "fallback_chain": ["ollama", "openrouter"],
    "log_usage": True,
    "providers": {
        "openrouter": {
            "base_url": "https://openrouter.ai/api/v1",
            "model": "deepseek/deepseek-v4.1-flash-1214",
            "api_key_env": "OPENROUTER_API_KEY",
            "requires_key": True,
            "headers": {
                "HTTP-Referer": "https://github.com/koinzade/sidekick",
                "X-Title": "Antigravity Sidekick",
            },
        },
        "ollama": {
            "base_url": "http://localhost:11434/v1",
            "model": "qwen2.5-coder:7b",
            "api_key_env": "LOCAL_LLM_API_KEY",
            "requires_key": False,
        },
        "lmstudio": {
            "base_url": "http://localhost:1234/v1",
            "model": "local-model",
            "api_key_env": "LOCAL_LLM_API_KEY",
            "requires_key": False,
        },
        "deepseek": {
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key_env": "DEEPSEEK_API_KEY",
            "requires_key": True,
        },
    },
    "profiles": {
        "coder": {
            "provider": "openrouter",
            "model": "deepseek/deepseek-v4.1-flash-1214",
            "temperature": 0.2,
            "max_tokens": 16000,
            "reasoning_effort": "none",
            "description": "Fast, low-cost code writing and editing",
        },
        "fast": {
            "provider": "openrouter",
            "model": "deepseek/deepseek-v4.1-flash-1214",
            "temperature": 0.2,
            "max_tokens": 4096,
            "reasoning_effort": "none",
            "description": "Summaries, classification, and quick edits",
        },
        "reasoner": {
            "provider": "openrouter",
            "model": "deepseek/deepseek-v4.1-flash-1214",
            "temperature": 0.3,
            "max_tokens": 16000,
            "reasoning_effort": "medium",
            "description": "Independent code review, edge cases, and brainstorming",
        },
        "local": {
            "provider": "ollama",
            "model": "qwen2.5-coder:7b",
            "temperature": 0.2,
            "max_tokens": 8192,
            "description": "Private offline coding via local Ollama",
        },
    },
}


# ---------------------------------------------------------------------------
# Config & Persistence
# ---------------------------------------------------------------------------

def load_config(explicit_path: str | None = None) -> tuple[dict[str, Any], Path | None]:
    candidates: list[Path] = []
    if explicit_path:
        candidates.append(Path(explicit_path))
    env_cfg = os.environ.get("SIDEKICK_CONFIG")
    if env_cfg:
        candidates.append(Path(env_cfg))
    candidates.extend(DEFAULT_CONFIG_PATHS)

    for path in candidates:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            data.setdefault("enabled", True)
            return data, path
    return json.loads(json.dumps(FALLBACK_CONFIG)), None


def save_config(cfg: dict[str, Any], loaded_path: Path | None = None, explicit_path: str | None = None) -> Path:
    if explicit_path:
        target = Path(explicit_path)
    elif loaded_path and loaded_path.name != "config.example.json":
        target = loaded_path
    else:
        target = SCRIPT_DIR / "config.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"
    with _CONFIG_LOCK:
        fd, tmp_name = tempfile.mkstemp(prefix=".config_", suffix=".tmp", dir=str(target.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    return target


# ---------------------------------------------------------------------------
# Formatting, Patching & Diffs
# ---------------------------------------------------------------------------

def strip_code_fences(text: str) -> str:
    stripped = text.strip()
    match = re.match(r"^```[a-zA-Z0-9_+-]*\r?\n(.*?)\r?\n```$", stripped, re.DOTALL)
    if match:
        return match.group(1) + "\n"
    return text


PATCH_BLOCK_RE = re.compile(
    r"<<<<<<<\s*SEARCH\r?\n(.*?)\r?\n=======\r?\n(.*?)\r?\n>>>>>>>\s*REPLACE",
    re.DOTALL,
)


def parse_patch_blocks(text: str) -> list[tuple[str, str]]:
    """Parse <<<<<<< SEARCH / ======= / >>>>>>> REPLACE blocks."""
    cleaned = strip_code_fences(text)
    return [(m.group(1), m.group(2)) for m in PATCH_BLOCK_RE.finditer(cleaned)]


def apply_patch_blocks(original: str, blocks: list[tuple[str, str]]) -> tuple[str, int]:
    """Apply parsed search/replace blocks sequentially, preserving CRLF/LF line endings."""
    has_crlf = "\r\n" in original
    updated = original
    applied = 0
    for idx, (search, replace) in enumerate(blocks, start=1):
        if search in updated:
            updated = updated.replace(search, replace, 1)
            applied += 1
            continue
        # Fallback: normalize CRLF/LF for matching, then restore original line-ending style
        norm_orig = updated.replace("\r\n", "\n")
        norm_search = search.replace("\r\n", "\n")
        if norm_search in norm_orig:
            norm_replace = replace.replace("\r\n", "\n")
            norm_updated = norm_orig.replace(norm_search, norm_replace, 1)
            updated = norm_updated.replace("\n", "\r\n") if has_crlf else norm_updated
            applied += 1
            continue
        preview = search.splitlines()[0][:80] if search else "<empty>"
        raise ValueError(f"Patch block #{idx} did not match file content (starts with: {preview!r})")
    return updated, applied


def make_unified_diff(old_content: str, new_content: str, filename: str) -> str:
    diff = list(
        difflib.unified_diff(
            old_content.splitlines(keepends=True),
            new_content.splitlines(keepends=True),
            fromfile=f"a/{filename}",
            tofile=f"b/{filename}",
        )
    )
    return "".join(diff)


# ---------------------------------------------------------------------------
# HTTP, Headers & Usage Logging
# ---------------------------------------------------------------------------

def build_headers(provider_cfg: dict[str, Any], api_key: str) -> dict[str, str]:
    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": f"sidekick/{VERSION}",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    extra = provider_cfg.get("headers") or {}
    if isinstance(extra, dict):
        for k, v in extra.items():
            headers[str(k)] = str(v)
    return headers


_ENV_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def is_env_var_name(value: str) -> bool:
    """True for names like OPENROUTER_API_KEY, False for pasted keys such as gsk_abc123."""
    return bool(_ENV_VAR_RE.match(value)) and (value == value.upper() or value in os.environ)


def normalize_direct_key(value: str) -> str:
    """Strip whitespace and an optional leading 'Bearer ' prefix."""
    cleaned = value.strip()
    if cleaned.lower().startswith("bearer "):
        cleaned = cleaned[7:].strip()
    return cleaned


def get_api_key(provider_cfg: dict[str, Any]) -> tuple[str, str]:
    """Return (label_or_env_name, resolved_api_key).

    Supports:
    - direct ``api_key`` field in provider config
    - environment variable name in ``api_key_env`` (e.g. ``OPENROUTER_API_KEY``)
    - raw API key pasted into ``api_key_env`` (detected when it is not a valid env var name)
    """
    direct_key = normalize_direct_key(str(provider_cfg.get("api_key", "")))
    if direct_key:
        return "direct key", direct_key
    raw_env = str(provider_cfg.get("api_key_env", "")).strip()
    if not raw_env:
        return "", ""
    if is_env_var_name(raw_env):
        return raw_env, os.environ.get(raw_env, "").strip()
    return "direct key", normalize_direct_key(raw_env)


_CLOUD_PROVIDERS = ("openrouter", "openai", "deepseek", "groq", "together", "anthropic")


def estimate_cost(
    provider: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    reported_cost: Any,
    provider_cfg: dict[str, Any] | None = None,
) -> tuple[float, bool]:
    """Return (cost_usd, is_estimated).

    Priority:
    1. Provider manual pricing (input_price_per_m / output_price_per_m) -> estimated
    2. API-reported usage.cost (e.g. OpenRouter exact cost) -> exact
    3. Local/custom providers (anything not in _CLOUD_PROVIDERS) -> 0.0
    4. Known cloud providers fallback table -> estimated
    """
    if provider_cfg and provider_cfg.get("is_local") is True:
        return 0.0, False
    if provider_cfg:
        in_p = provider_cfg.get("input_price_per_m")
        out_p = provider_cfg.get("output_price_per_m")
        if in_p is not None or out_p is not None:
            try:
                in_rate = float(in_p or 0.0)
                out_rate = float(out_p or 0.0)
                if in_rate > 0 or out_rate > 0:
                    est = (prompt_tokens * in_rate + completion_tokens * out_rate) / 1_000_000.0
                    return round(est, 6), True
            except (TypeError, ValueError):
                pass
    if reported_cost is not None and float(reported_cost) > 0:
        return round(float(reported_cost), 6), False
    if (provider or "").lower() not in _CLOUD_PROVIDERS:
        return 0.0, False
    m_low = (model or "").lower()
    for needle, in_per_m, out_per_m in ESTIMATED_PRICING:
        if needle in m_low:
            est = (prompt_tokens * in_per_m + completion_tokens * out_per_m) / 1_000_000.0
            return round(est, 6), True
    return 0.0, False


def log_usage_entry(enabled: bool, entry: dict[str, Any], log_path: Path = DEFAULT_LOG_PATH) -> None:
    if not enabled:
        return
    try:
        with _LOG_LOCK:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def print_stats(log_path: Path = DEFAULT_LOG_PATH) -> int:
    if not log_path.exists():
        print(f"No usage log found yet at: {log_path}")
        return 0

    total_calls = 0
    total_prompt = 0
    total_completion = 0
    total_cost = 0.0
    by_provider: dict[str, dict[str, Any]] = {}

    for line in log_path.read_text(encoding="utf-8").splitlines():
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
        key = f"{rec.get('provider', '?')}/{rec.get('model', '?')}"
        bucket = by_provider.setdefault(key, {"calls": 0, "tokens": 0, "cost": 0.0})
        bucket["calls"] += 1
        bucket["tokens"] += p_tok + c_tok
        bucket["cost"] += cost
        total_prompt += p_tok
        total_completion += c_tok
        total_cost += cost

    print(f"Sidekick Usage Stats ({log_path})")
    print(f"  Total calls      : {total_calls}")
    print(f"  Prompt tokens    : {total_prompt:,}")
    print(f"  Completion tokens: {total_completion:,}")
    print(f"  Total tokens     : {total_prompt + total_completion:,}")
    print(f"  Recorded cost    : ${total_cost:.6f}")
    if by_provider:
        print("\nBy provider/model:")
        for key, b in sorted(by_provider.items(), key=lambda kv: kv[1]["calls"], reverse=True):
            print(f"  - {key}: {b['calls']} calls, {b['tokens']:,} tokens, ${b['cost']:.6f}")
    return 0


# ---------------------------------------------------------------------------
# Provider Discovery & Calls
# ---------------------------------------------------------------------------

def check_provider(name: str, p_cfg: dict[str, Any], base_url: str, model: str) -> int:
    env_name, api_key = get_api_key(p_cfg)
    requires_key = bool(p_cfg.get("requires_key", False))
    print(f"Provider : {name}")
    print(f"Base URL : {base_url}")
    print(f"Model    : {model}")
    print(f"Key Env  : {env_name or '(none)'} -> {'SET' if api_key else ('NOT SET (required)' if requires_key else 'NOT SET (optional)')}")

    req = urllib.request.Request(
        base_url.rstrip("/") + "/models",
        headers=build_headers(p_cfg, api_key),
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            count = len(data.get("data", [])) if isinstance(data, dict) else 0
            print(f"Status   : REACHABLE (HTTP {resp.status}, models listed: {count})")
            return 0
    except urllib.error.HTTPError as e:
        print(f"Status   : HTTP {e.code} ({e.reason})")
        return 1
    except Exception as e:
        print(f"Status   : UNREACHABLE ({e})")
        return 1


def fetch_models(p_cfg: dict[str, Any], base_url: str) -> list[tuple[str, str]]:
    _, api_key = get_api_key(p_cfg)
    req = urllib.request.Request(
        base_url.rstrip("/") + "/models",
        headers=build_headers(p_cfg, api_key),
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8")).get("data", [])
    return [(str(m.get("id", "")), str(m.get("name", ""))) for m in data]


def discover_models(name: str, p_cfg: dict[str, Any], base_url: str, query: str) -> int:
    try:
        models = fetch_models(p_cfg, base_url)
    except Exception as e:
        print(f"ERROR: Could not fetch models from {name} ({base_url}): {e}", file=sys.stderr)
        return 1

    q = query.lower().strip()
    matches = [(mid, mname) for mid, mname in models if not q or q in mid.lower() or q in mname.lower()]
    print(f"Found {len(matches)} model(s) on {name} matching '{query or '*'}':")
    for mid, mname in matches[:50]:
        print(f"  {mid}" + (f" | {mname}" if mname and mname != mid else ""))
    if len(matches) > 50:
        print(f"  ... ({len(matches) - 50} more)")
    return 0


def resolve_reasoning_effort(
    requested: str | None,
    prompt: str,
    write_path: str | None,
    patch_mode: bool,
) -> str | None:
    """Resolve 'auto' reasoning effort based on task type so users don't have to pick manually."""
    if not requested:
        return None
    if requested != "auto":
        return requested
    # When writing/patching code, Antigravity already did the planning -> fast & cheap
    if write_path or patch_mode:
        return "none"
    q = prompt.lower()
    review_keywords = (
        "review", "incele", "bug", "hata", "debug", "edge case", "security",
        "güvenlik", "analyze", "analiz", "compare", "karşılaştır", "why", "neden",
        "refactor", "architecture", "mimari", "brainstorm", "fikir", "audit", "denetle",
    )
    if any(k in q for k in review_keywords) or len(prompt) > 800:
        return "medium"
    return "none"


_REASONING_KEYS = ("reasoning_effort", "reasoning", "think")


def apply_reasoning_param(
    payload: dict[str, Any],
    provider_name: str,
    reasoning_effort: str | None,
) -> None:
    """Attach the provider-appropriate reasoning/thinking parameter."""
    if not reasoning_effort or reasoning_effort == "auto":
        return
    p_low = (provider_name or "").lower()
    if p_low == "openrouter":
        if reasoning_effort == "none":
            payload["reasoning"] = {"enabled": False}
        else:
            payload["reasoning"] = {"effort": reasoning_effort}
    elif p_low == "ollama":
        payload["think"] = reasoning_effort != "none"
    elif p_low == "openai":
        if reasoning_effort != "none":
            payload["reasoning_effort"] = reasoning_effort
    else:
        # OpenAI-compatible local/custom servers (vLLM, Basalt, LM Studio, DeepSeek, Groq, etc.)
        payload["reasoning_effort"] = reasoning_effort


def build_payload(
    model: str,
    system_prompt: str,
    user_content: str,
    temperature: float,
    max_tokens: int,
    provider_name: str,
    reasoning_effort: str | None,
    stream: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
    }
    if stream:
        payload["stream"] = True
    apply_reasoning_param(payload, provider_name, reasoning_effort)
    return payload


def call_chat_completion(
    provider_name: str,
    p_cfg: dict[str, Any],
    base_url: str,
    payload: dict[str, Any],
    timeout: int,
    stream_to_stderr: bool = False,
    stream_to_stdout: bool = False,
) -> tuple[dict[str, Any], float]:
    env_name, api_key = get_api_key(p_cfg)
    if p_cfg.get("requires_key", False) and not api_key:
        raise RuntimeError(f"missing env var '{env_name}' for provider '{provider_name}'")

    url = base_url.rstrip("/") + "/chat/completions"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=build_headers(p_cfg, api_key),
        method="POST",
    )
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if payload.get("stream"):
                chunks: list[str] = []
                finish_reason = None
                usage: dict[str, Any] = {}
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        evt = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    if evt.get("usage"):
                        usage = evt["usage"]
                    choices = evt.get("choices") or []
                    if not choices:
                        continue
                    c0 = choices[0]
                    if c0.get("finish_reason"):
                        finish_reason = c0["finish_reason"]
                    delta = (c0.get("delta") or {}).get("content")
                    if delta:
                        chunks.append(delta)
                        if stream_to_stdout:
                            sys.stdout.write(delta)
                            sys.stdout.flush()
                        elif stream_to_stderr:
                            sys.stderr.write(delta)
                            sys.stderr.flush()
                if stream_to_stdout or stream_to_stderr:
                    out_s = sys.stdout if stream_to_stdout else sys.stderr
                    out_s.write("\n")
                    out_s.flush()
                body = {
                    "choices": [{"message": {"content": "".join(chunks)}, "finish_reason": finish_reason}],
                    "usage": usage,
                }
            else:
                body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_text = e.read().decode("utf-8", errors="replace")
        has_reasoning = any(k in payload for k in _REASONING_KEYS)
        if e.code == 400 and has_reasoning:
            retry_payload = {k: v for k, v in payload.items() if k not in _REASONING_KEYS}
            return call_chat_completion(
                provider_name,
                p_cfg,
                base_url,
                retry_payload,
                timeout,
                stream_to_stderr=stream_to_stderr,
                stream_to_stdout=stream_to_stdout,
            )
        raise RuntimeError(f"HTTP {e.code} from {provider_name} ({url}): {err_text[:400]}") from e
    except Exception as e:
        raise RuntimeError(f"request failed for {provider_name} ({url}): {e}") from e
    elapsed = time.monotonic() - t0
    return body, elapsed


def resolve_candidates(
    cfg: dict[str, Any],
    provider_arg: str | None,
    profile_arg: str | None,
    use_fallback: bool,
) -> list[str]:
    providers = cfg.get("providers", {})
    profiles = cfg.get("profiles", {})
    first: str | None = None

    if provider_arg:
        first = provider_arg
    elif profile_arg and profile_arg in profiles:
        first = profiles[profile_arg].get("provider")
    elif cfg.get("default_profile") in profiles:
        first = profiles[cfg["default_profile"]].get("provider")
    else:
        first = cfg.get("default_provider")

    chain: list[str] = []
    if first:
        chain.append(first)
    if use_fallback:
        for p in cfg.get("fallback_chain", []):
            if p in providers and p not in chain:
                chain.append(p)
    return chain


# ---------------------------------------------------------------------------
# Single Task Execution (shared by CLI, Batch & MCP)
# ---------------------------------------------------------------------------

def run_task(
    cfg: dict[str, Any],
    prompt: str,
    files: list[str] | None = None,
    write_path: str | None = None,
    patch_mode: bool = False,
    dry_run: bool = False,
    backup: bool = False,
    provider_arg: str | None = None,
    profile_arg: str | None = None,
    model_arg: str | None = None,
    base_url_arg: str | None = None,
    system_arg: str | None = None,
    temperature_arg: float | None = None,
    max_tokens_arg: int | None = None,
    reasoning_effort_arg: str | None = None,
    timeout: int = 180,
    use_fallback: bool = False,
    stream: bool = False,
    no_log: bool = False,
    stream_to_stdout: bool = False,
) -> dict[str, Any]:
    if not cfg.get("enabled", True):
        return {
            "ok": False,
            "disabled": True,
            "exit_code": EXIT_DISABLED,
            "error": "sidekick is currently DISABLED. Handle this task directly in Antigravity (or run --enable).",
        }

    providers = cfg.get("providers", {})
    profiles = cfg.get("profiles", {})
    active_profile = (
        profiles.get(profile_arg or cfg.get("default_profile", ""), {})
        if not provider_arg
        else profiles.get(profile_arg or "", {})
    )
    candidates = resolve_candidates(cfg, provider_arg, profile_arg, use_fallback)
    if not candidates or candidates[0] not in providers:
        return {
            "ok": False,
            "exit_code": 2,
            "error": f"Unknown provider. Available: {', '.join(providers.keys())}",
        }

    primary_name = candidates[0]
    context_blocks = []
    for fpath in (files or []):
        p = Path(fpath)
        if not p.exists():
            return {"ok": False, "exit_code": 2, "error": f"Context file not found: {fpath}"}
        context_blocks.append(f"### File: {fpath}\n```\n{p.read_text(encoding='utf-8')}\n```")

    user_content = "\n\n".join(context_blocks) + "\n\n### Task\n" + prompt if context_blocks else prompt

    if patch_mode:
        default_system = (
            "You are a precise software engineering worker. "
            "Return ONLY one or more SEARCH/REPLACE blocks matching the exact existing lines in the file:\n"
            "<<<<<<< SEARCH\n<exact existing lines>\n=======\n<replacement lines>\n>>>>>>> REPLACE\n"
            "Do not include explanations or rewrite unchanged parts of the file."
        )
    elif write_path:
        default_system = (
            "You are a precise software engineering worker. "
            "When writing or editing a file, return ONLY the complete file content "
            "with no extra commentary or markdown explanations."
        )
    else:
        default_system = "You are a concise, precise software engineering assistant."

    system_prompt = system_arg or default_system
    temperature = temperature_arg if temperature_arg is not None else float(active_profile.get("temperature", 0.2))
    max_tokens = max_tokens_arg if max_tokens_arg is not None else int(active_profile.get("max_tokens", 16000))
    global_reasoning = str(cfg.get("default_reasoning_effort") or "auto").strip().lower()
    if global_reasoning and global_reasoning != "auto":
        raw_reasoning = global_reasoning
    else:
        raw_reasoning = reasoning_effort_arg or active_profile.get("reasoning_effort") or "auto"
    reasoning_effort = resolve_reasoning_effort(raw_reasoning, prompt, write_path, patch_mode)

    errors: list[str] = []
    chosen_provider = ""
    chosen_model = ""
    body: dict[str, Any] = {}
    elapsed = 0.0

    for cand_name in candidates:
        p_cfg = providers[cand_name]
        base_url = (base_url_arg or p_cfg.get("base_url", "")).rstrip("/")
        model = model_arg or (active_profile.get("model") if cand_name == primary_name else None) or p_cfg.get("model", "")
        prov_timeout = int(p_cfg.get("timeout") or 0)
        eff_timeout = prov_timeout if (prov_timeout > 0 and timeout == 180) else timeout
        payload = build_payload(model, system_prompt, user_content, temperature, max_tokens, cand_name, reasoning_effort, stream=stream)
        try:
            body, elapsed = call_chat_completion(
                cand_name,
                p_cfg,
                base_url,
                payload,
                eff_timeout,
                stream_to_stderr=stream and not stream_to_stdout,
                stream_to_stdout=stream and stream_to_stdout,
            )
            chosen_provider = cand_name
            chosen_model = model
            break
        except RuntimeError as e:
            errors.append(f"{cand_name}: {e}")
            if len(candidates) > 1:
                print(f"[worker] fallback triggered after {cand_name} failed ({e})", file=sys.stderr)

    if not chosen_provider:
        return {"ok": False, "exit_code": 1, "error": "All providers failed:\n  - " + "\n  - ".join(errors)}

    try:
        choice = body["choices"][0]
        output_text = choice["message"].get("content")
        finish_reason = choice.get("finish_reason")
    except (KeyError, IndexError, TypeError):
        return {"ok": False, "exit_code": 1, "error": f"Unexpected response structure:\n{json.dumps(body, indent=2)}"}

    usage = body.get("usage") or {}
    timings = body.get("timings") or {}
    p_tok = int(usage.get("prompt_tokens") or 0)
    c_tok = int(usage.get("completion_tokens") or 0)
    gen_tps = 0.0
    if isinstance(timings, dict) and timings.get("predicted_per_second"):
        try:
            gen_tps = round(float(timings["predicted_per_second"]), 1)
        except (TypeError, ValueError):
            gen_tps = 0.0
    chosen_cfg = providers.get(chosen_provider) or {}
    final_cost, cost_est = estimate_cost(
        chosen_provider, chosen_model, p_tok, c_tok, usage.get("cost"), provider_cfg=chosen_cfg
    )
    if chosen_cfg.get("is_local") is True:
        cost_source = "local"
    elif chosen_cfg.get("input_price_per_m") is not None or chosen_cfg.get("output_price_per_m") is not None:
        cost_source = "manual"
    elif usage.get("cost") is not None and float(usage.get("cost") or 0) > 0:
        cost_source = "api"
    elif (chosen_provider or "").lower() not in _CLOUD_PROVIDERS:
        cost_source = "local"
    elif cost_est:
        cost_source = "est"
    else:
        cost_source = "none"
    log_entry: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "provider": chosen_provider,
        "model": chosen_model,
        "profile": profile_arg or cfg.get("default_profile"),
        "prompt_tokens": p_tok,
        "completion_tokens": c_tok,
        "cost": final_cost,
        "cost_estimated": cost_est,
        "cost_source": cost_source,
        "elapsed_s": round(elapsed, 2),
        "finish_reason": finish_reason,
        "patch_mode": patch_mode,
        "wrote_file": bool(write_path and not dry_run),
        "target": Path(write_path).name if write_path else "",
    }
    if gen_tps > 0:
        log_entry["gen_tps"] = gen_tps
    log_usage_entry(enabled=bool(cfg.get("log_usage", True)) and not no_log, entry=log_entry)

    if not output_text:
        return {
            "ok": False,
            "exit_code": 1,
            "provider": chosen_provider,
            "model": chosen_model,
            "error": (
                f"Empty content from {chosen_provider}/{chosen_model} "
                f"(finish_reason={finish_reason}, usage={usage}). "
                f"Tip: try --reasoning-effort none or low, or raise --max-tokens."
            ),
        }

    warning = ""
    if finish_reason == "length":
        warning = (
            f"Output truncated (finish_reason=length, max_tokens={max_tokens}) "
            f"from {chosen_provider}/{chosen_model}. Consider using --patch for large files!"
        )

    result: dict[str, Any] = {
        "ok": True,
        "exit_code": 0,
        "provider": chosen_provider,
        "model": chosen_model,
        "elapsed_s": round(elapsed, 2),
        "usage": usage,
        "finish_reason": finish_reason,
        "warning": warning,
        "output": output_text,
        "diff": "",
        "applied_blocks": 0,
    }

    if write_path:
        target = Path(write_path)
        old_content = target.read_text(encoding="utf-8") if target.exists() else ""
        if patch_mode:
            if not target.exists():
                return {"ok": False, "exit_code": 2, "error": f"--patch requires existing file: {write_path}"}
            blocks = parse_patch_blocks(output_text)
            if not blocks:
                return {"ok": False, "exit_code": 1, "error": "No valid SEARCH/REPLACE patch blocks found in worker output.", "output": output_text}
            try:
                new_content, applied_count = apply_patch_blocks(old_content, blocks)
            except ValueError as e:
                return {"ok": False, "exit_code": 1, "error": str(e), "output": output_text}
            result["applied_blocks"] = applied_count
        else:
            new_content = strip_code_fences(output_text)

        diff_text = make_unified_diff(old_content, new_content, target.name)
        result["diff"] = diff_text
        if not dry_run:
            if backup and target.exists():
                backup_path = target.with_suffix(target.suffix + ".bak")
                shutil.copy2(target, backup_path)
                result["backup"] = str(backup_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(new_content, encoding="utf-8")

    return result


# ---------------------------------------------------------------------------
# Parallel Batch Execution
# ---------------------------------------------------------------------------

def run_batch(cfg: dict[str, Any], batch_path: str, max_workers: int, default_fallback: bool) -> int:
    if not cfg.get("enabled", True):
        print("[worker] disabled — handle tasks directly in Antigravity (or run --enable).", file=sys.stderr)
        return EXIT_DISABLED

    p = Path(batch_path)
    if not p.exists():
        print(f"ERROR: Batch file not found: {batch_path}", file=sys.stderr)
        return 2
    jobs = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(jobs, list) or not jobs:
        print("ERROR: Batch JSON must be a non-empty list of job objects.", file=sys.stderr)
        return 2

    def _exec(idx: int, job: dict[str, Any]) -> tuple[int, str, dict[str, Any]]:
        name = str(job.get("id") or f"job-{idx + 1}")
        files = job.get("files") or ([job["file"]] if job.get("file") else [])
        res = run_task(
            cfg=cfg,
            prompt=str(job.get("prompt", "")),
            files=files,
            write_path=job.get("write"),
            patch_mode=bool(job.get("patch", False)),
            dry_run=bool(job.get("dry_run", False)),
            backup=bool(job.get("backup", False)),
            provider_arg=job.get("provider"),
            profile_arg=job.get("profile"),
            model_arg=job.get("model"),
            temperature_arg=job.get("temperature"),
            max_tokens_arg=job.get("max_tokens"),
            reasoning_effort_arg=job.get("reasoning_effort"),
            use_fallback=bool(job.get("fallback", default_fallback)),
        )
        return idx, name, res

    print(f"[batch] Running {len(jobs)} job(s) with {max_workers} worker thread(s)...")
    results: list[tuple[int, str, dict[str, Any]]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_exec, i, j) for i, j in enumerate(jobs)]
        for fut in concurrent.futures.as_completed(futs):
            results.append(fut.result())

    results.sort(key=lambda x: x[0])
    failed = 0
    for _, name, res in results:
        if res["ok"]:
            tok = (res.get("usage") or {}).get("total_tokens", 0)
            print(f"  [OK]   {name} -> {res['provider']}/{res['model']} ({res['elapsed_s']}s, tokens={tok})")
            if res.get("diff"):
                print(res["diff"])
        else:
            failed += 1
            print(f"  [FAIL] {name} -> {res.get('error')}")
    print(f"[batch] Done: {len(results) - failed}/{len(results)} succeeded.")
    return 0 if failed == 0 else 1


# ---------------------------------------------------------------------------
# Status & Interactive Management Menu
# ---------------------------------------------------------------------------

def print_status(cfg: dict[str, Any], cfg_path: Path | None) -> int:
    enabled = cfg.get("enabled", True)
    def_prof = cfg.get("default_profile", "")
    def_prov = cfg.get("default_provider", "")
    prof_info = (cfg.get("profiles") or {}).get(def_prof, {})
    print(f"sidekick v{VERSION}")
    print(f"  State           : {'ENABLED' if enabled else 'DISABLED'}")
    print(f"  Config file     : {cfg_path or 'built-in defaults'}")
    print(f"  Default profile : {def_prof} (provider={prof_info.get('provider', def_prov)}, model={prof_info.get('model', '?')})")
    print(f"  Default provider: {def_prov}")
    print(f"  Fallback chain  : {', '.join(cfg.get('fallback_chain', [])) or '(none)'}")
    return 0


def run_menu(cfg: dict[str, Any], cfg_path: Path | None, explicit_path: str | None) -> int:
    while True:
        state = "ENABLED" if cfg.get("enabled", True) else "DISABLED"
        print("\n=== sidekick Management Menu ===")
        print(f"  Status   : {state}")
        print(f"  Defaults : profile={cfg.get('default_profile')} | provider={cfg.get('default_provider')}")
        print("  1) Toggle Enable / Disable")
        print("  2) Switch default profile")
        print("  3) Update a provider's default model")
        print("  4) Check provider connectivity & API keys")
        print("  5) Show usage & cost stats (--stats)")
        print("  0) Exit")
        try:
            choice = input("\nSelect: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0

        if choice == "0":
            return 0
        elif choice == "1":
            cfg["enabled"] = not cfg.get("enabled", True)
            saved = save_config(cfg, cfg_path, explicit_path)
            cfg_path = saved
            print(f"[ok] Status updated: {'ENABLED' if cfg['enabled'] else 'DISABLED'} ({saved})")
        elif choice == "2":
            profs = list((cfg.get("profiles") or {}).keys())
            for i, name in enumerate(profs, 1):
                p = cfg["profiles"][name]
                print(f"  {i}) {name}: {p.get('provider')}/{p.get('model')} — {p.get('description', '')}")
            sel = input("Profile number or name: ").strip()
            target = profs[int(sel) - 1] if sel.isdigit() and 1 <= int(sel) <= len(profs) else sel
            if target in profs:
                cfg["default_profile"] = target
                cfg["default_provider"] = cfg["profiles"][target].get("provider", cfg["default_provider"])
                cfg_path = save_config(cfg, cfg_path, explicit_path)
                print(f"[ok] Default profile set to '{target}'.")
            else:
                print("[warn] Invalid profile.")
        elif choice == "3":
            provs = list((cfg.get("providers") or {}).keys())
            for i, name in enumerate(provs, 1):
                print(f"  {i}) {name} (current: {cfg['providers'][name].get('model')})")
            sel = input("Provider number or name: ").strip()
            pname = provs[int(sel) - 1] if sel.isdigit() and 1 <= int(sel) <= len(provs) else sel
            if pname not in provs:
                print("[warn] Invalid provider.")
                continue
            new_model = input(f"New model ID for {pname}: ").strip()
            if new_model:
                cfg["providers"][pname]["model"] = new_model
                for pinfo in (cfg.get("profiles") or {}).values():
                    if pinfo.get("provider") == pname and pinfo.get("model") != new_model:
                        pinfo["model"] = new_model
                cfg_path = save_config(cfg, cfg_path, explicit_path)
                print(f"[ok] Updated {pname} model to '{new_model}'.")
        elif choice == "4":
            for pname, pinfo in (cfg.get("providers") or {}).items():
                check_provider(pname, pinfo, pinfo.get("base_url", ""), pinfo.get("model", ""))
                print()
        elif choice == "5":
            print_stats()
        else:
            print("Invalid choice.")


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="worker.py",
        description="Delegate coding and routine tasks to Local LLMs or OpenAI-compatible APIs.",
    )
    parser.add_argument("--version", action="version", version=f"sidekick {VERSION}")
    parser.add_argument("--config", help="Path to custom config JSON file")

    # Control / management commands
    parser.add_argument("--status", action="store_true", help="Show enabled state, active profile, and provider")
    parser.add_argument("--enable", action="store_true", help="Enable sidekick in config.json")
    parser.add_argument("--disable", action="store_true", help="Disable sidekick in config.json")
    parser.add_argument("--menu", action="store_true", help="Launch interactive management menu")
    parser.add_argument("--ui", action="store_true", help="Launch the local dark-glass web control panel")
    parser.add_argument("--set-default-profile", help="Set default profile in config.json")
    parser.add_argument("--set-default-provider", help="Set default provider in config.json")
    parser.add_argument("--set-model", nargs=2, metavar=("PROVIDER", "MODEL"), help="Update a provider's default model in config.json")

    # Execution options
    parser.add_argument("--provider", help="Provider name (openrouter, ollama, lmstudio, deepseek, openai, groq, together, custom)")
    parser.add_argument("--profile", help="Preset profile from config (coder, fast, reasoner, local)")
    parser.add_argument("--model", help="Override model ID")
    parser.add_argument("--base-url", help="Override API base URL")
    parser.add_argument("--prompt", help="Task prompt text")
    parser.add_argument("--prompt-file", help="Path to UTF-8 file containing the task prompt")
    parser.add_argument("--file", action="append", default=[], help="Context file path (repeatable)")
    parser.add_argument("--write", help="Write model output to file path and print unified diff")
    parser.add_argument("--patch", action="store_true", help="Use SEARCH/REPLACE patch blocks instead of rewriting whole file")
    parser.add_argument("--dry-run", "--diff-only", dest="dry_run", action="store_true", help="Preview diff without writing file")
    parser.add_argument("--backup", action="store_true", help="Create a .bak copy before overwriting an existing file")
    parser.add_argument("--stream", action="store_true", help="Stream tokens live via SSE")
    parser.add_argument("--batch", help="Path to JSON file containing parallel jobs")
    parser.add_argument("--workers", type=int, default=4, help="Parallel threads for --batch (default: 4)")
    parser.add_argument("--system", help="Custom system prompt")
    parser.add_argument("--temperature", type=float, help="Sampling temperature")
    parser.add_argument("--max-tokens", type=int, help="Maximum output tokens")
    parser.add_argument("--reasoning-effort", choices=["auto", "none", "low", "medium", "high", "max"], help="Reasoning effort hint (default: auto)")
    parser.add_argument("--timeout", type=int, default=180, help="HTTP timeout in seconds (default: 180)")
    parser.add_argument("--fallback", action="store_true", help="Enable automatic fallback chain from config")
    parser.add_argument("--no-log", action="store_true", help="Disable usage logging for this call")

    # Diagnostics
    parser.add_argument("--check", action="store_true", help="Check provider configuration and endpoint reachability")
    parser.add_argument("--discover-models", nargs="?", const="", default=None, help="Search available models on the provider")
    parser.add_argument("--list-providers", action="store_true", help="List configured providers")
    parser.add_argument("--list-profiles", action="store_true", help="List configured profiles")
    parser.add_argument("--stats", action="store_true", help="Print aggregated usage and cost stats")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg, cfg_path = load_config(args.config)
    providers = cfg.get("providers", {})
    profiles = cfg.get("profiles", {})

    # Management commands
    if args.enable:
        cfg["enabled"] = True
        saved = save_config(cfg, cfg_path, args.config)
        print(f"[ok] sidekick ENABLED ({saved})")
        return 0
    if args.disable:
        cfg["enabled"] = False
        saved = save_config(cfg, cfg_path, args.config)
        print(f"[ok] sidekick DISABLED ({saved}) — Antigravity will handle tasks directly.")
        return 0
    if args.set_default_profile:
        if args.set_default_profile not in profiles:
            print(f"ERROR: Unknown profile '{args.set_default_profile}'. Available: {', '.join(profiles.keys())}", file=sys.stderr)
            return 2
        cfg["default_profile"] = args.set_default_profile
        cfg["default_provider"] = profiles[args.set_default_profile].get("provider", cfg.get("default_provider"))
        saved = save_config(cfg, cfg_path, args.config)
        print(f"[ok] Default profile set to '{args.set_default_profile}' ({saved})")
        return 0
    if args.set_default_provider:
        if args.set_default_provider not in providers:
            print(f"ERROR: Unknown provider '{args.set_default_provider}'. Available: {', '.join(providers.keys())}", file=sys.stderr)
            return 2
        cfg["default_provider"] = args.set_default_provider
        saved = save_config(cfg, cfg_path, args.config)
        print(f"[ok] Default provider set to '{args.set_default_provider}' ({saved})")
        return 0
    if args.set_model:
        pname, mname = args.set_model
        if pname not in providers:
            print(f"ERROR: Unknown provider '{pname}'. Available: {', '.join(providers.keys())}", file=sys.stderr)
            return 2
        cfg["providers"][pname]["model"] = mname
        saved = save_config(cfg, cfg_path, args.config)
        print(f"[ok] Model for '{pname}' updated to '{mname}' ({saved})")
        return 0
    if args.ui:
        import dashboard
        return dashboard.main([])
    if args.menu:
        return run_menu(cfg, cfg_path, args.config)
    if args.status:
        return print_status(cfg, cfg_path)
    if args.stats:
        return print_stats()

    if args.list_providers:
        default_p = cfg.get("default_provider", "")
        print(f"Config: {cfg_path or 'built-in defaults'} (enabled={cfg.get('enabled', True)})")
        for name, info in providers.items():
            mark = " (default)" if name == default_p else ""
            env_name, val = get_api_key(info)
            req = "required" if info.get("requires_key") else "optional"
            key_state = "SET" if val else f"NOT SET ({req})"
            print(f"- {name}{mark}: model={info.get('model')} url={info.get('base_url')} key={env_name}:{key_state}")
        return 0

    if args.list_profiles:
        default_prof = cfg.get("default_profile", "")
        print(f"Config: {cfg_path or 'built-in defaults'} (enabled={cfg.get('enabled', True)})")
        for name, info in profiles.items():
            mark = " (default)" if name == default_prof else ""
            print(
                f"- {name}{mark}: provider={info.get('provider')} model={info.get('model')} "
                f"reasoning={info.get('reasoning_effort', 'default')} — {info.get('description', '')}"
            )
        return 0

    if args.batch:
        return run_batch(cfg, args.batch, args.workers, args.fallback)

    # Diagnostics
    active_profile = profiles.get(args.profile or cfg.get("default_profile", ""), {}) if not args.provider else profiles.get(args.profile or "", {})
    candidates = resolve_candidates(cfg, args.provider, args.profile, args.fallback)
    if not candidates or candidates[0] not in providers:
        print(f"ERROR: Unknown provider. Available: {', '.join(providers.keys())}", file=sys.stderr)
        return 2
    primary_name = candidates[0]
    primary_cfg = providers[primary_name]
    primary_url = (args.base_url or primary_cfg.get("base_url", "")).rstrip("/")
    primary_model = args.model or active_profile.get("model") or primary_cfg.get("model", "")

    if args.check:
        return check_provider(primary_name, primary_cfg, primary_url, primary_model)
    if args.discover_models is not None:
        return discover_models(primary_name, primary_cfg, primary_url, args.discover_models)

    # Task execution
    prompt_parts = []
    if args.prompt_file:
        prompt_parts.append(Path(args.prompt_file).read_text(encoding="utf-8"))
    if args.prompt:
        prompt_parts.append(args.prompt)
    task_prompt = "\n\n".join(p for p in prompt_parts if p).strip()
    if not task_prompt:
        print("ERROR: Provide --prompt, --prompt-file, --batch, or a management flag (--menu / --status / --check).", file=sys.stderr)
        return 2

    res = run_task(
        cfg=cfg,
        prompt=task_prompt,
        files=args.file,
        write_path=args.write,
        patch_mode=args.patch,
        dry_run=args.dry_run,
        backup=args.backup,
        provider_arg=args.provider,
        profile_arg=args.profile,
        model_arg=args.model,
        base_url_arg=args.base_url,
        system_arg=args.system,
        temperature_arg=args.temperature,
        max_tokens_arg=args.max_tokens,
        reasoning_effort_arg=args.reasoning_effort,
        timeout=args.timeout,
        use_fallback=args.fallback,
        stream=args.stream,
        no_log=args.no_log,
        stream_to_stdout=bool(args.stream and not args.write),
    )

    if not res["ok"]:
        print(f"ERROR: {res['error']}", file=sys.stderr)
        return int(res.get("exit_code", 1))

    if res.get("warning"):
        print(f"[worker] WARNING: {res['warning']}", file=sys.stderr)

    if args.write:
        action = "dry-run" if args.dry_run else ("patched" if args.patch else "wrote")
        extra = f", blocks={res['applied_blocks']}" if args.patch else ""
        if res.get("backup"):
            print(f"[worker] backup saved: {res['backup']}")
        print(f"[worker] {action} {args.write} via {res['provider']}/{res['model']} ({res['elapsed_s']}s{extra}, tokens: {res['usage']})")
        print(res["diff"] or "[worker] no changes (identical content)")
    elif not args.stream:
        print(res["output"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
