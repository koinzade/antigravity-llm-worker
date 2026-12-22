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
- **Switch anytime** — select any model in the panel to make it active.
- **Track real spending** — external API pricing is pulled automatically so you can see exactly how much you spend. Local models stay **Free**.

---

## Quick Start (Web Panel)

Just open the web panel — **all settings load automatically**:

- **Windows:** Double-click **`Launch Dashboard.bat`**
- **macOS / Linux:** Run `./launch-dashboard.sh`

<p align="center">
  <img src="assets/web-dashboard-full.png" width="90%" alt="Sidekick Web Dashboard" />
</p>

### 1-Click Setup for Antigravity, Claude Code & Codex

Find **Connected agents** in the web panel and connect **Antigravity**, **Claude Code**, or **OpenAI Codex** with a single click. No manual JSON editing, no CLI required.

<p align="center">
  <img src="assets/web-integrations.png" width="90%" alt="1-Click Platform Integrations" />
</p>

---

## Using Sidekick

- **Automatic (default):** You don't need any special command. Once connected, your main agent automatically delegates routine edits, patches, summaries, translations, and reviews to your active Sidekick model.
- **By name:** To send a specific task straight to Sidekick, just mention it naturally:
  - *"Write this function with Sidekick."*
  - *"Summarize this file using Sidekick."*
  - *"Ask Sidekick to review `app.py`."*

---

## Adding Models & Switching Anytime

Choose **Add a model**, pick a service (or enter any OpenAI-compatible address), and paste your **API key** or the name of an environment variable that holds it. Type in the **Model** field to search the models that service offers. If your local GPU unloads models when idle, raise the timeout under **Timeout and prices**.

<p align="center">
  <img src="assets/web-providers.png" width="90%" alt="Adding a model with live model search" />
</p>

Select a model in the list to send work to it. The others stay as backups, in the order shown. **Test** checks the connection and **Edit** changes the model or timeout:

<p align="center">
  <img src="assets/web-active-model.png" width="90%" alt="Model list with the active model and its backups" />
</p>

---

## Reasoning / Thinking Modes

Choose how Sidekick handles thinking across every connected model under **Thinking effort**:

- **`Auto`** *(default)* — lets your main agent or Sidekick pick the right thinking level for each task.
- **`Off` / `Low` / `Medium` / `High` / `Max`** — forces that level globally across all models.

<p align="center">
  <img src="assets/web-reasoning.png" width="90%" alt="Reasoning and Thinking Effort Selector" />
</p>

---

## Antigravity Built-in Side Pane

In **Antigravity**, Sidekick also runs as a native side pane — just ask **"Open the Sidekick control panel"**. It is the same interface as the web panel, laid out for a narrow pane, and it follows Antigravity's light or dark theme.

<p align="center">
  <img src="assets/antigravity-detail.png" width="70%" alt="Sidekick Antigravity Side Pane" />
</p>

### Accurate Speed & Real Spending

Local models show **Free** so they never mix into your real cloud spend. When a server reports `timings.predicted_per_second`, Sidekick displays the true decode speed (`tok/s`) instead of skewing it with cold-start VRAM warmup time.

<p align="center">
  <img src="assets/antigravity-recent.png" width="78%" alt="Task history with tokens, speed and cost" />
</p>

---

## License

**PolyForm Noncommercial 1.0.0** — free for personal, educational, and noncommercial use. Commercial use, resale, or bundling in paid products requires a separate license from the author. See [LICENSE](LICENSE).
