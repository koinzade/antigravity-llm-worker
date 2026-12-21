#!/usr/bin/env bash
# Safe macOS / Linux installer & updater for sidekick (Antigravity, Claude Code, OpenAI Codex)
# Preserves existing config.json, mcp_config.json, config.toml entries, and logs/.
# Usage:
#   ./install.sh                       # Default: Antigravity
#   ./install.sh --target claude       # Claude Code plugin
#   ./install.sh --target codex        # OpenAI Codex skill + config.toml
#   ./install.sh --target all          # Install/update all three
set -euo pipefail

REPO_URL="https://github.com/koinzade/sidekick.git"
TARGET="antigravity"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --target|-t)
      TARGET="${2:-}"
      shift 2
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

sync_repo() {
  local dest="$1"
  if [ -d "${dest}/.git" ]; then
    echo "Updating existing Sidekick in ${dest}..."
    git -C "${dest}" pull --ff-only
  else
    echo "Installing Sidekick into ${dest}..."
    mkdir -p "$(dirname "${dest}")"
    git clone "${REPO_URL}" "${dest}"
  fi
}

install_antigravity() {
  local plugin_dir="${HOME}/.gemini/config/plugins/sidekick"
  sync_repo "${plugin_dir}"

  local mcp_path="${plugin_dir}/mcp_config.json"
  if [ ! -f "${mcp_path}" ]; then
    sed "s|<USER_HOME>|${HOME}|g" "${plugin_dir}/mcp_config.example.json" > "${mcp_path}"
    echo "Created ${mcp_path}"
  else
    echo "Preserved existing ${mcp_path}"
  fi
  echo "Antigravity ready! Enable 'Sidekick' in Plugins Manager (or toggle Off -> On to reload)."
}

install_claude() {
  local plugin_dir="${HOME}/.claude/plugins/sidekick"
  sync_repo "${plugin_dir}"
  echo "Claude Code plugin ready at ${plugin_dir}"
  echo "  Load with: claude --plugin-dir \"${plugin_dir}\""
  echo "  Optional rules: append adapters/claude/CLAUDE.md to your CLAUDE.md."
}

install_codex() {
  local skill_dir="${HOME}/.agents/skills/sidekick"
  sync_repo "${skill_dir}"

  local codex_dir="${HOME}/.codex"
  local codex_cfg="${codex_dir}/config.toml"
  mkdir -p "${codex_dir}"

  if [ -f "${codex_cfg}" ] && grep -q '\[mcp_servers\.sidekick\]' "${codex_cfg}"; then
    echo "Preserved existing [mcp_servers.sidekick] in ${codex_cfg}"
  else
    cat >> "${codex_cfg}" <<EOF

[mcp_servers.sidekick]
command = "python3"
args = ["${skill_dir}/skills/sidekick/mcp_server.py"]
startup_timeout_sec = 15
tool_timeout_sec = 180

[mcp_servers.sidekick.env]
PYTHONUTF8 = "1"
PYTHONIOENCODING = "utf-8"
SIDEKICK_HOST = "codex"
EOF
    echo "Added [mcp_servers.sidekick] to ${codex_cfg}"
  fi
  echo "OpenAI Codex ready! Skill installed at ${skill_dir}"
}

case "${TARGET}" in
  antigravity) install_antigravity ;;
  claude)      install_claude ;;
  codex)       install_codex ;;
  all)         install_antigravity; install_claude; install_codex ;;
  *)
    echo "Invalid target '${TARGET}'. Use: antigravity | claude | codex | all" >&2
    exit 1
    ;;
esac
