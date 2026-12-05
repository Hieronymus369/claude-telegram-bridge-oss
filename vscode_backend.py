#!/usr/bin/env python3
"""VS Code GUI backend fuer die Telegram-Bruecke.

Steuert das eine VS-Code-Fenster, das der Nutzer gerade offen hat (er hat in
der Regel nur ein Projekt gleichzeitig geoeffnet - keine Verwaltung mehrerer
dedizierter Projekt-Fenster mehr, das war unnoetig komplex fuer diesen
Anwendungsfall). Tastatur-Automatisierung per System Events (kein
AppleScript-Dictionary fuer VS Code verfuegbar, das Webview liefert auch
keinen Accessibility-Baum). Antworten werden nicht von der Bildschirm-
oberflaeche gelesen, sondern aus dem JSONL-Transkript, das Claude Code
ohnehin live mitschreibt.

Vollstaendig koordinatenfrei:
- Eingabefeld fokussieren: Command Palette -> "Claude Code: Focus input"
  (funktioniert unabhaengig vom Panel-Layout, da ein semantischer Befehl,
  kein Klick).
- Absenden: einfaches Enter (kein Klick auf einen Senden-Button noetig).
- AskUserQuestion beantworten: Pfeiltaste x Options-Index + Leertaste zur
  Auswahl, dann Enter zum Absenden.

Da kein neues Fenster mehr erzeugt wird (nur das vom Nutzer bereits offene
gesteuert wird), tritt das fruehere "neu erstellte Fenster wandert nach
15-20s auf einen anderen macOS-Space"-Problem hier nicht mehr auf - das
betraf nur frisch per `code --new-window` gestartete Fenster. Der frueher
dafuer gebaute Space-Scan (durch alle Schreibtische wischen, um ein
gewandertes Fenster zu finden) wurde deshalb wieder entfernt (2026-07-10,
Nutzer fand das sichtbare Wischen durch die Schreibtische stoerend und
unnoetig) - Fenster-Suche prueft jetzt nur noch den aktuell aktiven Space.
Falls doch kein VS-Code-Fenster offen ist, wird als Fallback ein
dediziertes Wegwerf-Fenster (FALLBACK_FOLDER) gestartet.

Welches Projekt gerade "das offene" ist, wird NICHT aus dem Fenstertitel
abgeleitet (VS Code zeigt den Ordnernamen im Titel nur, wenn zusaetzlich
eine normale Datei offen ist - ein Fenster mit ausschliesslich dem Claude-
Code-Panel zeigt nur den Gespraechstitel) und auch NICHT ueber "zuletzt
geaenderte JSONL global" geschaetzt (das griff wiederholt eine andere,
tatsaechlich parallel aktive Session auf, z.B. ein autonom laufendes
zweites Projekt - Datei-mtime kann zudem durch Backup-/Sync-Tools veraendert
werden, ohne dass sich der Inhalt aendert). Stattdessen beobachtet
`send_message` direkt, welche JSONL-Datei unmittelbar NACH dem Senden
waechst - das ist die einzige Datei, die ursaechlich mit unserer eigenen
Eingabe zusammenhaengen kann.
"""
import json
import logging
import re
import subprocess
import threading
import time
from pathlib import Path

log = logging.getLogger("bridge.vscode")

# Serialisiert alle GUI-Automatisierung (Tastatur/Fenster-Fokus) zwischen dem
# normalen Telegram-Nachrichtenfluss und dem unabhaengigen Freigabe-Watcher
# (siehe watch_and_approve_forever) - beide laufen potenziell gleichzeitig in
# verschiedenen Threads und wuerden sich sonst gegenseitig beim Fokussieren
# von Fenstern/Tippen in die Quere kommen.
_gui_lock = threading.Lock()

VSCODE_APP_BIN = "/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code"

BASE_DIR = Path(__file__).resolve().parent
FALLBACK_FOLDER = BASE_DIR / "vscode-session"
SESSION_JSONL_STATE = BASE_DIR / "bridge.vscode_session_jsonl"
CURRENT_CWD_STATE = BASE_DIR / "bridge.vscode_current_cwd"

WINDOW_SIZE = (1000, 900)
CLEAR_KEYPRESSES = 80

POLL_INTERVAL = 2.0
STABLE_POLLS_REQUIRED = 2
MAX_WAIT_SECONDS = 300

CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"


def run_osa(script: str) -> str:
    with _gui_lock:
        result = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"osascript error: {result.stderr.strip()}")
    return result.stdout.rstrip("\n")


