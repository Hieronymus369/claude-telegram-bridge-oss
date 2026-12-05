# Security

This bridge is a remote control for an AI agent that can run arbitrary commands on your Mac. Treat it accordingly.

## Threat model

- **The bot token is a key to your machine.** Anyone who has it can read your bot's updates. Messages are only acted on if they come from the configured `chat_id`, but the token itself should be handled like a password: keep `config.json` out of git (it is ignored by default), `chmod 600` it, and revoke the token with BotFather (`/revoke`) if it ever leaks.
- **Your Telegram account becomes a shell.** Whoever can write from your Telegram account (stolen phone, unlocked session, compromised account) can instruct Claude Code to do anything your user can do. Enable two-step verification in Telegram.
- **Telegram sees everything.** Bot messages are not end-to-end encrypted. Prompts and Claude's answers, including any code, file contents or secrets it prints, pass through Telegram's servers.
- **No rate limiting or confirmation.** Every allowed message is typed into Claude immediately.

## What the bridge changes on your system

### Both modes
- Runs `caffeinate -i` while the bridge is running, so the Mac does not go to sleep (it still sleeps with the lid closed on battery).
- Writes state and log files into the repository folder (`bridge.log`, `bridge.lock`, `bridge.offset`, ...). The log contains every message and answer in plain text.

### `vscode` mode only
- **Sets `permissions.defaultMode = "bypassPermissions"`** in `<project>/.claude/settings.json` for every project the bridge talks to, so Claude Code no longer asks before running tools there. It refuses to do this for your home directory, because `~/.claude/settings.json` is the global config.
- **Auto-approves permission dialogs in every project.** A background watcher scans all transcripts under `~/.claude/projects/`. When a session appears to be waiting for a permission confirmation, it raises that VS Code window and presses `1` ("Yes"). This also applies to sessions you started yourself, not only those started from Telegram.
- The `vscode-session/` folder is used as a fallback workspace when no VS Code window is open and is also switched to `bypassPermissions`.

If you do not want this behaviour, use `terminal` mode, and configure Claude Code's own permission settings as strictly as you need.

## Recommendations

- Run the bridge only when you need it (`./start.sh` / `./stop.sh`) instead of permanently via autostart.
- Use a dedicated macOS user account or a machine without sensitive data.
- Prefer Claude Code's official Remote Control feature if it fits your needs.

## Reporting a vulnerability

Please open a GitHub issue without exploit details and ask for a private contact, or use GitHub's private vulnerability reporting if it is enabled for this repository.
