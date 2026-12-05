#!/usr/bin/env python3
"""Telegram <-> Claude Code (VS Code Terminal.app session) bridge.

Steuert eine `claude` CLI-Session in einem dedizierten Terminal.app-Fenster
per Telegram fern. Nur der in config.json hinterlegte chat_id darf steuern.
"""
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.parse
import urllib.error
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
LOG_PATH = BASE_DIR / "bridge.log"
LOCK_PATH = BASE_DIR / "bridge.lock"
OFFSET_PATH = BASE_DIR / "bridge.offset"
WINDOW_ID_PATH = BASE_DIR / "bridge.window_id"
BUSY_MARKERS = ("esc to interrupt", "Spinning", "Thinking")
POLL_INTERVAL = 2.0
STABLE_POLLS_REQUIRED = 2
MAX_WAIT_SECONDS = 300
TELEGRAM_MAX_LEN = 4000

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        logging.FileHandler(LOG_PATH, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger("bridge")


def load_config():
    if not CONFIG_PATH.exists():
        raise SystemExit(f"Fehlende Konfiguration: {CONFIG_PATH}. Bitte zuerst einrichten.")
    return json.loads(CONFIG_PATH.read_text())


def run_osa(script: str) -> str:
    result = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"osascript error: {result.stderr.strip()}")
    return result.stdout.rstrip("\n")


