#!/usr/bin/env bash
# Safe macOS / Linux installer & updater for antigravity-llm-worker
# Preserves existing config.json, mcp_config.json, and logs/.
set -euo pipefail

REPO_URL="https://github.com/koinzade/antigravity-llm-worker.git"
PLUGIN_DIR="${HOME}/.gemini/config/plugins/llm-worker"

if [ -d "${PLUGIN_DIR}/.git" ]; then
  echo "Updating existing LLM Worker plugin in ${PLUGIN_DIR}..."
  git -C "${PLUGIN_DIR}" pull --ff-only
else
  echo "Installing LLM Worker plugin into ${PLUGIN_DIR}..."
  mkdir -p "$(dirname "${PLUGIN_DIR}")"
  git clone "${REPO_URL}" "${PLUGIN_DIR}"
fi

MCP_PATH="${PLUGIN_DIR}/mcp_config.json"
if [ ! -f "${MCP_PATH}" ]; then
  sed "s|<USER_HOME>|${HOME}|g" "${PLUGIN_DIR}/mcp_config.example.json" > "${MCP_PATH}"
  echo "Created ${MCP_PATH}"
else
  echo "Preserved existing ${MCP_PATH}"
fi

echo ""
echo "Done! Enable 'LLM Worker' in Antigravity Plugins Manager (or toggle Off -> On to reload)."
