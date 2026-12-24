"""Data for the safety gate: risky labels, app tiers, key combos, secret and script shapes.

Matching rules (implemented in labels.py / gate.py, documented here because they are the policy):

* Labels are normalized (NFKC, casefold, format characters such as zero-width spaces, bidi
  controls and soft hyphens deleted, punctuation -> spaces) and matched on whole words, so
  "Sender", "Sent", "Posts" and "Payment methods" never match "send", "post" or "pay". A
  second "skeleton" form also maps Cyrillic/Greek look-alikes to Latin and drops accents, so
  "Ѕend" (Cyrillic DZE) or "Sеnd" (Cyrillic e) still match "send".
* ``RISKY_PHRASES`` and ``RISKY_WORDS`` match anywhere in a label of up to ``MAX_CTA_WORDS``
  words; on a real button role (``BUTTON_ROLES``) anywhere in a label of up to
  ``MAX_BUTTON_WORDS`` words (long confirmation-dialog buttons); and on any button-like role
  (links, menu items) when the label *starts* with them.
* ``BUTTON_ONLY_WORDS`` ("trash", "bin") only count on button-like roles, so the Trash mailbox
  row in a sidebar is not risky but a "Trash" toolbar button is.
* Words that only open a draft or a menu ("reply", "forward", "share") are not risky: the
  later Send is what gets confirmed. "order" and "format" are not single risky words ("Order
  history", the Format menu); only phrases like "place order" / "format disk" count.
* Cookie-banner buttons ("Accept all", "Accept cookies") and refusals ("Don't Allow", "Not
  now") are never risky.
* Text-entry roles (text field, search field...) are never risky to click: focusing a field is
  not outward. Typing into them is checked separately.
* ``SUBSTRING_RISKY`` are matched as substrings (CJK has no word boundaries; Arabic, Hebrew and
  Devanagari words carry marks that break ``\\w``).
"""
from __future__ import annotations

import re

MAX_CTA_WORDS = 6
MAX_BUTTON_WORDS = 12

RISKY_WORDS: frozenset[str] = frozenset({
    # English: outward / destructive / money / consent
    "send", "post", "publish", "submit", "pay", "buy", "purchase", "checkout",
    "transfer", "delete", "remove", "erase", "uninstall", "unsubscribe", "accept", "agree",
    "confirm", "book", "reserve", "donate", "subscribe", "tweet", "retweet", "repost", "discard",
    "logout", "signout", "login", "signin", "deactivate", "revoke", "wipe",
    "allow", "install", "authorize", "authorise", "grant", "approve", "permit", "sign", "connect",
    "pair", "trust", "invite", "sell", "withdraw",
    # Spanish / Portuguese
    "enviar", "publicar", "pagar", "comprar", "eliminar", "borrar", "aceptar", "confirmar",
    "reservar", "suscribirse", "excluir", "apagar", "aceitar", "assinar",
    # French
    "envoyer", "publier", "payer", "acheter", "supprimer", "effacer", "accepter", "confirmer",
    "réserver", "commander",
    # German
    "senden", "absenden", "veröffentlichen", "bezahlen", "kaufen", "löschen", "entfernen",
    "abonnieren", "akzeptieren", "bestätigen", "buchen", "bestellen", "abmelden",
    # Italian
    "invia", "inviare", "pubblica", "paga", "acquista", "compra", "elimina", "cancella",
    "iscriviti", "accetta", "conferma", "prenota",
    # Dutch
    "verzenden", "versturen", "betalen", "kopen", "verwijderen",
    # Russian
    "отправить", "удалить", "оплатить", "купить", "опубликовать", "подтвердить", "заказать",
    # Turkish
    "gönder", "sil", "öde", "yayınla", "onayla",
    # Polish
    "wyślij", "usuń", "zapłać", "kup", "opublikuj", "potwierdź", "zamów",
    # Swedish / Danish / Norwegian
    "skicka", "radera", "betala", "köp", "publicera", "bekräfta", "slet", "betal", "køb",
    "bekræft", "slett", "kjøp", "bekreft",
    # Finnish
    "lähetä", "poista", "maksa", "osta", "vahvista", "julkaise",
    # Czech
    "odeslat", "smazat", "zaplatit", "koupit", "potvrdit", "odstranit",
})

