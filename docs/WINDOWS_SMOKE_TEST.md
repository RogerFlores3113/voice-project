# Windows smoke test

The first real run of voice-agent on a Windows PC. The Windows code has only been exercised on
Linux with fakes (a fake Win32 layer, fake UI Automation, fake SAPI), so each step is a claim to
verify. Work top to bottom; later steps assume earlier ones pass. Mark each step pass / fail /
partial and note anything surprising.

Record: Windows edition and build (`winver`), GPU and driver (`nvidia-smi`), RAM, displays and
their scale (Settings > System > Display: 100 %, 125 %, 150 %...), the terminal (Windows Terminal,
PowerShell, cmd), Python version, Ollama version, and `git rev-parse HEAD`.

Run everything from a normal (not administrator) PowerShell unless a step says otherwise.

## Setup

1. **Install.**
   `py -3.12 -m venv .venv`, `.venv\Scripts\Activate.ps1`, `pip install -e .[windows,dev]`.
   Expect: installs without compiling anything; `voice-agent --version` prints `voice-agent 0.1.0`.
   If activation is refused, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

2. **Tests on Windows.** `python -m pytest -q`
   Expect: all pass (one may skip when `node` is not installed). The `test_win_*` files run the
   same logic as on Linux, now next to the real modules.

3. **Model on the GPU.** `ollama pull qwen3-vl:8b`, run one request
   (`ollama run qwen3-vl:8b "hi"`), then `ollama ps`.
   Expect: the PROCESSOR column says `100% GPU`. With a 16 GB card, `qwen3-vl:8b` fits entirely.

