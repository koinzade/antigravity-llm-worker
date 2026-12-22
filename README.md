<img src="assets/logo.svg" width="64" alt="">

# Sidekick

Let your coding agent hand routine work to a local or cheaper model.

Claude Code, Antigravity and Codex are good at planning and checking work. They are an expensive way to write boilerplate, summarize a file or draft tests. Sidekick gives your agent a second model for those jobs. The agent still decides what to hand over, and still checks what comes back.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/dashboard-dark.png">
  <img src="assets/dashboard-light.png" alt="Sidekick dashboard showing the model in use, its backup, and recent tasks with tokens, time, speed and cost">
</picture>

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/how-it-works-dark.svg">
  <img src="assets/how-it-works-light.svg" alt="Your agent hands a routine task to Sidekick. Sidekick sends it to the model in use, or to a backup if that fails, and returns an answer or a diff for your agent to check.">
</picture>

Sidekick is an MCP server with a control panel. It is written in Python and needs no other packages.

- **Any OpenAI-compatible model.** Ollama, LM Studio and vLLM on your own computer, or OpenRouter, DeepSeek, OpenAI, Groq and Together in the cloud.
- **Backups.** If the model in use fails, the next one in the list takes the task.
- **Diffs for file edits.** Your agent sees exactly what changed. Large files are patched instead of rewritten.
- **A record of every task.** Tokens, time, speed and cost. Prices marked with `~` are estimates.

## Get started

You need [Python 3.9 or newer](https://www.python.org/downloads/) and Git.

### Claude Code and Codex

1. Download Sidekick to a folder you will keep. Your agent runs it from there.

   ```
   git clone https://github.com/koinzade/sidekick.git
   ```

2. Open the dashboard. On Windows, double-click `Launch Dashboard.bat`. On macOS or Linux, run `./launch-dashboard.sh`.
3. Choose **Add a model**.
4. Under **Connected agents**, choose **Connect** next to your agent, then restart the agent.

Connecting adds the Sidekick server, a skill and a short set of delegation rules to your agent's settings. **Disconnect** removes them.

### Antigravity

Run the installer from the downloaded folder, then turn on **Sidekick** in the Plugins Manager.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

On macOS or Linux, run `bash scripts/install.sh`.

## Add a model

Pick a service, paste an API key if it needs one, and type to search the models it offers. Instead of the key you can enter the name of an environment variable that holds it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/add-model-dark.png">
  <img src="assets/add-model-light.png" width="720" alt="The form for adding a model, with search results for qwen">
</picture>

Local models can take a while to load. If yours times out, raise the limit under **Timeout and prices**.

## Use it

Once connected, your agent can hand over suitable work without being asked. You can also ask for it by name:

- "Write tests for `invoices.py` with Sidekick."
- "Summarize this file using Sidekick."
- "Ask Sidekick to review my last change."

To pause delegation, turn Sidekick off in the dashboard. Your agent then does the work itself.

**Thinking effort** sets how long models reason before they answer. **Auto** picks a level for each task.

## In Antigravity

Ask Antigravity to "Open the Sidekick control panel". The same controls open in a side pane and follow the editor's light or dark theme.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/pane-dark.png">
  <img src="assets/pane-light.png" width="380" alt="Sidekick in a narrow side pane">
</picture>

## Your code and keys

- Tasks go straight from your computer to the model you chose. With a local model, that text stays on your machine. With a cloud model, or a cloud backup, the provider receives it.
- A pasted API key is saved as plain text in `skills/sidekick/config.json`, which Git ignores. Use an environment variable if you don't want it on disk.
- The dashboard listens only on your own computer, at `127.0.0.1`.

## License

[PolyForm Noncommercial 1.0.0](LICENSE). Free for personal, educational and other noncommercial use. For commercial use, contact the author for a separate license.
