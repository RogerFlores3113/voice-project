# Safety model

voice-agent acts on your real desktop, so every step the model proposes goes through a
**safety gate** (`voice_agent/safety/gate.py`) before it runs. The gate answers one of three
things: **allow**, **confirm** (ask you first) or **block** (never run; the model is told why).
It does not care *why* the model wants to act: text on a web page, a skill or the model's own
reasoning cannot talk it out of asking.

## Context tiers

Risk is decided mainly by *where* the action happens, from the frontmost app and window title
(compared case-insensitively, with paths and ".app" stripped).

| Tier | Apps | What confirms there |
|---|---|---|
| Comms | Mail, Messages, Slack, Discord, Teams, WhatsApp, Signal, Outlook..., and browser windows whose title names Gmail, Outlook, Slack, LinkedIn... | Enter and send chords (cmd/ctrl+Enter, cmd+shift+D...); typing text with a line break; clicks on targets with no readable label. Plain Enter in a mail client's body or To/Subject field, shift+Enter in chat, and Enter in a search field do not ask. |
| Terminal | Terminal, iTerm2, Warp, Ghostty, kitty..., and any window titled "Terminal" (an editor's terminal panel) | Enter, ctrl+M / ctrl+J / ctrl+O (terminals read these as Enter), pasting (cmd+V or the Paste menu item), typing text with a line break, unlabeled clicks, and everything in the Power row. |
| Power | Script Editor, Automator, Shortcuts, VS Code, Cursor, Xcode, JetBrains IDEs, Zed, Sublime, System Settings, Keychain Access, Disk Utility, Activity Monitor, Console, launchers and interpreters (Alfred, Raycast, Hammerspoon, Keyboard Maestro, Python, node), notebooks (Jupyter/Colab titles) | Opening the app; Enter with any modifier (shift+Enter and ctrl+Enter run notebook cells) and run shortcuts (cmd+R, F5); clicking Run / Execute / Start / Debug / Build / Launch / Evaluate / ▶ controls (also "Restart & Run All", "Compile and Run" and other short labels with run, execute, evaluate, launch or debug in them); typing text with a line break; unlabeled clicks. |
| Unknown | No frontmost app could be read (e.g. the assistant's own window was in front) | Enter, run and paste keys, and typing text with a line break. |
| Everywhere else | | Only the rules below. Clicks on unlabeled targets are allowed, so screenshot-only mode does not ask on every click. |

## What always confirms

- **Risky labels.** Clicking a button, link or menu item whose label means send, post,
  publish, submit, pay, buy, order, transfer, delete, remove, erase, uninstall, unsubscribe,
  accept/agree (terms), confirm, book, sign in/out, log in, allow, install, authorize, grant,
  approve, trust, connect, pair, invite, sell, withdraw..., in about 20 languages. Labels are
  normalized first (NFKC, zero-width and bidi characters removed, Cyrillic/Greek look-alikes
  mapped to Latin), so a "Send" spelled with a Cyrillic letter or a hidden zero-width space
  still counts. "Reply", "Forward", "Share" and cookie banners ("Accept all") do not ask: they
  only open a draft or a menu, and the later Send asks.
- **Dialog buttons.** OK / Yes / Continue when the dialog's text talks about deleting,
  paying or "cannot be undone"; Enter or Space while a risky button has keyboard focus.
- **Destructive keys.** cmd+Backspace / cmd+Delete with any extra modifiers (Move to Trash,
  delete immediately, Empty Trash), shift+Delete, ctrl+Delete in a file manager. Not while you
  are editing text in a field.
- **Drags** onto the Trash, Bin, Recently Deleted or a risky target, to the screen edge where
  the Dock's Trash is, or when the drop point is unknown.
- **Secrets in typed text**: card numbers (Luhn-checked, any separators), SSNs, API keys,
  private keys, "password".
- **Addresses in typed text.** Typing a URL into any field (an address bar above all) is judged
  like opening it, as if Enter follows: `javascript:`, `file:`, `data:` and app schemes are
  blocked; addresses that carry data, hide their host or point at this computer confirm. The
  question says "Type a link to example.com here?", since nothing is opened yet. Text typed
  into the same field earlier in the turn (since the last click, focus change, Enter or other key)
  and the field's current value are put in front of the new text, so an address typed in pieces
  ("javascript", then ":alert(1)") is judged whole.
- **Plain-key deletes** on a selected row (Backspace in Mail's message list, Notes, Photos) and
  Gmail's `#`; **double-clicking** a program or script in a file manager (`.command`, `.app`,
  `.pkg`, `.scpt`, `.workflow`...).
- **AppleScript** (always) and **Shortcuts** (always).
- **Web addresses** that carry data (query + fragment over 80 characters, a long base64-like
  run, an email address), that hide their host (`user@host`, backslashes, look-alike or
  non-Latin letters), that download installers or scripts, or that point at this computer or
  the local network (octal and decimal IP spellings included); `mailto:` links (they start an
  email). Ordinary http/https pages open without asking.
- **The model's own `risk: "high"`** (except for scroll, move and wait, which change nothing).

Keys are read with `voice_agent.actions.keys.canonical_keys`, the same function the executor
uses to press them, and matched as *subsets*: `lcmd+fn+return` is still cmd+Enter. Unknown key
names are refused by both.

## What is blocked

- Typing into a password field.
- AppleScript that reaches a shell or runs other code: `do shell script`, `do script`,
  `run script`, `load script`, `osascript`, `do JavaScript`, JavaScript for Automation,
  `use framework` / `current application's`, raw `«event»` codes, `sudo`, `rm -`, `curl`,
  `wget`, administrator privileges, `tell application "Terminal"` (or iTerm, Warp...), iTerm's
  `write text`, and System Events `keystroke` / `key code` (they would bypass the key rules).
  Matching runs on a normalized script, so string concatenation (`"do sh" & "ell script"`),
  `¬` continuations and odd spacing do not hide these.
- URLs with any scheme other than http, https and mailto (`javascript:`, `file:`, `data:`,
  app schemes).
- Unknown key names.
- Pointer actions (and typing aimed) at the assistant's own overlay window, and any input while
  the overlay's browser-tab fallback is the window in front.
- AppleScript or web addresses when turned off in settings.

## Confirming

The agent speaks a short question about the *outcome* ("Send this email in Mail?", "Run this
command in Terminal?", "Run a script that deletes things in Finder?"), never key chords or code. The
overlay shows the same question plus the technical detail: the action, the keys that will be
pressed, the full URL or the first 300 characters of a script.

Answer by voice or with the overlay buttons. Spoken answers are parsed strictly:

- **yes** only for a plain affirmative ("yes", "yeah go ahead", "sure, send it");
- **no** if there is any negation anywhere ("absolutely not", "not yet", "yes... actually no");
  a no ends the task;
- **stop** for "stop", "cancel", "abort", "never mind": the whole turn stops;
- anything hedged or conditional ("yes but...", "only if", "hold on a sec", a question) is
  **unclear**: the agent asks once more.

A **redirect** ("no, send it to Priya instead", "yes but change the subject") carries a new
instruction. It runs only when you answered deliberately, with push-to-talk or the overlay, and
then as a new request that goes through the gate again. When the answer came through the open
mic (hands-free or the automatic listen after a question), the agent stops and asks what you
want instead: speech from a TV, a video or another person is never taken as an instruction.

Silence or a timeout (20 s by default) is a no. To avoid answering itself through the
speakers, the agent listens only after its question has finished playing plus 350 ms, drops
audio captured while it was speaking, and ignores a transcript that is mostly its own words.

## Stopping

The overlay's Stop button, the kill hotkey (ctrl+alt+cmd+K on macOS), Esc three times, a spoken
"stop" while it talks, and pyautogui's fail-safe (move the mouse into a screen corner) all
cancel the current turn.

## Known limits

The gate is a **heuristic**. It reads labels and window titles that apps (and web pages)
control, and it cannot know what every shortcut does in every app. Specifically:

- A page can label a destructive button with innocent words; an app can use an unusual send
  shortcut. Only the listed rules catch these.
- Outside comms and power apps, a click on an element with no accessible label is allowed. When
  accessibility is unavailable (screenshot-only mode, or a Chrome/Electron app without its
  accessibility tree), such clicks are not checked against labels at all.
- Read-only AppleScript still asks: a script that only reads Calendar is confirmed like any other.
- Secrets and addresses split across typing steps are recombined only within one field and one
  turn, and only from the agent's own typing or the value the app reports for the field.
- Short data can still leave in an ordinary-looking address (`https://site.example/492817`):
  plain public pages open without asking, so only long or obviously data-carrying links confirm.
- Web apps are recognised by window title; a send shortcut in a web app whose title names
  nothing known is not caught.
- The gate checks the screen it was given; if the screen changes between the check and the
  click, the target may differ. Right before acting, the agent checks the app (name and pid) and
  the front window's title: when the title changed (a tab navigated), it looks again and re-gates
  the same keys or typing on the fresh screen, and skips a click so the model can look again.
  A change that keeps the same title is not noticed.
- Echo protection depends on the audio device reporting playback accurately; use headphones for
  hands-free mode if the agent ever hears itself.

The real protection is the combination of **confirming every outward or destructive step**
(you hear and see what it is about to do) and the **kill switch** (you can stop it at any time).
Watch the overlay the first few times you use it in a new app.