4. **Doctor.** `voice-agent doctor`
   Expect: no traceback, and these rows OK: Ollama, the model, UI Automation ("UIAutomationCore
   ready"), DPI awareness (`per_monitor_v2` and your display scale, e.g. 150 %), Microphone
   privacy, Ollama GPU ("100% on the GPU", or "no model is loaded right now" before step 3),
   Speech to text device ("CUDA (float16)" on an NVIDIA GPU with the CUDA libraries, else "CPU
   (int8)" with a hint), Text to speech `sapi`, WebView2 runtime, Global hotkeys. ffmpeg is a WARN
   until it is installed (only `voice-agent prove` needs it). "macOS permissions" says not
   applicable.

5. **Microphone privacy.** Turn off Settings > Privacy & security > Microphone > "Let desktop apps
   access your microphone", run `voice-agent doctor`.
   Expect: Microphone privacy FAIL naming that switch. Run `voice-agent doctor --fix-permissions`:
   the Microphone page of Settings opens, it waits for Enter, and after you turn the switch back on
   it says "Microphone: allowed." and exits 0.

6. **CUDA speech model.** If step 4 said CPU because of missing libraries, run
   `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12` and repeat step 4.
   Expect: "CUDA (float16)". `voice-agent transcribe some.wav` (any short recording) prints the
   words; the log line `faster-whisper on cuda (float16)` appears with `-v`.

## First turns

7. **Dry run.** Open Notepad, then in the terminal:
   `voice-agent text --dry-run --app Notepad "what's on my screen?"`
   Expect: Notepad comes to the front (even though the terminal was in front: this exercises the
   foreground-lock workaround); the reply describes Notepad, not the terminal; exit code 0
   (`echo $LASTEXITCODE`).

8. **Never the terminal.** Click Notepad, then the terminal, and run
   `voice-agent text --dry-run "what's on my screen?"` without `--app`.
   Expect: a warning that it acts on Notepad (the app behind the terminal), Notepad comes to the
   front. With no other window open (minimize everything), expect `setup error: Say which app to
   act on with --app NAME` and exit code 3. It must never type into the terminal, also in Windows
   Terminal tabs.

9. **Real text turn.** In a new Notepad document:
   `voice-agent text --app Notepad "type hello world"`.
   Expect: "hello world" appears in Notepad once; nothing in the terminal. Note seconds per step.
   Repeat with "type café crème" (typed with Unicode key events, not the clipboard: Win+V history
   shows nothing new) and with a two-line text (pasted; Win+V history still shows nothing new and
   your previous clipboard text is back afterwards).

10. **Clicks land where the buttons are (DPI).** On a display at 125 % or 150 %:
    `voice-agent text --app Notepad -v "open the Edit menu"`.
    Expect: the Edit menu opens (the click hit the menu, not a point off by the scale factor).
    Repeat with Calculator: "press 7 then plus then 8 then equals" gives 15. If you have a second
    monitor at a different scale, put Notepad on the main display and repeat.

11. **Focus pin.** `voice-agent text --app Notepad "type the alphabet slowly five times"`, and while
    it types, click File Explorer. Expect: it brings Notepad back once, or stops with "I stopped
    because a different app came to the front." Nothing is typed into Explorer.

12. **Labels from UI Automation.** `voice-agent text --dry-run --app Explorer -v "what buttons can you
    see?"` in a folder with hundreds of files (details view). Expect: the log lists toolbar and
    navigation labels and only the visible file rows; the snapshot finishes in under about 2 s.

## Voice and overlay

13. **Run.** `voice-agent run`
    Expect: the overlay at the top right (rendered by WebView2), "Getting ready...", then a spoken
    "Ready." in the SAPI voice. The overlay has no taskbar button and no Alt-Tab entry, and stays
    on top of other windows.

14. **Push to talk.** In Notepad, hold **right Ctrl**, say "type good morning", release.
    Expect: listening, transcribing, thinking, acting; the text appears in Notepad; a short spoken
    reply. Note how long transcription takes (CUDA: well under a second for short commands).

15. **Barge-in.** Ask "what's on my screen?" and press right Ctrl while it answers. Expect: speech
    stops immediately.

16. **Confirmation by voice.** Open PowerShell (a second window), ask "type dir and press enter".
    Expect: typing happens, then one spoken question before Enter (PowerShell is a terminal, so
    Enter always asks). Say "no": nothing runs. Repeat and say "yes": the command runs once.

17. **Confirmation by overlay.** Repeat step 16 and click Yes on the overlay. Expect: Enter goes to
    PowerShell, not to the overlay, even though the click focused the overlay.

18. **Stop.** Ask for something long ("type the alphabet slowly five times") and press
    **ctrl+alt+K** mid-way. Expect: typing stops within a fraction of a second, "Okay, stopped."
    Repeat with Esc three times and with the overlay's STOP button. On a keyboard layout with AltGr
    (German, French...), ctrl+alt+K must still work.

19. **Corner fail-safe.** During a multi-step task, throw the mouse into a screen corner.
    Expect: "Stopped: you moved the mouse to a screen corner." in both `run` and `text` mode.

20. **The overlay is invisible to the agent.** Move the overlay over Explorer's toolbar and ask
    "what buttons can you see?". Expect: Explorer's buttons, no Stop/Yes/No. Press Win+Shift+S
    (Snipping Tool) or PrintScreen: the overlay is not in your own screenshot either (expected:
    `WDA_EXCLUDEFROMCAPTURE`). Ask it to click something under the overlay: it refuses.

## Windows specifics

21. **Administrator windows (UIPI).** Open Task Manager (it runs elevated) and ask "click the
    Processes tab". Expect: a notice that Task Manager runs as administrator and the step fails
    with that message, instead of clicks silently doing nothing. Hold right Ctrl while Task
    Manager is in front: nothing happens (expected: Windows hides keys from non-admin hooks),
    the overlay buttons still work. Run voice-agent from an administrator terminal and repeat:
    it works, and doctor's Administrator row says so.

22. **Store apps.** Ask "open Calculator", then "open Settings".
    Expect: both open (Calculator is found through the Start menu list, Settings through
    `ms-settings:`); "open Settings" asks first (a power app). The frontmost app is reported as
    `CalculatorApp` / `SystemSettings`, not `ApplicationFrameHost`.

23. **Chromium and Electron.** Open Gmail in Edge or Chrome, then Slack or Teams. With `-v`, ask
    "what can you click here?". Expect: web buttons by name. If the first answer is short, the
    log says the app "had not exposed its web content yet" once, and the next read has the names.

24. **Comms safety.** In new Outlook (`olk`) or Teams, write a message and ask the agent to press
    ctrl+Enter. Expect: it asks before sending. In Explorer, select a test file and ask it to press
    Delete, then ctrl+D: each asks first.

25. **Windows 11 Notepad tabs.** With two Notepad tabs open, ask it to type into the second tab.
    Expect: the text lands in the tab in front; the focus pin notices a tab switch (title change)
    and looks again before typing.

## Proof harness

26. **Prove, scripted.** Install ffmpeg (`winget install Gyan.FFmpeg`, new terminal), close Notepad,
    then `voice-agent prove --model scripted --audio file --scenarios all`.
    Expect: Notepad and a classic PowerShell console titled `va-terminal` open and close by
    themselves, a `pythonw` window titled `va-other` appears for S7, and the evidence folder has
    `report.md`, `video.mp4` and per-step screenshots. Note which scenarios pass.

27. **Prove with a virtual microphone.** Install VB-Audio Virtual Cable, then
    `voice-agent prove --model scripted --audio device`. Expect: env.json shows
    `audio_route: cable` and `mic_input_device: CABLE Output (VB-Audio Virtual Cable)`.

## Filing results

- Logs: `%LOCALAPPDATA%\voice-agent\voice-agent\logs\voice-agent.log` (the config file sits in the
  same folder: `voice-agent config path`; typed text and secrets are redacted). Re-run failing steps
  with `-v`.
- `voice-agent doctor --json > doctor.json` captures the environment.
- Write the results into this file under a dated "Results" heading (step number, pass/fail,
  seconds per step where relevant, notes).
- Do not attach screenshots that show private content; describe them instead.