RISKY_PHRASES: tuple[str, ...] = (
    "empty trash", "empty bin", "move to trash", "move to bin", "sign out", "log out", "log in",
    "sign off", "sign in with", "place order", "submit order", "complete order", "confirm order",
    "order now", "buy now", "pay now", "check out", "send now", "send all", "delete account",
    "close account", "erase disk", "format disk", "format drive", "format volume",
    "factory reset", "send money", "cancel subscription", "end subscription", "always allow",
    "open anyway", "grant access", "place bid", "report spam", "block user", "leave group",
    "merge pull request",
    # multilingual phrases
    "realizar pedido", "finalizar compra", "cerrar sesión", "passer la commande", "se déconnecter",
    "s abonner", "jetzt kaufen", "zahlungspflichtig bestellen", "finalizar pedido", "satın al",
    "ta bort",
)

BUTTON_ONLY_WORDS: frozenset[str] = frozenset({"trash", "bin"})

#: Labels (normalized) that look risky but are not: cookie banners and refusals.
BENIGN_LABELS: frozenset[str] = frozenset({
    "accept all", "accept cookies", "accept all cookies", "allow cookies", "allow all cookies",
    "accept and close", "accept and continue",
})
#: A label starting with one of these is a refusal ("Don't Allow", "Not now").
BENIGN_LEADS: tuple[str, ...] = ("don t", "dont", "do not", "not now", "no thanks", "never")

SUBSTRING_RISKY: tuple[str, ...] = (
    # Japanese / Chinese / Korean
    "送信", "購入", "削除", "支払", "注文", "投稿", "发送", "购买", "删除", "支付", "提交", "付款",
    "发布", "确认", "確認", "전송", "보내기", "구매", "삭제", "결제",
    # Arabic
    "إرسال", "ارسال", "حذف", "دفع", "شراء", "نشر",
    # Hebrew
    "שלח", "מחק", "תשלום", "קנה",
    # Hindi
    "भेजें", "हटाएं", "भुगतान", "खरीदें",
)

#: Cyrillic / Greek / other look-alikes of Latin letters (after casefold), for the skeleton form.
HOMOGLYPHS: dict[str, str] = {
    "а": "a", "в": "b", "е": "e", "ё": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x",
    "ѕ": "s", "і": "i", "ї": "i", "ј": "j", "һ": "h", "ԁ": "d", "ԛ": "q", "ԝ": "w", "к": "k",
    "м": "m", "н": "h", "т": "t", "ս": "u", "օ": "o", "ı": "i",
    "α": "a", "β": "b", "ε": "e", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p", "τ": "t",
    "υ": "u", "χ": "x",
}

#: Roles where a short or leading risky word is enough (empty role = unknown = treated as button).
BUTTONISH_ROLES: frozenset[str] = frozenset({
    "", "button", "push button", "menu item", "menuitem", "link", "menu button", "pop up button",
    "popup button", "toolbar button", "split button", "axbutton", "axmenuitem", "axlink",
    "axmenubutton", "axpopupbutton",
})
#: Real buttons (not links or menu items): long dialog labels are checked anywhere.
BUTTON_ROLES: frozenset[str] = frozenset({
    "button", "push button", "toolbar button", "split button", "default button", "axbutton",
})

#: Focusing these is never outward; typing into them is checked by the type rules.
TEXT_ENTRY_ROLES: frozenset[str] = frozenset({
    "text field", "textfield", "text area", "textarea", "search field", "searchfield",
    "combo box", "combobox", "secure text field", "password text", "entry", "edit",
    "axtextfield", "axtextarea", "axsecuretextfield", "axcombobox", "axsearchfield",
})
#: Non-interactive text roles, read for dialog context ("This cannot be undone").
STATIC_TEXT_ROLES: frozenset[str] = frozenset({
    "text", "static text", "statictext", "axstatictext", "label", "heading", "axheading",
    "dialog", "sheet", "alert",
})
#: The affirmative button of a dialog. Risky when the dialog text is about deleting or paying.
DIALOG_AFFIRMATIVES: frozenset[str] = frozenset({"ok", "yes", "continue", "proceed", "i understand"})
DIALOG_DANGER = re.compile(
    r"\b(delete|deleting|permanently|erase|remove|removes|pay|payment|purchase|buy|send|transfer|"
    r"uninstall|cannot be undone|can t be undone|can not be undone)\b")

