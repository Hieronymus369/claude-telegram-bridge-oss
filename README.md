# claude-telegram-bridge

Control a [Claude Code](https://docs.claude.com/en/docs/claude-code) session on your Mac from Telegram.

You send a message to your own Telegram bot, the bridge types it into Claude Code on your Mac, waits for the answer and sends it back to you. It is a small, dependency-free Python script built on AppleScript, intended for personal use on a single machine.

> [!WARNING]
> **This tool gives whoever controls your bot remote code execution on your Mac.**
> In `vscode` mode it also switches Claude Code projects to `bypassPermissions` and automatically approves permission dialogs. Read [docs/SECURITY.md](docs/SECURITY.md) before you run it.

> [!NOTE]
> Claude Code now ships an official [Remote Control](https://docs.claude.com/en/docs/claude-code) feature. If that covers your use case, prefer it over this bridge.

## Features

- Two backends:
  - **`terminal`** (default): runs the `claude` CLI in a dedicated Terminal.app window and reads the answer from the screen.
  - **`vscode`**: drives the Claude Code extension in the VS Code window you have open and reads answers from Claude Code's JSONL transcripts.
- Only one Telegram chat (your `chat_id`) is allowed to send commands. All other chats are ignored and logged.
- Multiple-choice questions from Claude (`AskUserQuestion`) are forwarded to Telegram; answer with the number or the option text (`vscode` mode).
- `/watch` and `/unwatch` forward questions from sessions you started locally in VS Code (`vscode` mode).
- Keeps the Mac awake with `caffeinate` while the bridge runs.
- Optional autostart via a launchd LaunchAgent.

## Requirements

- macOS (uses AppleScript, Terminal.app / System Events and `caffeinate`)
- Python 3.10 or newer (standard library only)
- [Claude Code](https://docs.claude.com/en/docs/claude-code) installed and logged in (`claude` on your PATH for `terminal` mode, or the VS Code extension for `vscode` mode)
- A Telegram bot token from [@BotFather](https://t.me/BotFather)

## Setup

1. **Clone the repository** anywhere you like:

   ```sh
   git clone https://github.com/Hieronymus369/claude-telegram-bridge-oss.git
   cd claude-telegram-bridge-oss
   ```

2. **Create a bot.** In Telegram, message [@BotFather](https://t.me/BotFather), send `/newbot` and copy the token.

3. **Find your chat id.** Send any message to your new bot, then open
   `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in a browser and copy `message.chat.id`.

4. **Create `config.json`:**

   ```sh
   cp config.example.json config.json
   chmod 600 config.json
   ```

   | Key         | Required | Description                                             |
   |-------------|----------|---------------------------------------------------------|
   | `bot_token` | yes      | Token from BotFather.                                   |
   | `chat_id`   | yes      | The only chat allowed to control the bridge.            |
   | `mode`      | no       | `terminal` (default) or `vscode`.                       |

   `config.json` is listed in `.gitignore`. Never commit it.

5. **Grant macOS permissions.** On first run macOS asks whether your terminal (or Python) may control Terminal.app / System Events. For `vscode` mode, also allow it under *System Settings → Privacy & Security → Accessibility*.

## Usage

Run in the foreground (stop with Ctrl+C):

```sh
python3 bridge.py
```

Or in the background for the current login session:

```sh
./start.sh     # start
./stop.sh      # stop
```

Or permanently, restarting at login and after crashes:

```sh
./enable-autostart.sh    # install the LaunchAgent
./disable-autostart.sh   # remove it again
```

All scripts use the `python3` on your PATH. Set `PYTHON=/path/to/python3` to use a different interpreter.

Then just write to your bot. In `vscode` mode these commands are available:

| Command    | Effect                                                            |
|------------|-------------------------------------------------------------------|
| `/help`    | Short help text.                                                  |
| `/watch`   | Also forward questions from the active, locally started session.  |
| `/unwatch` | Stop forwarding them.                                             |

Logs go to `bridge.log` (and `launchd.*.log` when started via the scripts).

## Documentation

- [docs/SECURITY.md](docs/SECURITY.md): threat model and what the bridge changes on your system
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): how the two backends work, state files, limitations

## Limitations

- macOS only.
- UI automation is fragile: it can break with Claude Code, VS Code or macOS updates, and it sends keystrokes to whatever window is focused.
- The `terminal` backend scrapes the screen, so long or heavily formatted answers may come through incomplete.
- Answers time out after 5 minutes.
- Code comments and bot messages are in German.

## License

[MIT](LICENSE)
