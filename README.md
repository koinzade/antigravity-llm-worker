# antigravity-llm-worker

> **Save your Antigravity quota.** Keep planning, architecture, and verification in Antigravity — delegate heavy routine coding, patching, refactoring, summarization, classification, and review to **Local LLMs (Ollama, LM Studio)** or any **OpenAI-compatible API (OpenRouter, DeepSeek, OpenAI, Groq, Together)**.

---

## Features (v1.3.0)
- **Global English UI** — clean, English control panel, rules, and docs.
- **Live visual side-pane dashboard** — 4 KPI cards, inline SVG donut & stacked bar charts, model share bars, Simple/Detail toggle, 3s auto-refresh, and in-panel GitHub update check.
- **Zero dependencies** — pure Python 3.9+ stdlib (Windows, macOS, Linux).
- **Multi-provider** — `openrouter`, `ollama`, `lmstudio`, `deepseek`, `openai`, `groq`, `together`, `custom`.
- **Multi-model profiles** — `coder`, `fast`, `reasoner`, `local` (override anytime with `--model`).
- **Automatic fallback chain** — e.g. `ollama` → `openrouter` with `--fallback`.
- **Search/Replace patch mode (`--patch`)** — edit huge files with tiny token cost and zero truncation.
- **Live SSE streaming (`--stream`)** — watch long outputs arrive token by token.
- **Parallel batch mode (`--batch`)** — execute independent jobs concurrently (`--workers N`).
- **Optional MCP Server (`mcp_server.py`)** — zero-dependency stdio MCP tools (`worker_status`, `worker_set_mode`, `worker_ask`, `worker_edit`).
- **Easy Management** — `--menu` interactive wizard, `--enable` / `--disable`, `--status`, `--set-default-profile`, `--set-model`.
- **Reasoning model support** — `--reasoning-effort none|low|medium|high` + `--max-tokens` + truncation warning.
- **Usage & cost tracking (`--stats`)** — local JSONL log in user directory.
- **No secrets in repo** — API keys are read strictly from environment variables.

## Quick Install

### Windows (PowerShell)
```powershell
git clone https://github.com/koinzade/antigravity-llm-worker.git
cd antigravity-llm-worker
.\scripts\install.ps1 -Lang en   # or -Lang tr
```

### macOS / Linux
```bash
git clone https://github.com/koinzade/antigravity-llm-worker.git
cd antigravity-llm-worker
bash ./scripts/install.sh --lang en   # or --lang tr
```

## Manage, Switch Models, Enable / Disable (No JSON Editing!)

```bash
# Interactive management wizard
python ~/.gemini/config/skills/llm-worker/worker.py --menu

# Instant on/off switch
python ~/.gemini/config/skills/llm-worker/worker.py --status
python ~/.gemini/config/skills/llm-worker/worker.py --disable   # Antigravity handles everything directly
python ~/.gemini/config/skills/llm-worker/worker.py --enable

# Switch default profile or model
python ~/.gemini/config/skills/llm-worker/worker.py --set-default-profile local
python ~/.gemini/config/skills/llm-worker/worker.py --set-model openrouter deepseek/deepseek-v4.1-flash-1214

# Discover real model IDs on your provider
python ~/.gemini/config/skills/llm-worker/worker.py --discover-models qwen
```

## Usage Examples

```bash
# Token-saving SEARCH/REPLACE patch on large files
python ~/.gemini/config/skills/llm-worker/worker.py \
  --profile coder --fallback --patch --backup \
  --file app.py --write app.py \
  --prompt "Add negative value validation in calculate_total()."

# Live streaming output
python ~/.gemini/config/skills/llm-worker/worker.py \
  --profile coder --stream --prompt "Write a concise Python retry decorator."

# Parallel batch jobs
python ~/.gemini/config/skills/llm-worker/worker.py \
  --batch examples/batch-example.json --workers 4

# Cost & token stats
python ~/.gemini/config/skills/llm-worker/worker.py --stats
```

## Optional MCP Server (`mcp_config.json`)
Add this to `~/.gemini/config/mcp_config.json` to expose native tools in every chat:
```json
{
  "mcpServers": {
    "llm-worker": {
      "command": "python",
      "args": ["C:/Users/<YOU>/.gemini/config/skills/llm-worker/mcp_server.py"]
    }
  }
}
```

## Tests & Uninstall
```bash
python -m unittest discover -s tests -v
```
- Windows: `.\scripts\uninstall.ps1`
- macOS / Linux: `bash ./scripts/uninstall.sh`

## License
[MIT](./LICENSE)