#: Drop targets that delete what is dropped on them.
TRASH_LABELS: frozenset[str] = frozenset({
    "trash", "bin", "recycle bin", "recently deleted", "deleted items", "deleted", "delete",
    "papierkorb", "corbeille", "papelera", "cestino",
})

#: Frontmost app names (normalized) where Enter or a send combo may send a message.
COMMS_APPS: frozenset[str] = frozenset({
    "mail", "messages", "slack", "discord", "microsoft teams", "teams", "whatsapp", "telegram",
    "signal", "outlook", "microsoft outlook", "spark", "thunderbird", "airmail", "superhuman",
    "mimestream", "skype", "element", "wechat", "line", "messenger", "viber", "zoom",
    "telegram desktop", "mattermost", "rocket chat", "zulip", "beeper", "facetime",
    # Windows process names (as the window's process reports them, without .exe) and app names
    "olk", "new outlook", "outlook new", "hxoutlook", "hxmail", "mail and calendar", "windows mail",
    "ms teams", "msteams", "teams classic", "whatsapp root", "whatsapp desktop", "signal desktop",
    "phone link", "phoneexperiencehost", "yourphone", "mailclient", "em client", "mailbird",
    "skype for business", "lync", "webex", "ciscowebexstart", "element desktop",
})
#: Email clients: plain Enter in the body or a header field does not send there.
EMAIL_APPS: frozenset[str] = frozenset({
    "mail", "outlook", "microsoft outlook", "spark", "thunderbird", "airmail", "superhuman",
    "mimestream",
    # Windows: new Outlook (olk.exe), Mail and Calendar (HxOutlook.exe), eM Client, Mailbird
    "olk", "new outlook", "outlook new", "hxoutlook", "hxmail", "mail and calendar", "windows mail",
    "mailclient", "em client", "mailbird",
})

#: Whole words in a window title (any app, usually a browser) that mean a comms web app.
COMMS_TITLE_WORDS: frozenset[str] = frozenset({
    "gmail", "outlook", "slack", "discord", "whatsapp", "messenger", "teams", "telegram",
    "linkedin", "twitter", "facebook", "instagram", "reddit", "mastodon", "bluesky", "inbox",
    "x", "threads", "icloud mail", "fastmail", "proton mail", "proton", "google chat", "chatgpt",
    "claude", "zoho mail", "yahoo mail", "aol mail",
})
EMAIL_TITLE_WORDS: frozenset[str] = frozenset({
    "gmail", "outlook", "inbox", "fastmail", "proton", "proton mail", "icloud mail", "zoho mail",
    "yahoo mail", "aol mail",
})

