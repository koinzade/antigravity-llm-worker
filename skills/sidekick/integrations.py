#!/usr/bin/env python3
"""
Zero-dependency one-click platform integration manager for sidekick.
Safely connects / disconnects sidekick in:
  - Claude Code (Desktop & CLI): ~/.claude.json + ~/.claude/skills/sidekick/
  - OpenAI Codex (CLI & IDE):    ~/.codex/config.toml + ~/.agents/skills/sidekick/
  - Antigravity:                 ~/.gemini/config/plugins/sidekick/ (plugin files + mcp_config.json)

All functions accept an optional home_dir override for isolated unit testing.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SCRIPT_DIR.parent.parent
MCP_SERVER_PATH = SCRIPT_DIR / "mcp_server.py"
SKILL_MD_PATH = SCRIPT_DIR / "SKILL.md"
CLAUDE_RULES_PATH = PLUGIN_ROOT / "adapters" / "claude" / "CLAUDE.md"
AGENTS_RULES_PATH = PLUGIN_ROOT / "rules" / "AGENTS.md"

_RULES_START = "<!-- sidekick:start -->"
_RULES_END = "<!-- sidekick:end -->"
_RULES_BLOCK_RE = re.compile(
    r"\n*" + re.escape(_RULES_START) + r".*?" + re.escape(_RULES_END) + r"\n*",
    re.DOTALL,
)

_CODEX_SECTION_RE = re.compile(
    r"\n*\[mcp_servers\.sidekick\](?:(?!\n\[(?!mcp_servers\.sidekick\.)).)*",
    re.DOTALL,
)


def _python_cmd() -> str:
    exe = sys.executable or ("python" if os.name == "nt" else "python3")
    # The Windows launcher runs under pythonw.exe; agents need the console build for stdio.
    if Path(exe).name.lower() == "pythonw.exe" and Path(exe).with_name("python.exe").exists():
        return str(Path(exe).with_name("python.exe"))
    return exe


def _mcp_server_fwd() -> str:
    return str(MCP_SERVER_PATH).replace("\\", "/")


def _home(home_dir: Path | None = None) -> Path:
    return Path(home_dir) if home_dir is not None else Path.home()


def _load_json_dict(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _copy_skill(dest_dir: Path) -> None:
    if not SKILL_MD_PATH.exists():
        return
    dest_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SKILL_MD_PATH, dest_dir / "SKILL.md")


def _remove_skill(dest_dir: Path) -> None:
    skill_file = dest_dir / "SKILL.md"
    if skill_file.exists():
        skill_file.unlink()
    try:
        if dest_dir.exists() and not any(dest_dir.iterdir()):
            dest_dir.rmdir()
    except OSError:
        pass


def _has_rules_block(path: Path) -> bool:
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="replace")
    return _RULES_START in text and _RULES_END in text


def _upsert_rules_block(dest: Path, template_path: Path) -> None:
    if not template_path.exists():
        return
    body = template_path.read_text(encoding="utf-8").strip()
    block = f"{_RULES_START}\n{body}\n{_RULES_END}\n"
    dest.parent.mkdir(parents=True, exist_ok=True)
    existing = dest.read_text(encoding="utf-8", errors="replace") if dest.exists() else ""
    if _RULES_START in existing and _RULES_END in existing:
        updated = _RULES_BLOCK_RE.sub(f"\n\n{block}", existing).lstrip("\n")
    else:
        sep = "\n\n" if existing.strip() else ""
        updated = f"{existing.rstrip()}{sep}{block}"
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_text(updated, encoding="utf-8")
    os.replace(tmp, dest)


def _remove_rules_block(dest: Path) -> None:
    if not dest.exists():
        return
    existing = dest.read_text(encoding="utf-8", errors="replace")
    if _RULES_START not in existing:
        return
    cleaned = _RULES_BLOCK_RE.sub("\n\n", existing).strip()
    if cleaned:
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        tmp.write_text(cleaned + "\n", encoding="utf-8")
        os.replace(tmp, dest)
    else:
        dest.unlink()


def _claude_paths(home: Path) -> tuple[Path, Path, Path]:
    return home / ".claude.json", home / ".claude" / "skills" / "sidekick", home / ".claude" / "CLAUDE.md"


def _codex_paths(home: Path) -> tuple[Path, Path, Path]:
    return home / ".codex" / "config.toml", home / ".agents" / "skills" / "sidekick", home / ".codex" / "AGENTS.md"


def _antigravity_paths(home: Path) -> Path:
    return home / ".gemini" / "config" / "plugins" / "sidekick" / "mcp_config.json"


# What Antigravity needs to recognise the folder as a plugin. The server itself runs from PLUGIN_ROOT.
_ANTIGRAVITY_FILES = ("plugin.json", "assets/logo.svg", "rules/AGENTS.md", "skills/sidekick/SKILL.md")


def _antigravity_is_checkout(plugin_dir: Path) -> bool:
    """True if the plugin folder is a full copy of Sidekick, whose files are not ours to manage."""
    return (plugin_dir / ".git").exists() or plugin_dir.resolve() == PLUGIN_ROOT.resolve()


def _copy_antigravity_files(plugin_dir: Path) -> None:
    if _antigravity_is_checkout(plugin_dir):
        return
    for rel in _ANTIGRAVITY_FILES:
        dest = plugin_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PLUGIN_ROOT / rel, dest)


def _remove_antigravity_files(plugin_dir: Path) -> None:
    if _antigravity_is_checkout(plugin_dir):
        return
    for rel in _ANTIGRAVITY_FILES:
        (plugin_dir / rel).unlink(missing_ok=True)
    for sub in ("assets", "rules", "skills/sidekick", "skills"):
        try:
            (plugin_dir / sub).rmdir()  # only succeeds when empty
        except OSError:
            pass


def _codex_block() -> str:
    py = _python_cmd().replace("\\", "/")
    srv = _mcp_server_fwd()
    return (
        "[mcp_servers.sidekick]\n"
        f'command = "{py}"\n'
        f'args = ["{srv}"]\n'
        "startup_timeout_sec = 15\n"
        "tool_timeout_sec = 180\n"
        "\n"
        "[mcp_servers.sidekick.env]\n"
        'PYTHONUTF8 = "1"\n'
        'PYTHONIOENCODING = "utf-8"\n'
        'SIDEKICK_HOST = "codex"\n'
    )


def _strip_codex_block(text: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    skipping = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            header = stripped[1:-1].strip()
            if header == "mcp_servers.sidekick" or header.startswith("mcp_servers.sidekick."):
                skipping = True
                continue
            skipping = False
        if not skipping:
            out.append(line)
    cleaned = "\n".join(out).rstrip()
    return (cleaned + "\n") if cleaned else ""


def get_integrations_status(home_dir: Path | None = None) -> list[dict[str, Any]]:
    home = _home(home_dir)

    # Claude Code (Desktop & CLI)
    claude_cfg, claude_skill, claude_rules = _claude_paths(home)
    claude_data = _load_json_dict(claude_cfg)
    claude_connected = "sidekick" in (claude_data.get("mcpServers") or {})
    claude_detected = claude_cfg.exists() or (home / ".claude").exists()

    # OpenAI Codex (CLI & IDE)
    codex_cfg, codex_skill, codex_rules = _codex_paths(home)
    codex_text = codex_cfg.read_text(encoding="utf-8", errors="replace") if codex_cfg.exists() else ""
    codex_connected = "[mcp_servers.sidekick]" in codex_text
    codex_detected = codex_cfg.exists() or (home / ".codex").exists()

    # Antigravity
    ag_cfg = _antigravity_paths(home)
    ag_data = _load_json_dict(ag_cfg)
    ag_connected = "sidekick" in (ag_data.get("mcpServers") or {})
    ag_detected = (home / ".gemini" / "config").exists() or ag_cfg.parent.exists()

    return [
        {
            "id": "claude",
            "name": "Claude Code (Desktop & CLI)",
            "connected": claude_connected,
            "detected": claude_detected,
            "config_path": str(claude_cfg),
            "skill_installed": (claude_skill / "SKILL.md").exists(),
            "rules_installed": _has_rules_block(claude_rules),
            "note": "Installs MCP + Skill + CLAUDE.md delegation rules. Restart Claude after connecting.",
        },
        {
            "id": "codex",
            "name": "OpenAI Codex (CLI & IDE)",
            "connected": codex_connected,
            "detected": codex_detected,
            "config_path": str(codex_cfg),
            "skill_installed": (codex_skill / "SKILL.md").exists(),
            "rules_installed": _has_rules_block(codex_rules),
            "note": "Installs MCP + Skill + AGENTS.md delegation rules. Restart Codex after connecting.",
        },
        {
            "id": "antigravity",
            "name": "Antigravity",
            "connected": ag_connected,
            "detected": ag_detected,
            "config_path": str(ag_cfg),
            "skill_installed": all(
                (ag_cfg.parent / rel).exists() for rel in ("plugin.json", "skills/sidekick/SKILL.md")
            ),
            "rules_installed": (ag_cfg.parent / "rules" / "AGENTS.md").exists(),
            "note": "Uses built-in side-pane dashboard. Reload plugin after connecting.",
        },
    ]


def install_integration(target: str, home_dir: Path | None = None) -> dict[str, Any]:
    target = str(target or "").strip().lower()
    home = _home(home_dir)

    if target == "claude":
        cfg_path, skill_dir, rules_path = _claude_paths(home)
        data = _load_json_dict(cfg_path)
        servers = data.get("mcpServers")
        if not isinstance(servers, dict):
            servers = {}
        servers["sidekick"] = {
            "command": _python_cmd(),
            "args": [_mcp_server_fwd()],
            "env": {
                "PYTHONUTF8": "1",
                "PYTHONIOENCODING": "utf-8",
                "SIDEKICK_HOST": "claude",
            },
        }
        data["mcpServers"] = servers
        _save_json_atomic(cfg_path, data)
        _copy_skill(skill_dir)
        _upsert_rules_block(rules_path, CLAUDE_RULES_PATH)
        return {
            "ok": True,
            "target": "claude",
            "config_path": str(cfg_path),
            "message": "Connected to Claude Code (MCP + Skill + CLAUDE.md rules)! Restart Claude Desktop / CLI.",
        }

    if target == "codex":
        cfg_path, skill_dir, rules_path = _codex_paths(home)
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        existing = cfg_path.read_text(encoding="utf-8", errors="replace") if cfg_path.exists() else ""
        cleaned = _strip_codex_block(existing)
        new_text = (cleaned + "\n" if cleaned else "") + _codex_block()
        tmp = cfg_path.with_suffix(".toml.tmp")
        tmp.write_text(new_text, encoding="utf-8")
        os.replace(tmp, cfg_path)
        _copy_skill(skill_dir)
        _upsert_rules_block(rules_path, AGENTS_RULES_PATH)
        return {
            "ok": True,
            "target": "codex",
            "config_path": str(cfg_path),
            "message": "Connected to OpenAI Codex (MCP + Skill + AGENTS.md rules)! Restart Codex.",
        }

    if target == "antigravity":
        cfg_path = _antigravity_paths(home)
        data = _load_json_dict(cfg_path)
        servers = data.get("mcpServers")
        if not isinstance(servers, dict):
            servers = {}
        servers["sidekick"] = {
            "command": _python_cmd(),
            "args": [_mcp_server_fwd()],
            "env": {
                "PYTHONUTF8": "1",
                "PYTHONIOENCODING": "utf-8",
            },
        }
        data["mcpServers"] = servers
        _copy_antigravity_files(cfg_path.parent)
        _save_json_atomic(cfg_path, data)
        return {
            "ok": True,
            "target": "antigravity",
            "config_path": str(cfg_path),
            "message": "Connected to Antigravity! Toggle Sidekick Off -> On in Plugins Manager to reload.",
        }

    return {"ok": False, "error": f"Unknown integration target: {target}"}


def remove_integration(target: str, home_dir: Path | None = None) -> dict[str, Any]:
    target = str(target or "").strip().lower()
    home = _home(home_dir)

    if target == "claude":
        cfg_path, skill_dir, rules_path = _claude_paths(home)
        if cfg_path.exists():
            data = _load_json_dict(cfg_path)
            servers = data.get("mcpServers")
            if isinstance(servers, dict) and "sidekick" in servers:
                del servers["sidekick"]
                data["mcpServers"] = servers
                _save_json_atomic(cfg_path, data)
        _remove_skill(skill_dir)
        _remove_rules_block(rules_path)
        return {"ok": True, "target": "claude", "message": "Disconnected from Claude Code."}

    if target == "codex":
        cfg_path, skill_dir, rules_path = _codex_paths(home)
        if cfg_path.exists():
            existing = cfg_path.read_text(encoding="utf-8", errors="replace")
            cleaned = _strip_codex_block(existing)
            tmp = cfg_path.with_suffix(".toml.tmp")
            tmp.write_text(cleaned, encoding="utf-8")
            os.replace(tmp, cfg_path)
        _remove_skill(skill_dir)
        _remove_rules_block(rules_path)
        return {"ok": True, "target": "codex", "message": "Disconnected from OpenAI Codex."}

    if target == "antigravity":
        cfg_path = _antigravity_paths(home)
        if cfg_path.exists():
            data = _load_json_dict(cfg_path)
            servers = data.get("mcpServers")
            if isinstance(servers, dict) and "sidekick" in servers:
                del servers["sidekick"]
                data["mcpServers"] = servers
                _save_json_atomic(cfg_path, data)
        _remove_antigravity_files(cfg_path.parent)
        return {"ok": True, "target": "antigravity", "message": "Disconnected from Antigravity."}

    return {"ok": False, "error": f"Unknown integration target: {target}"}
