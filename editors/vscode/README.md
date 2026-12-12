# APEX for VS Code

The APEX agents inside your editor, talking to `apex serve` on your own machine (or the APEX USB stick). Online it uses your cloud keys; offline it uses the model on the stick. Nothing is written to your files until you apply it.

| Command | What it does |
|---|---|
| **APEX: Ask about this code** (`Ctrl+Alt+A`) | Your question plus the selection or file, answered with `apex/ask`, which also searches the folders you allowed |
| **APEX: Explain this file** | What the file does and how it fits in (right-click in the editor or Explorer) |
| **APEX: Review my uncommitted changes** | A review of `git diff`, with a warning for anything that looks like a secret |
| **APEX: Write the commit message** | Fills the Source Control box from your staged changes |
| **APEX: Change this project** (`Ctrl+Alt+J`) | One instruction across the repo: Planner picks the files, Coder writes, Reviewer checks. You see each file as a diff and choose Apply all or Discard |
| **APEX: Build a new project** | All nine agents (Planner, Architect, Coder, Reviewer, SelfHealer, Debugger, Executor, DocWriter, Memory), with each agent's step and model shown live, then saved to a folder you pick |
| **APEX: Open the live dashboard** | The pixel-office view of the same run |

The status bar shows whether APEX is online, offline or not running.

## Set up

1. Start APEX: `apex serve`, or **Start APEX** on the USB stick.
2. Let it read your project: `apex folders add <folder>` (on the stick, **Let APEX read my files**).
3. Install the extension: download `apex-vscode.vsix` from the latest CI run's artifacts, then in VS Code run **Extensions: Install from VSIX…**.

Settings: `apex.serverUrl` (default `http://127.0.0.1:8000`) and `apex.askModel` (default `apex/ask`). If you set `APEX_API_TOKEN` on the server, run **APEX: Set API token**; it is kept in VS Code's secret storage.

## Develop

```bash
cd editors/vscode
npm test                     # node:test, no VS Code needed
npx @vscode/vsce package     # builds apex-vscode-<version>.vsix
```