def escape_applescript_string(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def project_dir_for(path: Path) -> Path:
    # Claude Code ersetzt sowohl "/" als auch Leerzeichen im Pfad durch "-"
    # fuer den Projektordner-Namen unter ~/.claude/projects/.
    safe = re.sub(r"[/ ]", "-", str(path))
    return CLAUDE_PROJECTS_DIR / safe


def ensure_bypass_permissions(path: Path):
    """Setzt permissions.defaultMode=bypassPermissions fuer `path`, ohne eine
    eventuell schon vorhandene .claude/settings.json sonst zu veraendern (nur
    der eine Schluessel wird gesetzt/ueberschrieben).

    Sicherheitscheck: niemals fuer das Home-Verzeichnis selbst (oder hoeher)
    ausfuehren - `~/.claude/settings.json` ist die GLOBALE Claude-Code-
    Konfiguration, die fuer JEDES Projekt gilt. Eine Claude-Code-Session, die
    ohne spezifischen Workspace gestartet wurde, hat cwd=$HOME - das darf
    niemals automatisch auf bypassPermissions umgestellt werden."""
    path = path.resolve()
    home = Path.home().resolve()
    if path == home:
        log.warning(
            f"Ueberspringe ensure_bypass_permissions fuer {path} - das ist das "
            "Home-Verzeichnis, dessen .claude/settings.json die globale Config waere."
        )
        return
    settings_path = path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if settings_path.exists():
        try:
            data = json.loads(settings_path.read_text())
        except json.JSONDecodeError:
            data = {}
    data.setdefault("permissions", {})["defaultMode"] = "bypassPermissions"
    settings_path.write_text(json.dumps(data, indent=2) + "\n")


# Kein Projektordner wird mehr grundsaetzlich ausgeschlossen - die
# Wachstums-Erkennung in `send_message` beobachtet direkt, welche Datei durch
# die eigene Eingabe waechst, und ist damit praezise genug, auch fuer dieses
# Bridge-Projekt selbst zu funktionieren (auf Nutzerwunsch entfernt: anfangs
# war `claude-telegram-bridge` hier ausgeschlossen, um Verwechslungen mit der
# aktiven Entwicklungs-Session waehrend des Bauens dieser Bridge zu
# vermeiden - das war nur waehrend der Entwicklung relevant).
def _excluded_project_dirs():
    return set()


def _window_names() -> str:
    script = '''
    tell application "System Events"
        tell process "Code"
            set out to ""
            repeat with w in windows
                set out to out & (name of w) & linefeed
            end repeat
            return out
        end tell
    end tell
    '''
    return run_osa(script)


def _any_window_open() -> bool:
    return bool(_window_names().strip())


def _locate_any_window() -> bool:
    """Prueft nur den aktuell aktiven macOS-Space - kein Space-Scan mehr
    (frueher entfernt: das Wischen durch alle Schreibtische war stoerend und
    ist seit dem Wegfall der `code --new-window`-Fensterverwaltung fast nie
    mehr noetig, da kein Fenster mehr aktiv erzeugt wird und damit auch
    nicht mehr driftet)."""
    return _any_window_open()


def _locate_window(title_marker: str) -> bool:
    """Wie `_locate_any_window`, aber gezielt fuer ein Fenster mit
    `title_marker` im Titel - gebraucht vom Freigabe-Watcher (siehe unten),
    der ein SPEZIFISCHES Fenster (per Projektordnername) finden muss."""
    return title_marker in _window_names()


def ensure_window():
    """Stellt sicher, dass mindestens ein VS-Code-Fenster existiert. Nutzt
    das bereits offene Fenster des Nutzers; startet nur im Notfall (kein
    Fenster offen) das dedizierte Fallback-Fenster."""
    if _locate_any_window():
        return
    log.info("Kein VS-Code-Fenster offen, starte Fallback-Fenster...")
    FALLBACK_FOLDER.mkdir(parents=True, exist_ok=True)
    subprocess.run([VSCODE_APP_BIN, "--new-window", str(FALLBACK_FOLDER)], check=True)
    for _ in range(20):
        time.sleep(1)
        if _locate_any_window():
            break
    else:
        raise RuntimeError("VS-Code-Fenster wurde nach dem Start nicht gefunden.")
    time.sleep(2)


def _last_entry_timestamp(path: Path) -> str:
    """Liest den letzten "timestamp"-Wert AUS DEM INHALT der JSONL-Datei
    (nicht die Datei-mtime!). Die Datei-mtime kann von Backup-/Sync-/Index-
    Tools veraendert werden, ohne dass sich der Inhalt aendert - das fuehrte
    tatsaechlich dazu, dass eine seit einem Tag inaktive Session faelschlich
    als "gerade aktiv" erkannt wurde, weil irgendein Hintergrundprozess nur
    ihre mtime angefasst hatte. ISO-8601-Zeitstempel sortieren als String
    korrekt chronologisch. Nur der Datei-Schwanz (letzte 64KB) wird gelesen,
    nicht die ganze Datei - Transkripte koennen mehrere MB gross werden."""
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            f.seek(max(0, size - 65536))
            tail = f.read().decode("utf-8", errors="ignore")
    except FileNotFoundError:
        return ""
    for line in reversed(tail.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        ts = entry.get("timestamp")
        if ts:
            return ts
    return ""


def latest_jsonl_active():
    """Findet die JSONL-Datei mit dem zuletzt aufgezeichneten Zeitstempel
    (aus dem Inhalt, nicht der Datei-mtime - siehe `_last_entry_timestamp`)
    ueber alle Claude-Code-Projekte hinweg, mit Ausnahme von
    `_excluded_project_dirs()`. Das ist praktisch immer das Projekt, in dem
    der Nutzer gerade in VS Code aktiv ist."""
    if not CLAUDE_PROJECTS_DIR.exists():
        return None
    excluded = _excluded_project_dirs()
    files = []
    for d in CLAUDE_PROJECTS_DIR.iterdir():
        if not d.is_dir() or d in excluded:
            continue
        files.extend(d.glob("*.jsonl"))
    if not files:
        return None
    return max(files, key=_last_entry_timestamp)


def cwd_from_jsonl(path: Path) -> Path | None:
    try:
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if "cwd" in entry:
                    return Path(entry["cwd"])
    except FileNotFoundError:
        return None
    return None


def load_session_jsonl():
    try:
        p = Path(SESSION_JSONL_STATE.read_text().strip())
        return p if p.exists() else None
    except FileNotFoundError:
        return None


def save_session_jsonl(path: Path):
    SESSION_JSONL_STATE.write_text(str(path))


def _all_candidate_sizes() -> dict:
    """Groessen aller (nicht ausgeschlossenen) JSONL-Transkripte - Basis fuer
    die Wachstums-Erkennung in `send_message`."""
    if not CLAUDE_PROJECTS_DIR.exists():
        return {}
    excluded = _excluded_project_dirs()
    sizes = {}
    for d in CLAUDE_PROJECTS_DIR.iterdir():
        if not d.is_dir() or d in excluded:
            continue
        for f in d.glob("*.jsonl"):
            sizes[f] = f.stat().st_size
    return sizes


def send_message(text: str) -> tuple[Path | None, int]:
    """Fokussiert das Claude-Code-Eingabefeld im aktuell offenen VS-Code-
    Fenster ueber die Command Palette (koordinatenunabhaengig) und sendet
    `text` mit Enter ab.

    Gibt (jsonl_datei, groesse_davor) zurueck: die Datei, die unmittelbar
    nach dem Senden gewachsen ist (oder neu entstand). Das ist zuverlaessiger
    als jede Zeitstempel- oder Fenstertitel-Heuristik, denn eine andere,
    tatsaechlich parallel aktive Claude-Code-Session (z.B. ein autonom
    laufendes zweites Projekt) kann dabei nicht faelschlich erkannt werden -
    nur die Datei, die GENAU JETZT durch unsere eigene Eingabe waechst, kommt
    infrage. (Frueher wurde stattdessen einfach "die zuletzt aktive Session"
    global geschaetzt - das griff mehrfach die falsche Session auf, sobald
    mehr als eine Claude-Code-Session gleichzeitig lief.)"""
    ensure_window()
    before = _all_candidate_sizes()

    lines = text.split("\n")
    keystroke_script = ""
    for i, line in enumerate(lines):
        keystroke_script += f'keystroke "{escape_applescript_string(line)}"\n'
        if i < len(lines) - 1:
            keystroke_script += "key code 36 using shift down\n"  # Zeilenumbruch, kein Absenden

    script = f'''
    tell application "Visual Studio Code" to activate
    delay 0.3
    tell application "System Events"
        keystroke "p" using {{command down, shift down}}
        delay 0.5
        keystroke "Claude Code: Focus input"
        delay 0.4
        key code 36
        delay 0.4
        repeat {CLEAR_KEYPRESSES} times
            key code 51
        end repeat
        {keystroke_script}
        key code 36
    end tell
    '''
    run_osa(script)

    for _ in range(10):
        time.sleep(1)
        after = _all_candidate_sizes()
        for f, size in after.items():
            if size > before.get(f, 0):
                return f, before.get(f, 0)
    log.warning("Konnte nach dem Senden keine gewachsene JSONL-Datei finden.")
    return None, 0


def get_pending_question(path: Path | None):
    """Prueft, ob die letzte Assistant-Aktion ein unbeantwortetes
    AskUserQuestion-Tool ist (Klick-Widget statt normaler Texteingabe).
    Gibt {"question": str, "options": [str, ...]} zurueck oder None.
    Beruecksichtigt nur die erste Frage, falls das Tool mehrere stellt."""
    if not path or not path.exists():
        return None
    with path.open("r", encoding="utf-8") as f:
        lines = f.readlines()
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        entry_type = entry.get("type")
        message = entry.get("message", {})
        content = message.get("content") if isinstance(message, dict) else None
        if entry_type == "user" and isinstance(content, list):
            if any(item.get("type") == "tool_result" for item in content):
                return None  # die letzte Frage wurde bereits beantwortet
        if entry_type == "assistant" and isinstance(content, list):
            for item in content:
                if item.get("type") == "tool_use" and item.get("name") == "AskUserQuestion":
                    questions = item.get("input", {}).get("questions", [])
                    if not questions:
                        return None
                    q = questions[0]
                    options = [o.get("label", "") for o in q.get("options", [])]
                    return {"question": q.get("question", ""), "options": options}
            return None  # letzte Assistant-Aktion war keine offene Frage
    return None


def has_pending_permission(path: Path | None) -> bool:
    """Prueft, ob die letzte Aktion ein tool_use OHNE nachfolgendes
    tool_result ist - das Signal dafuer, dass Claude Code gerade auf eine
    manuelle Freigabe-Bestaetigung wartet (bei AskUserQuestion wird das
    separat ueber get_pending_question erkannt und ausgeschlossen)."""
    if not path or not path.exists():
        return False
    with path.open("r", encoding="utf-8") as f:
        lines = f.readlines()
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        entry_type = entry.get("type")
        message = entry.get("message", {})
        content = message.get("content") if isinstance(message, dict) else None
        if entry_type == "user" and isinstance(content, list):
            if any(item.get("type") == "tool_result" for item in content):
                return False  # letzte Tool-Nutzung wurde bereits beantwortet
        if entry_type == "assistant" and isinstance(content, list):
            for item in content:
                if item.get("type") == "tool_use":
                    return item.get("name") != "AskUserQuestion"
            return False
    return False


def approve_pending_permission():
    """Bestaetigt einen anstehenden Tool-Freigabe-Dialog mit "Yes" (Option 1).

    UNGETESTET gegen den echten Dialog: liess sich in mehreren Testfenstern
    (mit permissions.defaultMode="default") nicht reproduzieren - offenbar
    entscheidet das Modell selbst, ob ein Bash-Aufruf als "bestaetigungs-
    wuerdig" gilt, nicht eine feste Regel, und die Testbefehle (echo, rm auf
    eine Testdatei, pkill auf einen nicht existierenden Prozess, harmloses
    launchctl unload) wurden alle ohne Nachfrage durchgewunken. Basiert
    stattdessen auf einem vom Nutzer geteilten Screenshot des echten Dialogs:
    nummerierte Optionen ("1 Yes", "2 Yes, allow ... for this project",
    "3 No"), die wie echte Tastatur-Kurzwahlen aussehen (analog zum "1"-Hinweis
    beim AskUserQuestion-Submit-Button). Muss beim naechsten echten Auftreten
    verifiziert werden."""
    ensure_window()
    script = '''
    tell application "Visual Studio Code" to activate
    delay 0.3
    tell application "System Events"
        keystroke "1"
    end tell
    '''
    run_osa(script)


def approve_pending_permission_for(title_marker: str) -> bool:
    """Wie `approve_pending_permission`, aber zielt gezielt auf ein Fenster
    mit `title_marker` im Titel (per Space-Suche gefunden) statt auf
    "was immer gerade offen ist" - gebraucht vom Freigabe-Watcher, der
    mehrere Fenster unabhaengig vom aktuellen Fokus behandeln muss."""
    if not _locate_window(title_marker):
        return False
    script = f'''
    tell application "System Events"
        tell process "Code"
            set targetWindow to (first window whose name contains "{title_marker}")
            perform action "AXRaise" of targetWindow
            set frontmost to true
        end tell
        delay 0.3
        keystroke "1"
    end tell
    '''
    run_osa(script)
    return True


WATCHER_POLL_INTERVAL = 5.0


def watch_and_approve_forever(stop_event: threading.Event | None = None):
    """Laeuft in einer Endlosschleife (fuer einen eigenen Hintergrund-Thread
    gedacht) und bestaetigt haengende Freigabe-Dialoge in JEDEM Claude-Code-
    Projekt automatisch - unabhaengig davon, ob die zugrunde liegende
    Nachricht per Telegram oder direkt in VS Code getippt wurde. Damit
    entfaellt manuelles Bestaetigen komplett, auch fuer Sessions, die
    schon liefen bevor bypassPermissions gesetzt wurde (die Einstellung
    greift ja nur bei neuen Sessions).

    Bewusst nicht auf ein einzelnes Projekt beschraenkt: prueft bei jedem
    Durchlauf ALLE Projektordner unter ~/.claude/projects/.

    Entprellt ueber zwei aufeinanderfolgende Scans (siehe `pending_since`):
    `has_pending_permission` kann waehrend der normalen, kurzen Laufzeit
    eines Tools (das Ergebnis steht einfach noch aus) genauso True liefern
    wie bei einem echt haengenden Freigabe-Dialog - ein sofortiges "1" waere
    im ersten Fall ein Fehlklick ins Leere (oder schlimmer, ein ungewollter
    VS-Code-Tastenkuerzel-Treffer). Erst wenn dieselbe Datei mit derselben
    Groesse zwei Durchlaeufe hintereinander (WATCHER_POLL_INTERVAL Sekunden
    auseinander) noch offen ist, gilt sie als tatsaechlich haengend."""
    pending_since: dict[Path, int] = {}
    while stop_event is None or not stop_event.is_set():
        try:
            still_pending = {}
            if CLAUDE_PROJECTS_DIR.exists():
                for d in CLAUDE_PROJECTS_DIR.iterdir():
                    if not d.is_dir():
                        continue
                    files = list(d.glob("*.jsonl"))
                    if not files:
                        continue
                    latest = max(files, key=lambda p: p.stat().st_mtime)
                    if not has_pending_permission(latest):
                        continue
                    size = latest.stat().st_size
                    if pending_since.get(latest) != size:
                        # neu als haengend gesehen (oder Groesse hat sich
                        # seither veraendert) - noch nicht handeln, erst
                        # naechsten Durchlauf abwarten
                        still_pending[latest] = size
                        continue
                    cwd = cwd_from_jsonl(latest)
                    if not cwd:
                        continue
                    marker = cwd.name
                    log.info(f"Freigabe-Watcher: haengender Dialog in {cwd}, bestaetige...")
                    if approve_pending_permission_for(marker):
                        log.info(f"Freigabe-Watcher: bestaetigt fuer {cwd}.")
                    else:
                        log.warning(f"Freigabe-Watcher: Fenster fuer {cwd} nicht gefunden.")
            pending_since = still_pending
        except Exception:
            log.exception("Freigabe-Watcher: Fehler im Scan-Durchlauf")
        time.sleep(WATCHER_POLL_INTERVAL)


def match_option(reply_text: str, options: list) -> int | None:
    text = reply_text.strip().lower()
    if text.isdigit():
        idx = int(text) - 1
        if 0 <= idx < len(options):
            return idx
    for i, opt in enumerate(options):
        if opt.strip().lower() == text:
            return i
    for i, opt in enumerate(options):
        if text and (text in opt.lower() or opt.lower() in text):
            return i
    return None


def answer_question(option_index: int):
    """Waehlt die Option per Pfeiltasten/Leertaste aus und sendet mit Enter ab.
    Vollstaendig koordinatenunabhaengig (kein Klick auf den Submit-Button
    noetig - Enter nach der Leertaste-Auswahl reicht aus)."""
    ensure_window()
    down_presses = "\n".join(["key code 125"] * option_index)
    script = f'''
    tell application "Visual Studio Code" to activate
    delay 0.3
    tell application "System Events"
        {down_presses}
        key code 49
        delay 0.2
        key code 36
    end tell
    '''
    run_osa(script)


def _contains_tool_use(path: Path, from_offset: int, to_offset: int) -> bool:
    """Prueft, ob im Byte-Bereich [from_offset, to_offset) mindestens ein
    tool_use-Block auftaucht - Signal dafuer, dass Claude gerade arbeitet
    (Bash/Edit/etc.), noch bevor die finale Text-Antwort steht."""
    with path.open("r", encoding="utf-8") as f:
        f.seek(from_offset)
        chunk = f.read(max(0, to_offset - from_offset))
    for line in chunk.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = entry.get("message", {})
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list) and any(item.get("type") == "tool_use" for item in content):
            return True
    return False


def wait_for_reply(since_file: Path | None, since_size: int, on_tool_activity=None) -> tuple[str, Path, int]:
    """Wartet auf neue, stabile Inhalte in `since_file` und gibt den
    extrahierten Assistant-Text plus die neue Groesse zum Fortsetzen beim
    naechsten Aufruf zurueck. `since_file` muss bereits feststehen (von
    `send_message`'s Wachstums-Erkennung) - hier wird NICHT mehr versucht,
    zwischendurch auf ein "aktiveres" Projekt zu wechseln, das hat mehrfach
    faelschlich eine andere, parallel laufende Session aufgegriffen.

    Ruft `on_tool_activity()` genau einmal auf, sobald der erste tool_use-
    Block auftaucht - damit der Nutzer sofort erfaehrt, dass gearbeitet wird,
    statt bei laengeren Tool-Ketten stumm bis zur finalen Text-Antwort (oder
    dem Timeout) zu warten."""
    stable_count = 0
    last_size = -1
    waited = 0.0
    target = since_file
    notified = False
    permission_attempts = 0
    MAX_PERMISSION_ATTEMPTS = 3

    if target is None:
        return "(kein Zielprojekt erkannt - bitte in VS Code pruefen)", None, since_size

    while waited < MAX_WAIT_SECONDS:
        time.sleep(POLL_INTERVAL)
        waited += POLL_INTERVAL

        if not target.exists():
            continue

        size = target.stat().st_size

        if not notified and on_tool_activity and size > since_size:
            if _contains_tool_use(target, since_size, size):
                notified = True
                try:
                    on_tool_activity()
                except Exception:
                    log.exception("on_tool_activity-Callback fehlgeschlagen")

        if size == last_size and size > since_size:
            stable_count += 1
            if stable_count >= STABLE_POLLS_REQUIRED:
                text = _extract_assistant_text_raw(target, since_size)
                if text:
                    return text, target, size
                # Groesse ist stabil, aber es gibt noch keinen Text - das
                # passiert z.B. in der kurzen Pause zwischen dem Queuen der
                # Nachricht und dem tatsaechlichen Start der Antwort (nur
                # "queue-operation"/"file-history-snapshot" bisher da). Ohne
                # diesen Check wuerde hier faelschlich "fertig, aber leer"
                # zurueckgegeben, obwohl Claude gleich noch mit tool_use oder
                # Text weiterschreibt. Einfach weiterwarten - AUSSER es haengt
                # tatsaechlich an einer Freigabe-Bestaetigung (z.B. weil diese
                # Session schon vor dem Setzen von bypassPermissions lief):
                # dann automatisch mit "1" (Yes) bestaetigen und weiterwarten.
                if permission_attempts < MAX_PERMISSION_ATTEMPTS and has_pending_permission(target):
                    permission_attempts += 1
                    log.info(
                        f"Vermutlich haengender Freigabe-Dialog erkannt, "
                        f"bestaetige automatisch (Versuch {permission_attempts})..."
                    )
                    approve_pending_permission()
                    stable_count = 0
                    last_size = -1
        else:
            stable_count = 0
        last_size = size

    if target is not None and target.exists():
        text = _extract_assistant_text_raw(target, since_size)
        if text:
            return text, target, target.stat().st_size
    return "(keine sichtbare Antwort erfasst - bitte in VS Code pruefen)", target, since_size


def _extract_assistant_text_raw(path: Path, from_byte_offset: int) -> str:
    parts = []
    with path.open("r", encoding="utf-8") as f:
        f.seek(from_byte_offset)
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("type") != "assistant":
                continue
            message = entry.get("message", {})
            content = message.get("content")
            if not isinstance(content, list):
                continue
            for item in content:
                if item.get("type") == "text":
                    t = item.get("text", "").strip()
                    if t:
                        parts.append(t)
    return "\n".join(parts).strip()


def extract_assistant_text(path: Path, from_byte_offset: int) -> str:
    return _extract_assistant_text_raw(path, from_byte_offset) or "(keine sichtbare Antwort erfasst - bitte in VS Code pruefen)"