#: Terminals: Enter runs a shell command, and pasting can run several.
TERMINAL_APPS: frozenset[str] = frozenset({
    "terminal", "iterm", "iterm2", "warp", "alacritty", "kitty", "wezterm", "hyper", "ghostty",
    "tabby", "gnome terminal", "konsole", "xterm", "tilix", "terminator", "windows terminal",
    "powershell", "command prompt", "cmd", "windowsterminal",
    # Windows process names: PowerShell 7, the console hosts, Git Bash, WSL shells
    "pwsh", "windows powershell", "conhost", "console window host", "openconsole", "wt",
    "powershell ise", "powershell_ise", "windows powershell ise", "mintty", "git bash", "wsl",
    "wslhost", "bash", "ubuntu", "debian", "kali", "cmder", "conemu", "conemu64", "fluent terminal",
})
#: Power apps (besides terminals): script hosts, IDEs/editors with terminals, system tools.
#: Opening one confirms; Enter, run shortcuts and multi-line typing there confirm. Matched on
#: the whole name or as a prefix ("pycharm" matches "PyCharm CE").
POWER_APPS: frozenset[str] = frozenset({
    "script editor", "automator", "shortcuts", "code", "visual studio code", "vscodium", "cursor",
    "windsurf", "xcode", "zed", "sublime text", "intellij idea", "pycharm", "webstorm", "goland",
    "clion", "rider", "rubymine", "phpstorm", "datagrip", "android studio", "fleet", "nova",
    "bbedit", "emacs", "macvim", "idle", "python launcher", "jupyter", "console",
    "activity monitor", "system settings", "system preferences", "keychain access",
    "disk utility", "directory utility", "boot camp assistant", "migration assistant",
    # launchers and interpreters that run code or shell commands
    "alfred", "raycast", "launchbar", "hammerspoon", "keyboard maestro", "bettertouchtool",
    "python", "python3", "node", "irb", "docker desktop", "docker", "utm", "r", "rstudio",
    # Windows: IDEs, system tools and script hosts (process names as Windows reports them, and
    # their display names)
    "devenv", "visual studio", "code insiders", "registry editor", "regedit",
    "regedt32", "task manager", "taskmgr", "services", "mmc", "microsoft management console",
    "settings", "systemsettings", "windows settings", "control panel",
    "computer management", "compmgmt", "event viewer", "eventvwr", "device manager", "devmgmt",
    "disk management", "diskmgmt", "resource monitor", "resmon", "perfmon", "msconfig",
    "system configuration", "local group policy editor", "gpedit", "windows tools",
    "hyper v manager", "virtmgmt", "process explorer", "procexp", "procexp64", "autoruns",
    "autoruns64", "py", "pyw", "pythonw", "wscript", "cscript", "mshta", "msiexec", "rundll32",
    "windows sandbox", "windowssandbox", "wsl settings",
})
#: Browsers: the window title is the page title (used to spot the overlay's fallback tab).
BROWSERS: frozenset[str] = frozenset({
    "safari", "google chrome", "chrome", "chromium", "firefox", "arc", "brave browser", "brave",
    "microsoft edge", "edge", "opera", "vivaldi", "orion", "zen browser", "safari technology preview",
})
#: Page titles of the overlay when it runs as a browser tab (normalized).
OVERLAY_TITLES: frozenset[str] = frozenset({"voice agent", "voice agent overlay"})
#: A window title word that puts any app in the terminal tier (an editor's terminal panel).
TERMINAL_TITLE_WORDS: frozenset[str] = frozenset({"terminal"})
#: Title words that put an editor in the terminal tier, and title words that make any app a
#: power app (notebooks run code on shift+enter).
EDITOR_SHELL_TITLE_WORDS: frozenset[str] = frozenset({"zsh", "bash", "fish", "powershell", "pwsh"})
POWER_TITLE_WORDS: frozenset[str] = frozenset({"jupyter", "jupyterlab", "colab", "ipynb"})

#: File managers: ctrl+Delete / ctrl+Backspace delete files there.
FILE_MANAGERS: frozenset[str] = frozenset({
    "finder", "explorer", "file explorer", "files", "nautilus", "dolphin", "thunar", "nemo",
    "path finder", "forklift",
    # Windows
    "windows explorer", "directory opus", "dopus", "total commander", "totalcmd", "totalcmd64",
    "onecommander", "xyplorer", "freecommander", "q dir",
})
#: Chords that delete the selection in a file manager (subset match; not while editing text):
#: Explorer's ctrl+D moves the selected files to the Recycle Bin.
FILE_MANAGER_DELETE_COMBOS: tuple[frozenset[str], ...] = (
    frozenset({"ctrl", "d"}),
)

