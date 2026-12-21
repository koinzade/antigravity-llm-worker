<p align="center">
  <img src="assets/logo.svg" width="84" alt="Sidekick Logo" />
</p>

<h1 align="center">Sidekick</h1>

<p align="center">
  <strong>Multi-Model Worker for AI Agents</strong><br/>
  Works with <strong>Antigravity</strong>, <strong>Claude Code</strong>, <strong>OpenAI Codex</strong>, and any local or cloud OpenAI-compatible endpoint.
</p>

<p align="center">
  <img src="assets/dashboard-simple.png" width="48%" alt="Sidekick Simple View" />
  <img src="assets/dashboard-detail.png" width="48%" alt="Sidekick Detail View" />
</p>

---

## Why Sidekick?

Your primary coding agent (**Antigravity**, **Claude Code**, or **Codex**) is great at planning, architecture, and verification — but using it for every routine edit, summary, translation, or review burns quota fast.

**Sidekick** lets your lead agent keep control of quality while delegating routine work to:
- **Local LLMs** — Ollama, LM Studio, vLLM, Basalt, llama.cpp *(FREE, private, zero API cost)*
- **Cloud APIs** — OpenRouter, DeepSeek, OpenAI, Groq, Together AI, or any custom OpenAI-compatible URL

---

## How It Works (Automatic vs Manual)

### 1. Automatic Delegation (Zero Setup After Install)
You don't need to remember any special commands. Once installed, your lead agent **automatically** routes routine tasks (file edits, patching, test generation, summarization, classification, independent reviews) to your active Sidekick model.

### 2. Explicit Invocation (Ask Directly)
Want a specific task handled **only** by Sidekick? Just mention it in plain language:
- *"Write this helper function with Sidekick."*
- *"Summarize this file using Sidekick."*
- *"Have Sidekick review `app.py` for edge cases."*
- *"Open the Sidekick control panel."*

---

## Quick Start

### Option A: Antigravity (Plugin + Built-in Side Pane)
1. Clone or extract this repo into your Antigravity plugins folder (`~/.gemini/config/plugins/`).
2. Restart Antigravity.
3. Ask: **"Open the Sidekick control panel"** — the live visual panel opens directly inside Antigravity's side pane.

### Option B: Standalone Web Dashboard (Any Platform)
- **Windows:** Double-click **`Launch Dashboard.bat`**
  - Opens the dashboard silently in your browser/app window and **automatically closes the terminal**.
- **macOS / Linux:** Run `./launch-dashboard.sh`
- Dashboard runs locally at `http://127.0.0.1:8787` and includes **1-Click `↑ Updates`** from GitHub.

### Option C: Claude Code, Codex & Other Agents (Skill / MCP)
Sidekick ships with ready-to-use adapters and **1-Click setup** right inside the dashboard under **Platform Integrations**:
- **Claude Code:** Uses `.claude-plugin/` and `adapters/claude/CLAUDE.md`
- **OpenAI Codex:** Uses `adapters/codex/config.toml.example`
- **CLI fallback:** Any agent or terminal can run `python skills/llm-worker/worker.py --prompt "..."` directly.

---

## Adding a Local LLM (Beginner-Friendly)

1. Open **Sidekick** (Antigravity side pane or Web Dashboard).
2. Under **1. Providers**, click **`+ Add Provider`**.
3. Pick a preset (`Ollama`, `LM Studio`, `Custom URL`, etc.) or paste your **`Base URL`** (e.g. `https://your-server/v1`).
4. Paste your **API Key directly** (`sk-...` or `Bearer sk-...`) **OR** an environment variable name (`LOCAL_LLM_API_KEY`). Both work out of the box.
5. **Models auto-load!**
   - Once you enter a valid URL (and key if needed), Sidekick automatically queries `/v1/models`.
   - If the server exposes **1 model**, it is **auto-selected** for you.
   - If there are multiple models, pick from the dropdown — you never need to memorize exact model IDs.
6. Set **`Timeout (s)`** if your local GPU unloads models when idle *(default: `180s`, configurable `10–900s` per provider)*.
7. **Pricing & Local Toggle:**
   - Check **`Local LLM (FREE)`** → cost is always logged as **`FREE`** (`$0.0000`) so it never mixes into your real cloud spend.
   - Leave unchecked for custom cloud APIs → optionally enter **`Input $/1M`** and **`Output $/1M`** to track accurate cost in the dashboard.
8. Click **`Save`**, then click the model card under **2. Active Model** to activate it.

---

## Reasoning / Thinking Modes

Right at the top of both panels, pick how Sidekick handles thinking/reasoning across **every** provider:

| Mode | Behavior |
|---|---|
| **`Auto`** *(default)* | Lead agent (or Sidekick fallback) picks effort based on task difficulty |
| **`Off`** | Disables thinking for fastest responses |
| **`Low` / `Medium` / `High` / `Max`** | Forces that reasoning level globally (overrides the agent) |

Sidekick automatically adapts the wire format per provider (`openrouter` → `reasoning`, `ollama` → `think`, `openai` & OpenAI-compatible local servers like vLLM/Basalt → `reasoning_effort`) and automatically retries once without the field if a server returns `400`.

---

## Accurate Speed & Cost Tracking

- **Real Decode Speed (`t/s`):** When your server reports `timings.predicted_per_second` (Basalt, llama.cpp, vLLM), Sidekick logs and displays the **true decode speed** (`gen_tps`) instead of skewing it with cold-start VRAM load time.
- **Clean Cost Accounting:** Local LLMs are labeled **`FREE`** (`$0.0000`). Cloud APIs report native API cost (e.g. OpenRouter), optional manual `$/1M` rates, or fallback estimates.

---

## Updates

Click **`↑ Updates`** in either the **Antigravity Side Pane** or the **Web Dashboard** to check GitHub for new releases and apply updates with one click.

---

## License

MIT — see [LICENSE](LICENSE).
