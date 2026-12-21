<p align="center">
  <img src="assets/logo.svg" alt="LLM Worker Logo" width="76" />
</p>

<h1 align="center">LLM Worker for Antigravity</h1>

<p align="center">
  <strong>Save your Antigravity quota by delegating routine coding, patching, summaries, and reviews to Local LLMs or any OpenAI-compatible API — with a live visual control panel built right into the side pane.</strong>
</p>

<p align="center">
  <a href="https://github.com/koinzade/antigravity-llm-worker/releases/latest">
    <img src="https://img.shields.io/badge/release-v1.4.1-38d39f?style=flat-square" alt="Release v1.4.1" />
  </a>
  <img src="https://img.shields.io/badge/dependencies-zero%20(Python%203.9%2B)-58a6ff?style=flat-square" alt="Zero dependencies" />
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-a78bfa?style=flat-square" alt="Cross-platform" />
  <a href="./LICENSE">
    <img src="https://img.shields.io/badge/license-MIT-f0b44c?style=flat-square" alt="MIT License" />
  </a>
  <a href="https://github.com/sponsors/koinzade">
    <img src="https://img.shields.io/badge/sponsor-%E2%99%A5-ea4aaa?style=flat-square" alt="Sponsor" />
  </a>
</p>

---

## What Is LLM Worker?

**LLM Worker** turns Antigravity into a smart **lead engineer + fast worker** team.

- **Antigravity** stays in charge of planning, architecture, critical reasoning, and final verification.
- **LLM Worker** handles the heavy, repetitive work — writing boilerplate, editing files, applying patches, summarizing logs, classifying text, brainstorming, and doing independent code reviews — using **your own Local LLM** (Ollama, LM Studio) or **low-cost OpenAI-compatible APIs** (OpenRouter, DeepSeek, OpenAI, Groq, Together).
- Every task, token count, speed (`tok/s`), and cost is tracked in real time inside Antigravity's built-in **side-pane dashboard**.

> **Result:** Faster iterations, lower quota burn, full control over which model does what, and zero external Python dependencies.

---

## Screenshots

### Detailed View — Live Charts, Model Breakdown & Task Log
Track every single call with 4 KPI cards, an **Input / Output donut chart**, a **stacked task token bar chart** (hover any bar for details), **per-model share bars**, and a complete **Recent Tasks** table.

![LLM Worker Detail View](assets/dashboard-detail.png)

### Simple View — Clean Overview & Quick Controls
Toggle to **Simple** anytime for a compact summary while managing providers, switching active profiles, toggling **ACTIVE / DISABLED**, or checking for updates.

![LLM Worker Simple View](assets/dashboard-simple.png)

---

## Key Features

- **Built-in Live Side-Pane Dashboard**
  - Auto-refreshes every 3 seconds (`● Live`) plus a manual **↻ Refresh** button.
  - **Live running-task banner** showing active `worker_ask` / `worker_edit` jobs in real time (non-blocking concurrent MCP server).
  - **Simple / Detail** view toggle (saved in `localStorage`), **Export CSV**, and **Clear Logs**.
  - Inline SVG charts — no CDNs, no Node build step, works offline.
- **In-Panel GitHub Update Checker**
  - Click **↑ Updates** directly inside the panel to check the latest GitHub release and install updates from the release archive with Zip Slip path validation.
  - Automatically **preserves** your personal `config.json`, `mcp_config.json`, and `logs/` usage history.
- **Zero Dependencies**
  - Pure Python 3.9+ standard library (`urllib`, `json`, `zipfile`, `threading`).
- **Multi-Provider & Model Profiles**
  - Supports **OpenRouter**, **Ollama (Local)**, **LM Studio (Local)**, **DeepSeek**, **OpenAI**, **Groq**, **Together AI**, or any custom OpenAI-compatible endpoint.
  - Switch between named profiles (`deepseek`, `local`, `fast`, etc.) or test connectivity directly from the panel.
- **Smart Delegation & Safety**
  - Search/Replace patch mode (`--patch`) for token-efficient edits on large files.
  - Parallel batch execution (`--batch`) and live SSE streaming (`--stream`).
  - API keys are read **strictly from environment variables** — never stored in this repo.
  - Antigravity independently reviews and verifies every worker output before accepting it.

---

## Quick Install

### One-Command Install (Recommended)

**Windows (PowerShell):**
```powershell
irm https://raw.githubusercontent.com/koinzade/antigravity-llm-worker/main/scripts/install.ps1 | iex
```

**macOS / Linux:**
```bash
curl -fsSL https://raw.githubusercontent.com/koinzade/antigravity-llm-worker/main/scripts/install.sh | bash
```

*(Both scripts automatically configure `mcp_config.json` and preserve existing `config.json` and `logs/` on re-runs.)*

### Manual Install

**Windows (PowerShell):**
```powershell
git clone https://github.com/koinzade/antigravity-llm-worker.git "$env:USERPROFILE\.gemini\config\plugins\llm-worker"
```

**macOS / Linux:**
```bash
git clone https://github.com/koinzade/antigravity-llm-worker.git ~/.gemini/config/plugins/llm-worker
```

Then copy `mcp_config.example.json` to `mcp_config.json` inside the plugin folder and replace `<USER_HOME>` with your home directory path.

### Set Your API Key (if using a cloud provider)

Set your provider's API key as an environment variable (for example `OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, `OPENAI_API_KEY`, or `GROQ_API_KEY`). Local providers like **Ollama** and **LM Studio** work without a key.

Then enable **LLM Worker** in Antigravity's **Plugins Manager** and open the side-pane dashboard to add your provider and active profile.

---

## Updating

You have two easy ways to update:

1. **From inside Antigravity:** Open the **LLM Worker** panel, click **↑ Updates**, then click **Install vX.Y.Z**. Your `config.json`, `mcp_config.json`, and `logs/` are preserved automatically. Toggle the plugin **Off → On** to reload.
2. **With Git:**
   ```bash
   cd ~/.gemini/config/plugins/llm-worker
   git pull
   ```

---

## Included Files

| Path | Purpose |
| :--- | :--- |
| `plugin.json` | Antigravity plugin manifest & metadata |
| `rules/AGENTS.md` | Automatic delegation & verification rules |
| `skills/llm-worker/SKILL.md` | Skill guide for CLI & MCP usage |
| `skills/llm-worker/worker.py` | Core zero-dependency LLM worker CLI |
| `skills/llm-worker/dashboard.py` | Stats aggregation & provider health checks |
| `skills/llm-worker/mcp_server.py` | MCP server + live visual side-pane UI |
| `mcp_config.example.json` | Portable template for MCP server config |
| `scripts/install.ps1`, `install.sh` | Safe cross-platform installer & updater scripts |
| `tests/test_worker.py` | Unit tests for core, patching, caching, and security |
| `assets/` | Logo and dashboard screenshots |
| `LICENSE` | MIT License |

## Running Tests

```bash
python -m unittest discover -s tests -v
```

---

## Support

If **LLM Worker** saved your Antigravity quota or sped up your workflow:

- ⭐ **Star the repository** to help other developers discover it
- ♥ **Sponsor development** via [GitHub Sponsors](https://github.com/sponsors/koinzade)
- Share feedback, bug reports, or ideas in [Issues](https://github.com/koinzade/antigravity-llm-worker/issues)
