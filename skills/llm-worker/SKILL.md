---
name: llm-worker
description: >-
  Delegate routine code writing, file editing, patching, refactoring,
  summarization, classification, brainstorming, or independent review to Local
  LLMs (Ollama, LM Studio) or OpenAI-compatible external APIs (OpenRouter,
  DeepSeek, OpenAI, Groq, Together) so Antigravity saves quota and focuses on
  planning and verification.
---

# LLM Worker Delegation Skill (`antigravity-llm-worker` v1.1.0)

Separate responsibilities cleanly:
- **Antigravity (Architect & Reviewer):** Plan, pick target files, give minimal context, review diffs independently, run tests/builds, and own final quality.
- **Worker (`worker.py`):** Performs routine/heavy coding, patching, drafting, or review via your chosen Local LLM or external API.

API keys are read **only** from environment variables (`OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, `OPENAI_API_KEY`, `GROQ_API_KEY`, `TOGETHER_API_KEY`, optional `LOCAL_LLM_API_KEY`).

## Management (Enable / Disable / Switch Models)
```powershell
python "$env:USERPROFILE\.gemini\config\skills\llm-worker\worker.py" --status
python "$env:USERPROFILE\.gemini\config\skills\llm-worker\worker.py" --enable
python "$env:USERPROFILE\.gemini\config\skills\llm-worker\worker.py" --disable
python "$env:USERPROFILE\.gemini\config\skills\llm-worker\worker.py" --set-default-profile local
python "$env:USERPROFILE\.gemini\config\skills\llm-worker\worker.py" --set-model openrouter deepseek/deepseek-v4.1-flash-1214
python "$env:USERPROFILE\.gemini\config\skills\llm-worker\worker.py" --menu   # interactive wizard
```

If `llm-worker` is disabled, `worker.py` exits with code `3` and Antigravity handles the task directly.

## Common Task Commands
```powershell
# Token-saving SEARCH/REPLACE patch on large files
python "$env:USERPROFILE\.gemini\config\skills\llm-worker\worker.py" `
  --profile coder --fallback --patch --backup `
  --file "app.py" --write "app.py" `
  --prompt "Add negative value validation in calculate_total()."

# Live streaming output for long generations
python "$env:USERPROFILE\.gemini\config\skills\llm-worker\worker.py" `
  --profile coder --stream --prompt "Write a concise Python retry decorator."

# Parallel batch jobs
python "$env:USERPROFILE\.gemini\config\skills\llm-worker\worker.py" `
  --batch "examples/batch-example.json" --workers 4

# Diagnostics, model search, and usage stats
python "$env:USERPROFILE\.gemini\config\skills\llm-worker\worker.py" --discover-models deepseek
python "$env:USERPROFILE\.gemini\config\skills\llm-worker\worker.py" --stats
```

## Optional Zero-Dependency MCP Server
Add `skills/llm-worker/mcp_server.py` to `~/.gemini/config/mcp_config.json` to expose native tools: `worker_status`, `worker_set_mode`, `worker_ask`, and `worker_edit`.
