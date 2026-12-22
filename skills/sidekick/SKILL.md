---
name: sidekick
description: >-
  Delegate routine code writing, file editing, patching, refactoring,
  summarization, classification, brainstorming, or independent review to Local
  LLMs (Ollama, LM Studio) or OpenAI-compatible external APIs (OpenRouter,
  DeepSeek, OpenAI, Groq, Together) to save primary agent quota and focus on
  planning and verification. Works with Antigravity, Claude Code, and OpenAI Codex.
---

# Sidekick Delegation Skill (`sidekick` v1.6.0)

Separate responsibilities cleanly:
- **Lead Agent (Antigravity / Claude Code / Codex):** Plan, pick target files, pass minimal context, review diffs independently, run tests/builds, and own final quality.
- **Worker (`sidekick_ask` / `sidekick_edit` / `worker.py`):** Performs routine coding, patching, drafting, or review via your chosen Local LLM or OpenAI-compatible API.

API keys are read **only** from environment variables (`OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, `OPENAI_API_KEY`, `GROQ_API_KEY`, `TOGETHER_API_KEY`, optional `LOCAL_LLM_API_KEY`).

## Built-in MCP Tools
- `sidekick_dashboard` — opens the live visual control panel (built-in side pane in Antigravity; local web app window in Claude Code & Codex).
- `sidekick_status` — returns active profile, provider, live running tasks, and usage stats.
- `sidekick_set_mode` — enable/disable worker or switch active profile/model.
- `sidekick_ask` — delegate questions, summaries, classification, brainstorming, or code review.
- `sidekick_edit` — create, edit, or patch (`patch: true`) files and return a unified diff.

## CLI Management (Optional)
Run `worker.py` from your plugin installation directory:
```powershell
python "<PLUGIN_DIR>\skills\sidekick\worker.py" --status
python "<PLUGIN_DIR>\skills\sidekick\worker.py" --enable
python "<PLUGIN_DIR>\skills\sidekick\worker.py" --disable
python "<PLUGIN_DIR>\skills\sidekick\worker.py" --set-default-profile local
python "<PLUGIN_DIR>\skills\sidekick\worker.py" --menu
python "<PLUGIN_DIR>\skills\sidekick\worker.py" --ui
```

If `sidekick` is disabled, `worker.py` exits with code `3` and the lead agent handles the task directly.

## Common CLI Tasks
```powershell
# Token-saving SEARCH/REPLACE patch on large files
python "<PLUGIN_DIR>\skills\sidekick\worker.py" `
  --profile coder --fallback --patch --backup `
  --file "app.py" --write "app.py" `
  --prompt "Add negative value validation in calculate_total()."

# Live streaming output for long generations
python "<PLUGIN_DIR>\skills\sidekick\worker.py" `
  --profile coder --stream --prompt "Write a concise Python retry decorator."

# Parallel batch jobs
python "<PLUGIN_DIR>\skills\sidekick\worker.py" `
  --batch "jobs.json" --workers 4

# Diagnostics, model search, and usage stats
python "<PLUGIN_DIR>\skills\sidekick\worker.py" --discover-models deepseek
python "<PLUGIN_DIR>\skills\sidekick\worker.py" --stats
```
