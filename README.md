# voice-agent

Talk to your computer and it does the work. Hold a key, say what you want ("type a note that
I'm running late", "what's on my screen?", "open the Edit menu"), and voice-agent looks at your
screen with a local vision model running on [Ollama](https://ollama.com), operates your apps
with the mouse and keyboard, and answers out loud. A small floating overlay (in the spirit of
ChatGPT's Sky for Mac) shows what it heard, what it is about to do, and asks before anything
risky.

Nothing leaves your machine: the vision model, speech to text and text to speech all run
locally, Ollama must be on this computer, and there is no telemetry.

Status: v0.1. Windows and macOS are the main targets, Linux is best effort. Read
[What has been proven](#what-has-been-proven) before you rely on it.

- [Quickstart](#quickstart): [Windows](#windows-powershell), [macOS](#macos-terminal), [Linux](#linux)
- [Prove it on your machine](#prove-it-on-your-machine)
- [What has been proven](#what-has-been-proven)
- [Using it](#using-it)
- [Configuration](#configuration)
- [Safety](#safety) and [Privacy](#privacy)
- [Troubleshooting](#troubleshooting)
- [Development](#development)

## Quickstart

### Windows (PowerShell)

**Prerequisites:** Windows 10 (version 2004 or newer) or Windows 11, and:

| Need | Get it |
|---|---|
| Python 3.11 or newer (3.12 recommended) | `winget install Python.Python.3.12` |
| Ollama for Windows | [ollama.com/download](https://ollama.com/download) or `winget install Ollama.Ollama` (runs in the tray and uses your GPU on its own) |
| git | `winget install Git.Git` |

Open a new PowerShell window after installing these so they are on your PATH. Run everything
from a normal (not administrator) PowerShell.

**1. Clone and install**

```powershell
git clone https://github.com/RogerFlores3113/voice-project.git
cd voice-project
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[windows]"
```

If PowerShell refuses to run `Activate.ps1`, allow local scripts once and try again:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

The `windows` extra brings input control, the overlay window (pywebview on WebView2), the
microphone, faster-whisper for speech to text, and UI Automation through comtypes. Speech output
uses the Windows SAPI voice that is already installed.

Optional, for speech recognition on an NVIDIA GPU (without these it runs on the CPU, and doctor
says which):

```powershell
pip install nvidia-cublas-cu12 nvidia-cudnn-cu12
```

**2. Get a vision model**

```powershell
ollama pull qwen3-vl:8b
ollama run qwen3-vl:8b "hi"; ollama ps    # PROCESSOR should say 100% GPU
```

`qwen3-vl:8b` is the default (about 6 GB). On a GPU with less memory use `qwen3-vl:4b` (see
[Choosing a model](#choosing-a-model)). Any Ollama model that reports the vision capability works.

**3. Check the setup**

```powershell
voice-agent doctor
```

Every row that is not OK comes with a `fix:` hint. Windows rows include UI Automation, DPI
awareness (should be `per_monitor_v2` with your display scale), Microphone privacy,
Administrator, Ollama GPU, Speech to text device, WebView2 runtime and ffmpeg (ffmpeg is only
needed for screen recordings in `voice-agent prove`, so a WARN there is fine).

**4. Permissions**

Windows has no per-app grant for screen capture, accessibility or input control. Only the
microphone has privacy switches: Settings > Privacy & security > Microphone, turn on both
"Microphone access" and "Let desktop apps access your microphone".

```powershell
voice-agent doctor --fix-permissions    # opens that Settings page and re-checks
```

Elevated windows: apps running as administrator (Task Manager, an admin terminal, some
installers) ignore clicks and keys from a normal process, and the hotkeys go quiet while one is
in front. This is Windows' UIPI rule. voice-agent tells you when it happens. If you need to
drive those apps, start voice-agent from an administrator terminal.

**5. Try it without risk, then run it**

```powershell
voice-agent demo                                                  # scripted turn, fake screen, no side effects
voice-agent text --dry-run --app Notepad "what's on my screen?"   # real screen, actions only logged
voice-agent run
```

`run` checks Ollama, the model and the screen, loads the vision model and the speech model, and
says "Ready." (On a first run the speech model downloads; if that takes more than a minute,
"Ready." comes with a notice that speech is still loading, and typing in the overlay works
meanwhile.) Hold **right Ctrl**, talk, let go. **Ctrl+Alt+K** stops everything.

The first-run checklist for a real PC is [docs/WINDOWS_SMOKE_TEST.md](docs/WINDOWS_SMOKE_TEST.md).

### macOS (Terminal)

**Prerequisites:** macOS 13 or newer (Apple Silicon recommended), and:

| Need | Get it |
|---|---|
| Python 3.11 or newer (3.12 recommended) | `brew install python@3.12`, or the python.org installer |
| Ollama for Mac | [ollama.com/download](https://ollama.com/download) (the app) or `brew install ollama` |
| git | `xcode-select --install` or `brew install git` |

**1. Clone and install**

```sh
git clone https://github.com/RogerFlores3113/voice-project.git
cd voice-project
python3 -m venv .venv && source .venv/bin/activate
pip install -e '.[mac]'
```

or with [uv](https://docs.astral.sh/uv/):

```sh
uv venv && source .venv/bin/activate
uv pip install -e '.[mac]'
```

The `mac` extra brings input control, the overlay window, the microphone, the macOS
accessibility, Quartz and AVFoundation bindings, the menu bar icon, and mlx-whisper on Apple
Silicon (faster-whisper on Intel). Speech output is macOS `say`. Run `source .venv/bin/activate`
in each new terminal.

**2. Get a vision model**

```sh
ollama pull qwen3-vl:8b
```

`qwen3-vl:8b` is the default (about 6 GB). On a Mac with less memory use `qwen3-vl:4b` (see
[Choosing a model](#choosing-a-model)). Any Ollama model that reports the vision capability works.

**3. Check the setup**

```sh
voice-agent doctor
```

Every row that is not OK comes with a `fix:` hint. If a vision model you already have would
work, doctor says so.

**4. Permissions**

macOS attaches these to the app that *launches* voice-agent: Terminal, iTerm2, Warp, Ghostty, or
VS Code / Cursor if you run it in an editor terminal. It is not the Python binary. Doctor's
"Permissions go to" row names the app it detected.

```sh
voice-agent doctor --fix-permissions
```

This walks the permissions one at a time: it shows each macOS prompt, opens the one System
Settings pane that is still off and waits for you to press Enter. Then quit and reopen that
terminal app.

| Permission (System Settings > Privacy & Security) | Needed for |
|---|---|
| Accessibility | reading button labels and sending clicks and keys |
| Screen & System Audio Recording | seeing the screen |
| Input Monitoring | the push-to-talk and kill hotkeys |
| Microphone | hearing you (a denied mic records silence, not an error) |
| Automation (asked per app on first use) | AppleScript steps in Mail, Music and others |

Granting these to Terminal grants them to everything you run in Terminal. A dedicated terminal
app or profile for voice-agent keeps that contained.

**5. Try it without risk, then run it**

```sh
voice-agent demo                                                   # scripted turn, fake screen, no side effects
voice-agent text --dry-run --app TextEdit "what's on my screen?"   # real screen, actions only logged
voice-agent run
```

Hold **right Option**, talk, let go. **Ctrl+Option+Cmd+K** stops everything.

The first-run checklist for a real Mac is [docs/MAC_SMOKE_TEST.md](docs/MAC_SMOKE_TEST.md).

### Linux

Best effort, X11 session only (input control and the hotkeys need X11). On Ubuntu or Debian:

```sh
sudo apt install git python3-venv libportaudio2 python3-pyatspi espeak-ng
git clone https://github.com/RogerFlores3113/voice-project.git
cd voice-project
python3 -m venv --system-site-packages .venv && source .venv/bin/activate
pip install -e '.[desktop,audio,overlay]'
curl -fsSL https://ollama.com/install.sh | sh
ollama pull qwen3-vl:8b
voice-agent doctor
voice-agent run
```

`--system-site-packages` lets the venv see `python3-pyatspi` (AT-SPI accessibility), which comes
from apt only, not from PyPI. Hold **right Ctrl** to talk; **Ctrl+Alt+K** stops. If the overlay
window can't start, the overlay opens in your browser instead.

### Choosing a model

| Model | Notes |
|---|---|
| `qwen3-vl:8b` | default, good grounding, about 6 GB |
| `qwen3-vl:4b` | less memory, for smaller GPUs and Macs |
| `qwen3-vl:30b` | best quality if it fits |
| `qwen2.5vl:7b`, `qwen2.5vl:3b` | point with pixel coordinates |
| `gemma3:12b`, `mistral-small3.2:24b`, `llama3.2-vision:11b` | numbered marks only (llama3.2-vision is weak on screenshots) |

These have presets that say how each model points at the screen. Any other Ollama model that
reports vision works too; it clicks by the numbered marks drawn on elements. qwen3-vl needs a
recent Ollama (0.12.7 or newer). To use a different model, set `vision_model` in the config file
or set it for one session:

```powershell
$env:VA_OLLAMA__VISION_MODEL = "qwen3-vl:4b"     # Windows PowerShell
```

```sh
export VA_OLLAMA__VISION_MODEL=qwen3-vl:4b       # macOS / Linux
```

`voice-agent models` lists your installed models and which preset each matches.

### First things to say

Open a text editor (Notepad or TextEdit), click into it, then hold the talk key and say:

- "what's on my screen?" (answers out loud, does nothing)
- "type hello world"
- "open the Edit menu"
- in Calculator: "press 7 then plus then 8 then equals"

Then try something that asks first, such as sending a message you wrote, and answer "yes" or "no".

## Prove it on your machine

Unit tests use fakes. The proof harness drives the real agent (real screen capture,
accessibility tree, mouse and keyboard, microphone path, speech to text and speech out) against
real apps, checks each outcome independently of the agent, and keeps evidence. One script per OS
does the whole thing:

```powershell
# Windows, from the repository folder
powershell -ExecutionPolicy Bypass -File scripts\prove_my_pc.ps1
```

```sh
# macOS, from the repository folder
bash scripts/prove_my_mac.sh
```

```sh
# Linux or a dev container (Xvfb desktop, PulseAudio virtual mic)
bash scripts/prove_linux_here.sh          # options: --install-deps, --install-ollama
```

What the Windows and Mac scripts do:

1. make or refresh `.venv` and install voice-agent with the platform extra;
2. start Ollama if needed, list your installed models with whether each can see images, suggest
   the best one, and offer to pull `qwen3-vl:8b` if none can;
3. on the Mac, offer `voice-agent doctor --fix-permissions`;
4. ask how speech should reach your microphone in the real-model run: `human` (you read each
   phrase aloud), `speakers` (the computer says it and your mic picks it up), `virtual`
   (VB-Audio Virtual Cable on Windows, BlackHole on macOS, when installed) or `file` (no mic);
5. run `voice-agent prove --model scripted` (no model needed) and then
   `voice-agent prove --model ollama:<your model>`;
6. zip everything and print the path of that one file.

Both take options: `-Model`, `-Speech`, `-Scenarios`, `-SkipScripted`, `-Yes` on Windows;
`--model`, `--speech`, `--scenarios`, `--skip-scripted`, `--yes` on the Mac.

While it runs it opens Notepad and a PowerShell window (Windows) or TextEdit and Terminal (Mac),
types, and presses the kill hotkey: keep your hands off the keyboard and mouse unless it asks you
to speak. Install ffmpeg for a screen recording (`winget install Gyan.FFmpeg` /
`brew install ffmpeg`); the Windows script runs without a recording when ffmpeg is missing.

The scripts never send anything anywhere. The evidence lands in `prove-evidence/<session>/`:

| File | What it is |
|---|---|
| `report.md`, `report.json` | each scenario with its checks, expected vs actual |
| `video.mp4` | the whole run (with ffmpeg) |
| `steps/*.png` | what the agent saw at each step |
| `audio/*-in.wav`, `audio/*-out.wav` | what was spoken in, what the agent said |
| `events.jsonl`, `agent.log`, `env.json` | every event, the agent's log, versions and devices |
| `doctor.json`, `RESULTS-<os>.md` | the environment before the runs, the results page for this session |

The zip holds screenshots, audio and a recording of the test windows; look through it before you
share it. Exit codes of `voice-agent prove`: 0 all scenarios passed, 1 some failed, 3 setup
problem.

You can also run the harness directly:

```sh
voice-agent prove --model scripted --audio file --scenarios all
voice-agent prove --model ollama:qwen3-vl:8b --audio device --speech human --scenarios S1,S3
voice-agent prove --report prove-evidence/ --results docs/RESULTS.md   # merge evidence into the results page
```

The eleven scenarios (typing into an editor, answering about the screen, confirmation yes / no /
silence, the kill hotkey, the focus pin, speech to text accuracy, spoken reply, the hidden
overlay, stop during a confirmation) and every flag are in [docs/PROVING.md](docs/PROVING.md).

## What has been proven

[docs/RESULTS.md](docs/RESULTS.md) is generated from evidence folders, never edited by hand. A
cell says "proven" only when a real harness run passed. As of now:

- **Windows: green on GitHub Actions** (`windows-latest`, CPU only). The scripted planner and the
  real vision model `qwen3-vl:4b-instruct` each passed 10 of 11 scenarios on a real Windows
  desktop: screen capture, UI Automation labels, typing into Notepad, voice confirmations, the
  kill hotkey, the focus pin, stop during a confirmation and the hidden overlay. Two things are
  **not proven on Windows yet**: the runners have no sound device, so speech went in as WAV files
  (the `file` audio path, not a real microphone) and the spoken reply (S9) could not be recorded.
  Running `scripts/prove_my_pc.ps1` on a PC with a microphone and speakers is what proves those.
- **Linux: green.** The real vision model passed 11 of 11 on GitHub Actions and in a container,
  with speech through a virtual microphone device and the spoken reply recorded.
- **macOS: green** on GitHub Actions (`macos-15`, Apple Silicon): the scripted planner passed
  11 of 11 and the real vision model (`qwen3-vl:4b-instruct`, the same one as Windows and Linux)
  passed both scenarios it gets there: it typed a spoken request into TextEdit and answered a
  spoken question about the screen out loud. Speech went through a virtual microphone device
  (BlackHole) and the spoken reply was recorded. A planning step takes several minutes on these
  virtual machines, so CI gives the real model two scenarios; `scripts/prove_my_mac.sh` runs all
  eleven on a real Mac.

The known gaps are listed in [docs/LEFTOVERS.md](docs/LEFTOVERS.md).

## Using it

| Do this | Windows | macOS | Linux |
|---|---|---|---|
| Talk (push to talk) | hold right Ctrl | hold right Option | hold right Ctrl |
| Stop everything | Ctrl+Alt+K | Ctrl+Option+Cmd+K | Ctrl+Alt+K |
| Also stops | Esc three times anywhere; Esc or STOP in the overlay | same | same |
| Emergency stop | slam the mouse into a screen corner | same | same |
| Interrupt a spoken reply | press the talk key again | same | same |
| Confirm a risky step | say "yes" or "no", or press Yes / No (Y / N) in the overlay | same | same |
| Type instead of talking | the overlay's text box, or `voice-agent text "..."` | same | same |
| Quit | the overlay's x button, or Ctrl+C in the terminal | same | same |

The keys are configurable (`hotkeys.push_to_talk`, `hotkeys.kill`). Other audio modes:
`voice-agent run --mode hands_free` (always listening) or `--mode wake_word` (needs the `wake`
extra). Push to talk is the safer default.

**The overlay** floats at the top right, on top of other windows. It shows the state, what you
said, the current step (with the text it is about to type), the step log with how long each step
took, and the confirmation card. Click "Details" on the card to see exactly what will run: keys,
the full web address, or the script. The overlay keeps itself out of the agent's view: it is
excluded from screen captures (so it is also missing from your own screenshots and screen
shares), masked in screenshots, never read from the accessibility tree, and clicks on it are
refused. After you click the overlay, the agent switches back to the app you were using before it
acts. On Windows it has no taskbar button or Alt-Tab entry; on a Mac it shows on every Space.

**Confirmations** are short and about the outcome ("Send this email in Mail?"). A clear "yes"
approves. Any "no" ends the task. "Stop", "cancel" or "never mind" stops the whole turn. Silence
or anything unclear counts as no. To give a different instruction instead, hold the talk key (or
type in the overlay) and say it: "no, change the subject to Lunch instead". It runs as a new
request and asks again before anything risky. An answer heard without the talk key only counts as
yes or no.

**It only acts in the app it looked at.** Right before every click or keystroke it checks which
app and window are in front. If a different one came forward, it tries once to bring the right
app back; if that fails it does nothing and says "I stopped because a different app came to the
front."

**`voice-agent text`** runs one typed turn. It never acts in the terminal you typed the command
in: pass `--app NAME` (for example `--app Notepad` or `--app TextEdit`), or it uses the app you
were in before the terminal. `--dry-run` logs actions instead of performing them, `--no-speak`
prints the reply. Exit codes: 0 done, 1 failed, 2 cancelled, 3 setup problem (Ollama down, model
missing, no screen access), reported as one line without a traceback (add `-v` for details).

**Other commands**

| Command | What it does |
|---|---|
| `voice-agent models` | installed Ollama models and the preset each matches |
| `voice-agent skills` | saved skills |
| `voice-agent say "hello"` | text to speech test |
| `voice-agent transcribe file.wav` | speech to text test |
| `voice-agent config path` / `init` / `show` | where the config lives, write the defaults (`--force` overwrites), show the effective config |
| `voice-agent doctor --json` | the environment as JSON (useful in bug reports) |

Every command takes `-v` for debug logs, `--dry-run`, and `--config PATH`.

### Skills

A skill is a Markdown file in the `skills` folder next to `config.toml`:

```markdown
---
name: morning routine
triggers: [good morning, start my day]
apps: [Calendar, Mail]
---
1. Open Calendar and tell me my first meeting today.
2. Open Mail and read me the subjects of unread messages from today.
```

Say a trigger at the start of a sentence ("hey, good morning") or "run my morning routine". A
negated trigger ("don't check my email") never fires. The model also sees the skill names and can
pick one itself. Files are re-read when the folder changes. Risky steps inside a skill still ask.

## Configuration

`voice-agent config path` prints where the file lives; `voice-agent config init` writes the
defaults.

| OS | Config file | Logs |
|---|---|---|
| Windows | `%LOCALAPPDATA%\voice-agent\voice-agent\config.toml` | `%LOCALAPPDATA%\voice-agent\voice-agent\logs\voice-agent.log` |
| macOS | `~/Library/Application Support/voice-agent/config.toml` | `~/Library/Application Support/voice-agent/logs/voice-agent.log` |
| Linux | `~/.config/voice-agent/config.toml` | `~/.local/share/voice-agent/logs/voice-agent.log` |

Any key can be overridden with an environment variable named `VA_<SECTION>__<KEY>`, for example
`VA_OLLAMA__VISION_MODEL=qwen3-vl:4b`. Unknown keys and variables are reported with a
did-you-mean (also in `doctor`).

```toml
[ollama]
host = "http://127.0.0.1:11434"   # must be this machine unless privacy.allow_remote_ollama
vision_model = "qwen3-vl:8b"      # reads the screen and picks actions
# planner_model = "qwen3:14b"     # optional text model: two-model mode (vision describes, planner decides)
planner_num_predict = 1024        # output cap for planner calls (room for its reasoning)
# planner_think = false           # the planner's `think`; unset = the model's default
# coords = "norm1000"             # norm1000 | pixels | element; default comes from the model preset
temperature = 0.1
num_ctx = 8192
num_predict = 512                 # output cap per call
# num_gpu = 0                     # layers on the GPU; 0 = CPU only (faster on a virtual GPU); unset = Ollama decides
think = false                     # skip hidden reasoning (much faster on qwen3 models)
keep_alive = "30m"                # how long Ollama keeps the model loaded ("30m", or seconds; -1 = forever)
warmup = true                     # load the model at startup so the first request isn't slow
request_timeout_s = 120.0

[audio]
mode = "push_to_talk"             # push_to_talk | hands_free | wake_word | off
stt = "auto"                      # auto | mlx_whisper | faster_whisper | whispercpp | pocketsphinx
stt_model = "small.en"
stt_device = "auto"               # faster-whisper: auto (CUDA float16 when usable, else CPU int8) | cuda | cpu
whispercpp_url = "http://127.0.0.1:8178"
tts = "auto"                      # auto | say | sapi | piper | kokoro | espeak | none
# tts_voice = "Zira"              # an installed SAPI voice on Windows; a `say` voice such as "Samantha" on a Mac
# tts_rate = 180
# input_device = "USB Microphone" # microphone name or index; unset = the system default
vad_threshold = 0.015
silence_ms = 900                  # this much silence ends an utterance (hands-free)
max_utterance_s = 30.0
wake_word = "hey_jarvis"
confirm_listen_s = 8.0

[hotkeys]
push_to_talk = "ctrl_r"           # default: "alt_r" on macOS, "ctrl_r" on Windows and Linux
kill = "<ctrl>+<alt>+k"           # default: "<ctrl>+<alt>+<cmd>+k" on macOS
triple_esc_stops = true

[screen]
max_image_side = 1280             # screenshots are downscaled to this before they reach the model
draw_marks = true                 # numbered marks on elements the model can click by id
max_elements = 300                # accessibility walk limit
prompt_max_elements = 120         # elements listed in the prompt (focused and interactive first)
use_accessibility = true
enable_web_accessibility = true   # macOS: expose web content of Chrome/Electron apps whose tree is empty
                                  # (sets AXManualAccessibility on that app; false = never touch other apps)

[agent]
max_steps = 25
turn_timeout_s = 300.0
settle_ms = 600                   # pause after each action before looking again
max_consecutive_errors = 3
history_turns = 6
dry_run = false

[safety]
confirm_timeout_s = 20.0
extra_risky_labels = []           # more button words that should always ask
extra_comms_apps = []             # more apps where Enter means "send"
allow_applescript = true          # macOS; still always confirmed
allow_open_url = true

[ui]
overlay = true
menubar = true                    # macOS: used when the overlay window (pywebview) is not installed
host = "127.0.0.1"                # loopback only
port = 0                          # 0 = a free port

[privacy]
allow_remote_ollama = false

[debug]
save_captures = false
log_typed_text = false
log_level = "INFO"
```

Chrome and Electron apps (Slack, VS Code, Discord and others) may hide their content from
accessibility until asked. On a Mac, the first time such an app comes back nearly empty,
voice-agent sets `AXManualAccessibility` on it (Chromium browsers also get
`AXEnhancedUserInterface`) and turns both off again when it quits. On Windows it reads the window
once more after the app exposes its content. Other apps are never changed.

## Safety

Every step goes through a rule-based gate before it runs: **allow**, **confirm** or **block**.

- **Asks first:** sends, deletes, payments, sign-ins, installs, Enter in a terminal, running code
  in IDEs and script tools, AppleScript and Shortcuts, links that carry data or point at this
  computer.
- **Never runs:** typing into password fields, AppleScript that reaches a shell, non-web URL
  schemes (`javascript:`, `file:`, app schemes), unknown key names, input aimed at the overlay.
- Text on screen cannot talk the gate out of asking: it ignores why the model wants to act.
- Stop is a hard stop: no further input is sent after it, even in the middle of typing.

The gate is a heuristic that reads labels and window titles that apps control, so watch the
overlay the first few times you use it in a new app. The full model and its known limits are in
[docs/SAFETY.md](docs/SAFETY.md).

## Privacy

- Ollama must be on this machine (loopback) unless you set `privacy.allow_remote_ollama`.
- Speech to text and text to speech run locally. There is no telemetry.
- Screenshots and audio stay in memory. They are written to disk only with `debug.save_captures`.
- Logs redact typed text, secrets and the overlay token.
- The overlay server listens on 127.0.0.1 only and needs a per-run token; other web pages cannot
  drive it.
- The overlay window is excluded from screen capture, so it does not show up in your own
  screenshots or screen shares either.
- Clipboard: on Windows, text with non-ASCII characters is typed as Unicode key events, and only
  multi-line text is pasted (kept out of Clipboard History). On a Mac, long or non-ASCII text is
  pasted, so clipboard managers may record it; the previous text clipboard is restored, images or
  files on it are not. Short text is typed as key presses that assume a US keyboard layout.
- `voice-agent prove` and the prove scripts write screenshots, audio and a recording of the test
  windows to `prove-evidence/`; they send nothing anywhere.

## Troubleshooting

Start with `voice-agent doctor`; re-run a failing command with `-v` and check the log (paths in
[Configuration](#configuration)).

### Windows

| Symptom | Fix |
|---|---|
| `Activate.ps1 cannot be loaded because running scripts is disabled` | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, then activate again |
| `py` is not recognized | install Python with `winget install Python.Python.3.12` (or python.org with the launcher), then open a new terminal |
| "Can't reach Ollama" | start the Ollama app from the Start menu (it lives in the tray), or run `ollama serve` |
| `ollama ps` shows CPU instead of GPU | update the GPU driver; a model too big for the GPU spills to the CPU, so try `qwen3-vl:4b` |
| It hears nothing | turn on both microphone switches in Settings > Privacy & security > Microphone (`voice-agent doctor --fix-permissions`) |
| Speech to text device says CPU on an NVIDIA GPU | `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12` |
| Clicks do nothing in Task Manager or an admin window, hotkeys go quiet | the window runs as administrator (UIPI); run voice-agent from an administrator terminal |
| Clicks land off target | doctor's DPI awareness row should say `per_monitor_v2`; keep the target window on the main display |
| The overlay opens in the browser | install the Microsoft Edge WebView2 Runtime |
| Notepad restores old tabs during `prove` | close Notepad before running the harness |

### macOS

| Symptom | Fix |
|---|---|
| "Can't reach Ollama" | open the Ollama app, or run `ollama serve` |
| It can't see the screen / black screenshots | grant Screen & System Audio Recording to your terminal app, then quit and reopen it |
| It clicks by coordinates and never names buttons | grant Accessibility (a grant made while it runs is picked up without a restart) |
| The hotkeys do nothing | grant Input Monitoring; turn off Secure Keyboard Entry (Terminal or iTerm2 menu); make sure no password prompt is focused |
| It hears nothing | grant Microphone; doctor reports "denied" and the log says "digital silence" |
| Permissions granted but still denied | they went to a different app than the one you launch from; check doctor's "Permissions go to" row |
| An AppleScript step hangs | macOS is waiting for you to allow Automation for that app |
| `zsh: no matches found: .[mac]` | quote the extra: `pip install -e '.[mac]'` |

### Any OS

| Symptom | Fix |
|---|---|
| "model ... isn't installed" | `ollama pull qwen3-vl:8b`, or use a model you have (doctor names it) |
| "Your window seems to be on another display" | only the main display is seen in v0.1; move the window there |
| "I stopped because a different app came to the front" | keep the target app in front while it works, or name it with `--app` |
| "Say which app to act on with --app NAME" | `voice-agent text --app Notepad "..."` |
| First request is slow | the model loads once; `keep_alive` keeps it loaded afterwards |
| Wrong or flaky actions | try a bigger model, or two-model mode with `planner_model`; report what happened with the `-v` log |

## Development

```powershell
pip install -e ".[windows,dev]"     # Windows
python -m pytest -q
```

```sh
pip install -e '.[mac,dev]'         # macOS (or '.[desktop,audio,overlay,dev]' on Linux)
python -m pytest -q
```

About 1,770 tests run against fakes (a scripted stand-in for Ollama, rendered fake screens with
matching accessibility trees, fake Win32 / UI Automation / SAPI and fake pyobjc modules, a
recording executor, fake microphone and speech) plus the real overlay server and its JavaScript
under Node (one test skips without `node`).

Extras in `pyproject.toml`: `windows`, `mac`, `desktop`, `audio`, `overlay`, `linux`,
`pocketsphinx`, `piper`, `kokoro`, `wake`, `all`, `dev`.

CI: three GitHub Actions workflows (`.github/workflows/prove-linux.yml`, `prove-windows.yml`,
`prove-macos.yml`) run the real-run harness with the scripted planner and a small Ollama model on
hosted runners and upload the evidence. How they work, their limits and how to fold their
evidence into [docs/RESULTS.md](docs/RESULTS.md) are in [docs/CI.md](docs/CI.md). Design notes:
[docs/DESIGN.md](docs/DESIGN.md).
