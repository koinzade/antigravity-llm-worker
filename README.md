<p align="center">
  <img src="assets/logo.svg" width="80" alt="Sidekick Logo" />
</p>

<h1 align="center">Sidekick</h1>

<p align="center">
  <strong>Delegate routine tasks from your main AI coding agent to a local or lower-cost model.</strong><br/>
  Works with <strong>Antigravity</strong>, <strong>Claude Code</strong>, and <strong>OpenAI Codex</strong>.
</p>

---

## What is Sidekick?

Your main AI agent (**Antigravity**, **Claude Code**, or **OpenAI Codex**) is great at planning, architecture, and verifying results — but using it for every small edit, summary, translation, or code review eats up quota quickly.

**Sidekick** connects your main agent to **one or more external or local models**. Your main agent keeps planning and reviewing; Sidekick handles the routine work in the background.

- **Add multiple models** — connect Ollama, LM Studio, vLLM, Basalt, OpenRouter, DeepSeek, OpenAI, Groq, or any OpenAI-compatible URL.
- **Switch anytime** — click any model card in the panel to make it active.
- **Track real spending** — external API pricing is pulled automatically so you can see exactly how much you spend. Local models stay **`FREE`**.

---

## Quick Start (Web Panel)

Just open the web panel — **all settings load automatically**, and the terminal closes on its own on Windows:

- **Windows:** Double-click **`Launch Dashboard.bat`**
- **macOS / Linux:** Run `./launch-dashboard.sh`

Inside the web panel, open **Platform Integrations** and **connect Antigravity, Claude Code, or OpenAI Codex with 1 click**. No manual JSON editing, no command-line setup required.

<p align="center">
  <img src="assets/dashboard-simple.png" width="78%" alt="Sidekick Web Panel — Simple View" />
</p>

*(In Antigravity, Sidekick also opens as a built-in side pane — just ask **"Open the Sidekick control panel"**.)*

---

## Using Sidekick

- **Automatic (default):** You don't need any special command. Once connected, your main agent automatically delegates routine edits, patches, summaries, translations, and reviews to your active Sidekick model.
- **By name:** To send a specific task straight to Sidekick, just mention it naturally:
  - *"Write this function with Sidekick."*
  - *"Summarize this file using Sidekick."*
  - *"Ask Sidekick to review `app.py`."*

---

## Adding Models & Thinking Modes

1. In the panel, open **1. Providers** → **`+ Add Provider`**.
2. Enter your **Base URL** (and **API Key** directly, or an env variable name — both work). Available models are fetched automatically.
3. Click **`Save`**, then click the model under **2. Active Model** to activate it.

At the top of the panel, pick your **Reasoning / Thinking Effort**:
- **`Auto`** *(default)* — lets your main agent or Sidekick pick the right thinking level for each task.
- **`Off` / `Low` / `Medium` / `High` / `Max`** — forces that level across every connected model.

---

## Speed, Usage & Cost Tracking

See every delegated task, token count, **real decode speed (`t/s`)**, and **actual API spending** at a glance — with CSV export and 1-click **`↑ Updates`** right in the header.

<p align="center">
  <img src="assets/dashboard-detail.png" width="85%" alt="Sidekick Detail View — Tasks, Speed, and Spending" />
</p>

---

## License

MIT — see [LICENSE](LICENSE).