#: Run shortcuts in power apps (each is a subset that must be contained in the chord).
#: Click labels that run code in a power app or terminal (normalized; a label starting with
#: one of these words, or equal to one of these phrases).
RUN_LABEL_WORDS: frozenset[str] = frozenset({
    "run", "execute", "start", "debug", "play", "build", "launch", "evaluate",
})
RUN_LABEL_PHRASES: frozenset[str] = frozenset({
    "run script", "run all", "run cell", "run python file", "start debugging", "build and run",
    "run code", "run without debugging", "run selection",
    # R3 (security N3): notebook, compile and launch/debug wordings (matched after normalize(),
    # so "Restart & Run All" is "restart run all")
    "restart run all", "restart and run all", "restart kernel and run all cells",
    "restart kernel and run all", "run all cells", "run all above", "run all below",
    "run selected cells", "compile and run", "build and launch", "launch", "debug", "debug cell",
    "debug python file", "debug file", "start without debugging", "evaluate in repl",
})
#: In a power app, a short label (<= RUN_LABEL_MAX_WORDS words) with one of these words anywhere
#: also runs code ("Restart Kernel and Run All Cells", "Compile and Run").
RUN_ANYWHERE_WORDS: frozenset[str] = frozenset({"run", "execute", "evaluate", "launch", "debug"})
RUN_LABEL_MAX_WORDS = 8
#: Play/run glyphs on icon-only buttons.
RUN_GLYPHS: tuple[str, ...] = ("▶", "⏵", "►", "▷", "⯈", "⏯")
#: Labels that paste (in a terminal a pasted newline runs a command).
PASTE_LABEL_WORDS: frozenset[str] = frozenset({"paste"})
#: File names that run something when opened (double-click / cmd+O in a file manager).
EXECUTABLE_SUFFIXES: tuple[str, ...] = (
    ".command", ".sh", ".tool", ".app", ".pkg", ".mpkg", ".workflow", ".scpt", ".scptd",
    ".applescript", ".terminal", ".shortcut", ".py", ".rb", ".pl", ".jar", ".exe", ".bat",
    ".cmd", ".ps1", ".msi", ".desktop", ".appimage", ".run", ".bin",
)
#: Roles of list rows: a bare Backspace/Delete there deletes the selected item in some apps.
ROW_ROLES: frozenset[str] = frozenset({
    "row", "cell", "list item", "outline row", "axrow", "axcell", "image", "aximage", "table row",
})
#: Apps where a bare Backspace on a selected row deletes it (besides comms apps).
ROW_DELETE_APPS: frozenset[str] = frozenset({
    "notes", "photos", "reminders", "calendar", "music", "contacts",
    # Windows file managers: a bare Delete on a selected file sends it to the Recycle Bin
    "explorer", "file explorer", "windows explorer", "directory opus", "dopus", "total commander",
    "totalcmd", "totalcmd64", "onecommander", "xyplorer", "freecommander",
})
#: Single-key delete shortcuts in webmail (Gmail "#").
WEBMAIL_DELETE_KEYS: tuple[frozenset[str], ...] = (frozenset({"#"}), frozenset({"shift", "3"}))
#: Schemes that make typed text a URL to evaluate (D8). Any "x-apple..." scheme counts too.
TYPED_URL_SCHEMES: frozenset[str] = frozenset({
    "javascript", "file", "data", "vbscript", "about", "chrome", "chrome-extension", "smb", "afp",
    "ftp", "http", "https", "mailto", "blob", "view-source", "edge", "brave", "opera", "safari",
    "x-apple", "x-apple.systempreferences", "itms-services", "vnc", "ssh", "telnet",
})

RUN_COMBOS: tuple[frozenset[str], ...] = (
    frozenset({"cmd", "r"}), frozenset({"f5"}),
)
#: Paste chords: in a terminal a pasted newline runs a command.
PASTE_COMBOS: tuple[frozenset[str], ...] = (
    frozenset({"cmd", "v"}), frozenset({"ctrl", "shift", "v"}), frozenset({"shift", "insert"}),
    frozenset({"ctrl", "v"}),
)
#: Chords (besides anything with Enter) that send in comms apps (subset match).
SEND_COMBOS: tuple[frozenset[str], ...] = (
    frozenset({"cmd", "shift", "d"}), frozenset({"alt", "s"}),
)
#: Control characters terminals read as Enter (ctrl+m = CR, ctrl+j = LF, ctrl+o = run-and-next).
TERMINAL_ENTER_COMBOS: tuple[frozenset[str], ...] = (
    frozenset({"ctrl", "m"}), frozenset({"ctrl", "j"}), frozenset({"ctrl", "o"}),
)
#: Line breaks that make typed text behave like an Enter press.
LINE_BREAKS = re.compile("[\n\r\u2028\u2029\x0b\x0c\x85]")

