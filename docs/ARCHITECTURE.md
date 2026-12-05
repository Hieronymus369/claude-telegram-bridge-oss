# Architecture

```
Telegram  ──getUpdates (long poll)──▶  bridge.py  ──AppleScript──▶  Terminal.app  (terminal mode)
    ▲                                     │        └─System Events─▶ VS Code      (vscode mode)
    └──────────sendMessage────────────────┘
```

## Files

| File | Purpose |
|------|---------|
| `bridge.py` | Entry point. Loads `config.json`, polls Telegram, filters by `chat_id`, dispatches to a backend, sends replies. Contains the `terminal` backend. |
| `vscode_backend.py` | The `vscode` backend and the permission auto-approval watcher. |
| `start.sh` / `stop.sh` | Start and stop the bridge in the background for the current session. |
| `enable-autostart.sh` / `disable-autostart.sh` | Install or remove a launchd LaunchAgent generated from `launchd/claude-telegram-bridge.plist.template`. |
| `config.example.json` | Template for `config.json`. |
| `vscode-session/` | Fallback workspace opened when no VS Code window exists. |

## Main loop (`bridge.py`)

1. Acquire `bridge.lock` (holds the PID; a second instance exits).
2. Start `caffeinate -i -w <pid>` so the Mac stays awake for exactly as long as the bridge runs.
3. Long-poll `getUpdates` (30 s timeout). The last processed update id is stored in `bridge.offset`, so messages are not replayed after a restart.
4. Ignore messages from any chat other than `chat_id`.
5. Pass the text to the backend's `handle(text)` and send the returned answer back, split into chunks of 4000 characters.

Errors while handling a message are logged and reported to the chat as `Fehler: ...`.

## `terminal` backend

- Opens a Terminal.app window running `claude` and stores its window id in `bridge.window_id`, so it can find the same window after a restart (the tab title is not stable because Claude Code changes it).
- Sends input with `do script`, then polls the tab contents every 2 s until no busy marker (`esc to interrupt`, ...) is visible and the contents have been stable for two polls.
- Extracts the answer by locating the echoed prompt line (`❯ <text>`) and stripping UI chrome.
- Recreates the window if it was closed.

## `vscode` backend

VS Code has no AppleScript dictionary and the Claude Code webview exposes no accessibility tree, so the backend uses keyboard automation only and reads answers from the transcripts Claude Code writes anyway.

- **Input:** Command Palette → `Claude Code: Focus input`, type the text, press Enter. No screen coordinates are used.
- **Which session?** Right after sending, the backend checks which JSONL file under `~/.claude/projects/` grew. That file is the session that received the message. File modification times are deliberately not trusted, because sync and backup tools touch them.
- **Output:** Waits until the transcript stops growing and contains a final assistant text, then returns that text. If tools are being used, a short "working on it" notice is sent first.
- **Questions:** An open `AskUserQuestion` is detected in the transcript and sent as a numbered list. The answer is selected with arrow keys, Space and Enter.
- **Permissions:** See [SECURITY.md](SECURITY.md). After each answer the project is switched to `bypassPermissions`, and a background thread approves hanging permission dialogs in all projects.
- State: `bridge.vscode_session_jsonl` remembers the last session file.

## Limitations

- Keystrokes go to the focused window. Using the Mac while the bridge types can send input to the wrong place.
- Changes to the Claude Code UI (markers, prompt glyph, dialog layout, command names) can break detection.
- The permission dialog auto-approval was built from a screenshot of the dialog and may not match every Claude Code version.
