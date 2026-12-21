---
name: llm-worker
description: >-
  Delegate routine code writing, file editing, patching, refactoring,
  summarization, classification, brainstorming, or independent review to Local
  LLMs (Ollama, LM Studio) or OpenAI-compatible external APIs (OpenRouter,
  DeepSeek, OpenAI, Groq, Together) so Antigravity saves quota and focuses on
  planning and verification.
---

# LLM Worker Delegation Skill (`antigravity-llm-worker` v1.4.0)

Separate responsibilities cleanly:
- **Antigravity (Architect & Reviewer):** Plan, pick target files, pass minimal context, review diffs independently, run tests/builds, and own final quality.
- **Worker (`worker_ask` / `worker_edit` / `worker.py`):** Performs routine coding, patching, drafting, or review via your chosen Local LLM or OpenAI-compatible API.

API keys are read **only** from environment variables (`OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, `OPENAI_API_KEY`, `GROQ_API_KEY`, `TOGETHER_API_KEY`, optional `LOCAL_LLM_API_KEY`).

## Built-in MCP Tools
- `worker_dashboard` — opens the live visual side-pane control panel inside Antigravity.
- `worker_status` — returns active profile, provider, live running tasks, and usage stats.
- `worker_set_mode` — enable/disable worker or switch active profile/model.
- `worker_ask` — delegate questions, summaries, classification, brainstorming, or code review.
- `worker_edit` — create, edit, or patch (`patch: true`) files and return a unified diff.

## CLI Management (Optional)
```powershell
python "$env:USERPROFILE\.gemini\config\plugins\llm-worker\skills\llm-worker\worker.py" --status
python "$env:USERPROFILE\.gemini\config\plugins\llm-worker\skills\llm-worker\worker.py" --enable
python "$env:USERPROFILE\.gemini\config\plugins\llm-worker\skills\llm-worker\worker.py" --disable
python "$env:USERPROFILE\.gemini\config\plugins\llm-worker\skills\llm-worker\worker.py" --set-default-profile local
python "$env:USERPROFILE\.gemini\config\plugins\llm-worker\skills\llm-worker\worker.py" --menu
python "$env:USERPROFILE\.gemini\config\plugins\llm-worker\skills\llm-worker\worker.py" --ui
```

If `llm-worker` is disabled, `worker.py` exits with code `3` and Antigravity handles the task directly.

## Common CLI Tasks
```powershell
# Token-saving SEARCH/REPLACE patch on large files
python "$env:USERPROFILE\.gemini\config\plugins\llm-worker\skills\llm-worker\worker.py" `
  --profile coder --fallback --patch --backup `
  --file "app.py" --write "app.py" `
  --prompt "Add negative value validation in calculate_total()."

# Live streaming output for long generations
python "$env:USERPROFILE\.gemini\config\plugins\llm-worker\skills\llm-worker\worker.py" `
  --profile coder --stream --prompt "Write a concise Python retry decorator."

# Parallel batch jobs
python "$env:USERPROFILE\.gemini\config\plugins\llm-worker\skills\llm-worker\worker.py" `
  --batch "jobs.json" --workers 4

# Diagnostics, model search, and usage stats
python "$env:USERPROFILE\.gemini\config\plugins\llm-worker\skills\llm-worker\worker.py" --discover-models deepseek
python "$env:USERPROFILE\.gemini\config\plugins\llm-worker\skills\llm-worker\worker.py" --stats
```