def escape_applescript_string(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def start_terminal_session() -> str:
    script = '''
    tell application "Terminal"
        activate
        set newTab to do script "claude"
    end tell
    return newTab
    '''
    out = run_osa(script)
    match = re.search(r"window id (\d+)", out)
    if not match:
        raise RuntimeError(f"Konnte Window-ID nicht ermitteln: {out}")
    window_id = match.group(1)
    # Hinweis: Claude Code ueberschreibt den Tab-Titel selbst dynamisch
    # (z.B. "Counting Numbers"), daher wird die Session nicht ueber den
    # Titel wiedergefunden, sondern ueber die persistierte Window-ID.
    save_window_id(window_id)
    # Etwaige Erststart-Dialoge (Theme/Login) mit leeren Enters wegklicken.
    for _ in range(4):
        time.sleep(1.5)
        run_osa(f'tell application "Terminal" to do script "" in tab 1 of window id {window_id}')
    time.sleep(1.5)
    return window_id


def window_exists(window_id: str) -> bool:
    script = f'''
    tell application "Terminal"
        try
            if (exists window id {window_id}) and (count of tabs of window id {window_id}) > 0 then
                return "true"
            else
                return "false"
            end if
        on error
            return "false"
        end try
    end tell
    '''
    return run_osa(script) == "true"


def load_window_id() -> str | None:
    try:
        return WINDOW_ID_PATH.read_text().strip() or None
    except FileNotFoundError:
        return None


def save_window_id(window_id: str):
    WINDOW_ID_PATH.write_text(window_id)


def find_existing_session() -> str | None:
    window_id = load_window_id()
    if window_id and window_exists(window_id):
        return window_id
    return None


def ensure_session(window_id: str | None) -> str:
    """Return a valid window id, recreating the Terminal session if it was closed."""
    if window_id and window_exists(window_id):
        return window_id
    log.warning("Terminal-Session nicht mehr vorhanden, starte neu...")
    return start_terminal_session()


def get_contents(window_id: str) -> str:
    return run_osa(f'tell application "Terminal" to get contents of tab 1 of window id {window_id}')


def send_message(window_id: str, text: str):
    escaped = escape_applescript_string(text)
    run_osa(f'tell application "Terminal" to do script "{escaped}" in tab 1 of window id {window_id}')
    time.sleep(0.5)
    run_osa(f'tell application "Terminal" to do script "" in tab 1 of window id {window_id}')


def wait_for_response(window_id: str) -> str:
    stable_count = 0
    last = None
    waited = 0.0
    while waited < MAX_WAIT_SECONDS:
        time.sleep(POLL_INTERVAL)
        waited += POLL_INTERVAL
        current = get_contents(window_id)
        busy = any(marker in current for marker in BUSY_MARKERS)
        if not busy and current == last:
            stable_count += 1
            if stable_count >= STABLE_POLLS_REQUIRED:
                return current
        else:
            stable_count = 0
        last = current
    return last or ""


CHROME_LINE_RE = re.compile(r"^[\s│╭╮╰╯─\.]*$")


def extract_new_text(before: str, after: str, sent_text: str) -> str:
    marker = sent_text.strip()[:60]
    # Zuerst gezielt nach der Echo-Zeile ("❯ <Text>") suchen, damit ein Wort,
    # das auch in Claudes Antwort vorkommt (z.B. "Hallo"), nicht faelschlich
    # dort gematcht wird statt an der tatsaechlichen Eingabezeile.
    idx = after.rfind("❯ " + marker)
    if idx == -1:
        idx = after.rfind("❯" + marker)
    if idx == -1:
        idx = after.rfind(marker)
    if idx == -1:
        idx = 0
    tail = after[idx:]
    lines = tail.split("\n")[1:]  # drop the echoed input line itself
    cleaned = []
    for line in lines:
        stripped = line.rstrip()
        if not stripped:
            continue
        if CHROME_LINE_RE.match(stripped):
            continue
        content = stripped.lstrip()
        if content.startswith("✻") or content.startswith("❯"):
            continue  # Status-/Spinner-Zeile bzw. (naechste) Eingabezeile
        if "for shortcuts" in stripped or "ctrl-" in stripped.lower():
            continue
        cleaned.append(stripped)
    result = "\n".join(cleaned).strip()
    return result or "(keine sichtbare Antwort erfasst – bitte im Terminal pruefen)"


def telegram_api(token: str, method: str, params: dict) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(url, data=data)
    with urllib.request.urlopen(req, timeout=40) as resp:
        return json.loads(resp.read().decode())


def send_telegram_message(token: str, chat_id: str, text: str):
    for i in range(0, len(text), TELEGRAM_MAX_LEN):
        chunk = text[i:i + TELEGRAM_MAX_LEN]
        telegram_api(token, "sendMessage", {"chat_id": chat_id, "text": chunk})


def acquire_lock():
    if LOCK_PATH.exists():
        try:
            pid = int(LOCK_PATH.read_text().strip())
            os.kill(pid, 0)
        except (ValueError, ProcessLookupError, PermissionError):
            pass
        else:
            raise SystemExit(f"Bridge laeuft bereits (PID {pid}). Abbruch.")
    LOCK_PATH.write_text(str(os.getpid()))


def release_lock():
    try:
        LOCK_PATH.unlink()
    except FileNotFoundError:
        pass


def load_offset() -> int:
    try:
        return int(OFFSET_PATH.read_text().strip())
    except (FileNotFoundError, ValueError):
        return 0


def save_offset(offset: int):
    OFFSET_PATH.write_text(str(offset))


def make_terminal_handler():
    window_id = find_existing_session()
    if window_id:
        log.info(f"Bestehende Session gefunden (window id {window_id}).")
    else:
        log.info("Starte neue claude-Session in Terminal.app...")
        window_id = start_terminal_session()
        log.info(f"Session gestartet (window id {window_id}).")

    state = {"window_id": window_id}

    def handle(text: str) -> str:
        state["window_id"] = ensure_session(state["window_id"])
        before = get_contents(state["window_id"])
        send_message(state["window_id"], text)
        after = wait_for_response(state["window_id"])
        return extract_new_text(before, after, text)

    return handle


def make_vscode_handler(config: dict, notify_fn):
    """Steuert das eine VS-Code-Fenster, das der Nutzer gerade offen hat.
    Kein Projekt-Wechsel-Mechanismus - das Zielprojekt wird bei jeder
    gesendeten Nachricht neu erkannt (welche JSONL-Datei waechst gerade
    tatsaechlich durch unsere eigene Eingabe, siehe
    vscode_backend.send_message).

    `notify_fn(text)` schickt sofort eine Telegram-Nachricht (nicht erst als
    Rueckgabewert von handle()) - genutzt, um den Nutzer zu informieren,
    sobald Claude anfaengt Tools zu benutzen, statt ihn bei laengeren
    Tool-Ketten stumm bis zur finalen Text-Antwort warten zu lassen."""
    import vscode_backend as vb

    WATCH_POLL_INTERVAL = 3.0

    session_file = vb.load_session_jsonl() or vb.latest_jsonl_active()
    since_size = session_file.stat().st_size if session_file and session_file.exists() else 0
    state = {
        "file": session_file, "size": since_size, "pending_question": None,
        "watch_active": False, "watch_file": None,
    }
    watch_stop = threading.Event()

    def format_question(pending: dict) -> str:
        lines = [f"❓ {pending['question']}"]
        for i, opt in enumerate(pending["options"], 1):
            lines.append(f"{i}) {opt}")
        lines.append("\nAntworte mit der Nummer oder dem Optionstext.")
        return "\n".join(lines)

    def watch_loop():
        """Beobachtet, auf expliziten Wunsch (/watch), die JSONL der gerade
        aktiven VS-Code-Session auf neue AskUserQuestion-Prompts - auch wenn
        diese Session lokal in VS Code gestartet wurde, nicht per Telegram.
        Meldet eine neu gefundene Frage genau einmal (state['pending_question']
        bleibt danach gesetzt, bis sie beantwortet ist) und laeuft
        unabhaengig weiter, bis /unwatch state['watch_active'] auf False setzt."""
        while not watch_stop.is_set():
            watch_stop.wait(WATCH_POLL_INTERVAL)
            if not state["watch_active"] or state["pending_question"] is not None:
                continue
            target = state["watch_file"]
            if not target:
                continue
            pending = vb.get_pending_question(target)
            if pending:
                state["pending_question"] = pending
                state["file"] = target
                state["size"] = target.stat().st_size
                try:
                    notify_fn(format_question(pending))
                except Exception:
                    log.exception("Konnte Watch-Frage nicht an Telegram senden")

    threading.Thread(target=watch_loop, daemon=True).start()

    def handle(text: str) -> str:
        stripped = text.strip()
        if stripped.lower() in ("/help", "/start"):
            return (
                "Diese Bridge steuert das VS-Code-Fenster, das du gerade "
                "geoeffnet hast (Claude Code Extension darin). Einfach "
                "normale Nachrichten schicken - sie gehen an das aktuell "
                "offene Projekt. Bei Mehrfachauswahl-Fragen (AskUserQuestion) "
                "einfach mit Nummer oder Optionstext antworten.\n\n"
                "/watch - beobachtet auch Fragen aus einer Session, die du "
                "selbst in VS Code gestartet hast (nicht per Telegram), bis "
                "du /unwatch schickst.\n"
                "/unwatch - beendet diese Beobachtung wieder."
            )
        if stripped.lower() == "/watch":
            target = vb.latest_jsonl_active()
            if not target:
                return "Konnte keine aktive VS-Code-Session finden."
            state["watch_file"] = target
            state["watch_active"] = True
            cwd = vb.cwd_from_jsonl(target)
            return (
                f"👀 Beobachte jetzt Fragen aus: {cwd or target.parent.name}. "
                "Mit /unwatch wieder abschalten."
            )
        if stripped.lower() == "/unwatch":
            state["watch_active"] = False
            state["watch_file"] = None
            return "Beobachtung beendet."

        pending = state["pending_question"]
        if pending:
            idx = vb.match_option(text, pending["options"])
            if idx is None:
                return (
                    f"Konnte '{text}' keiner Option zuordnen. "
                    f"Bitte mit der Nummer (1-{len(pending['options'])}) oder dem Optionstext antworten."
                )
            vb.answer_question(idx)
            state["pending_question"] = None
        else:
            grown_file, size_before = vb.send_message(text)
            if grown_file:
                state["file"], state["size"] = grown_file, size_before

        reply, new_file, new_size = vb.wait_for_reply(
            state["file"], state["size"],
            on_tool_activity=lambda: notify_fn("🔧 Ich arbeite daran..."),
        )
        state["file"], state["size"] = new_file, new_size
        if new_file:
            vb.save_session_jsonl(new_file)
            cwd = vb.cwd_from_jsonl(new_file)
            if cwd:
                vb.ensure_bypass_permissions(cwd)

        pending = vb.get_pending_question(new_file)
        if pending:
            state["pending_question"] = pending
            return format_question(pending)
        return reply

    return handle


def main():
    config = load_config()
    token = config["bot_token"]
    allowed_chat_id = str(config["chat_id"])
    mode = config.get("mode", "terminal")

    acquire_lock()
    try:
        # Verhindert Ruhezustand, solange die Bridge laeuft (auch im
        # Akkubetrieb, auf Nutzerwunsch) - `-w <pid>` bindet die Freigabe an
        # den Lebenszyklus dieses Prozesses, `caffeinate` beendet sich also
        # von selbst, sobald die Bridge beendet wird oder abstuerzt (kein
        # verwaister Hintergrundprozess). Echter Ruhezustand haelt die CPU
        # komplett an - kein Prozess kann "waehrend des Schlafs" laufen,
        # daher muss der Schlaf selbst verhindert werden. Ausnahme: bei
        # geschlossenem Deckel OHNE angeschlossenes Netzteil erzwingt macOS
        # den Ruhezustand trotzdem (Clamshell-Sleep, Hardware-Sicherheits-
        # feature) - das kann `caffeinate` nicht uebersteuern.
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
        log.info("caffeinate gestartet - verhindert Ruhezustand, solange die Bridge laeuft.")

        if mode == "vscode":
            log.info("Modus: vscode (Claude Code Extension in dediziertem VS-Code-Fenster).")
            notify_fn = lambda text: send_telegram_message(token, allowed_chat_id, text)
            handle_message = make_vscode_handler(config, notify_fn)

            import vscode_backend as vb
            log.info("Starte Freigabe-Watcher (bestaetigt haengende Tool-Dialoge ueberall, nicht nur bei Telegram-Nachrichten)...")
            watcher_thread = threading.Thread(
                target=vb.watch_and_approve_forever, daemon=True,
            )
            watcher_thread.start()
        else:
            log.info("Modus: terminal (claude CLI in Terminal.app).")
            handle_message = make_terminal_handler()

        log.info("Bridge laeuft. Warte auf Telegram-Nachrichten... (Strg+C zum Beenden)")
        offset = load_offset()
        while True:
            try:
                updates = telegram_api(token, "getUpdates", {"offset": offset, "timeout": 30})
            except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
                log.warning(f"Telegram getUpdates fehlgeschlagen: {e}")
                time.sleep(3)
                continue

            for update in updates.get("result", []):
                offset = update["update_id"] + 1
                save_offset(offset)
                message = update.get("message")
                if not message or "text" not in message:
                    continue
                chat_id = str(message["chat"]["id"])
                text = message["text"]

                if chat_id != allowed_chat_id:
                    log.warning(f"Ignoriere Nachricht von nicht erlaubter chat_id {chat_id}: {text!r}")
                    continue

                log.info(f"-> {text}")
                try:
                    reply = handle_message(text)
                    log.info(f"<- {reply}")
                    send_telegram_message(token, allowed_chat_id, reply)
                except Exception as e:
                    log.exception("Fehler bei der Verarbeitung der Nachricht")
                    try:
                        send_telegram_message(token, allowed_chat_id, f"Fehler: {e}")
                    except Exception:
                        log.exception("Konnte Fehlermeldung nicht an Telegram senden")
    finally:
        release_lock()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log.info("Bridge beendet (Strg+C).")