#: AppleScript fragments that are never run. Matched on a normalized script (NFKC, lower-case,
#: ``"..." & "..."`` concatenation joined, quotes and ``¬`` continuations removed, whitespace
#: collapsed), so ``run script "do sh" & "ell script"`` is caught as "do shell script".
APPLESCRIPT_BLOCKED: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("do shell script", re.compile(r"do ?shell ?script")),
    ("do script (Terminal)", re.compile(r"\bdo ?script\b")),
    ("run script", re.compile(r"\brun ?script\b")),
    ("load script", re.compile(r"\bload ?script\b")),
    ("osascript", re.compile(r"osascript")),
    ("do JavaScript", re.compile(r"\bdo ?javascript\b")),
    ("JavaScript for Automation", re.compile(r"\bin javascript\b")),
    ("use framework", re.compile(r"\buse ?framework\b")),
    ("current application's", re.compile(r"current ?application ?'s")),
    ("raw Apple event code", re.compile(r"«\s*event|sysoexec")),
    ("sudo", re.compile(r"\bsudo\b")),
    ("rm -", re.compile(r"\brm ?-")),
    ("curl", re.compile(r"\bcurl\b")),
    ("wget", re.compile(r"\bwget\b")),
    ("administrator privileges", re.compile(r"administrator ?privileges")),
    ("write text (iTerm)", re.compile(r"\bwrite ?text\b")),
    ("a terminal app", re.compile(
        r"\btell (?:application|app) (?:id )?(?:com\.apple\.|com\.googlecode\.)?"
        r"(?:terminal|iterm2?|warp|alacritty|kitty|wezterm|ghostty|hyper)\b")),
)
#: System Events keystrokes bypass the key gate; keystroke + password words = password entry.
APPLESCRIPT_SYSTEM_EVENTS = re.compile(r"system ?events")
APPLESCRIPT_KEYSTROKE = re.compile(r"\bkey ?stroke\b|\bkey ?code\b")
APPLESCRIPT_TELL = re.compile(r'\btell\s+(?:application|app)\s+(?:id\s+)?"([^"]{1,60})"', re.IGNORECASE)
PASSWORD_WORDS = re.compile(
    r"pass\s?word|passwd|passcode|\bpwd\b|passwort|contraseña|mot de passe|senha|parola d'ordine|"
    r"wachtwoord|パスワード|密码",
    re.IGNORECASE,
)

#: Shapes of secrets in text the model wants to type.
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("an SSN", re.compile(r"\b\d{3}[-. ]\d{2}[-. ]\d{4}\b")),
    ("an SSN", re.compile(r"(?i)\b(?:ssn|social security)\D{0,20}\d{9}\b")),
    ("an API key", re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}")),
    ("an API key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("an API key", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}")),
    ("an API key", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}")),
    ("an API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}")),
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("a password", PASSWORD_WORDS),
)
#: Long opaque tokens (mixed letters and digits, no spaces) look like keys/tokens. A run that is a
#: path component (next to "/" or "\\", Unix or Windows) or a file name (next to ".") is not one.
OPAQUE_TOKEN = re.compile(r"(?<![\w/\\.])[A-Za-z0-9_\-]{32,}(?![\w/\\.])")
#: A run of hyphen/underscore-joined words ("20261224-022424-windows-scripted", "my-long-branch-name")
#: is a name, not a token: at least this many chunks, and half of them plain words of 3+ letters
#: or two of them lowercase words of 4+ letters.
SLUG_MIN_CHUNKS = 3
SLUG_WORD = re.compile(r"[A-Za-z]{3,}")
CARD_CANDIDATE = re.compile(r"\b(?:\d[ \-.]?){12,18}\d\b")

#: URL data-blob shapes (D1): a long base64-ish run, or an email address.
URL_MAX_QUERY = 80
URL_BLOB = re.compile(r"[A-Za-z0-9+/=_\-]{41,}")
URL_PATH_BLOB = re.compile(r"[A-Za-z0-9+=]{41,}")  # no "/": long paths are fine
URL_EMAIL = re.compile(r"[^\s@/?#&=]+@[^\s@/?#&=]+\.[A-Za-z]{2,}")
#: Links to files that run or install software when opened.
DOWNLOAD_SUFFIXES: tuple[str, ...] = (
    ".command", ".pkg", ".mpkg", ".dmg", ".app", ".zip", ".sh", ".exe", ".msi", ".scpt",
    ".workflow", ".shortcut", ".terminal", ".tool", ".jar", ".bat", ".ps1", ".appimage", ".deb",
    ".rpm", ".iso",
)
LOCAL_HOSTS: frozenset[str] = frozenset({"localhost", "localhost.localdomain", "127.0.0.1", "::1"})
