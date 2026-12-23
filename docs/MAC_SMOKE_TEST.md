# Mac smoke test

The first real run of voice-agent on a Mac. Everything below has only been exercised on Linux
with fakes, so each step is a claim to verify. Work top to bottom; later steps assume earlier
ones pass. Mark each step pass / fail / partial and note anything surprising.

Record: macOS version, chip (M1/M2/M3/Intel), RAM, displays (built-in, external, arrangement),
terminal app, Python version, Ollama version, and `git rev-parse HEAD` if the code is in git.

## Setup

1. **Install.**
   `uv venv`, `source .venv/bin/activate`, `uv pip install -e '.[mac,dev]'` (or pip in a venv).
   Expect: installs without compiling anything; `voice-agent --version` prints `voice-agent 0.1.0`.
   Keep the venv active for every later step.

2. **Tests on the Mac.** `python -m pytest -q`
   Expect: all pass (one may skip when `node` is not installed).

3. **Model.** `ollama pull qwen3-vl:8b` (or reuse `qwen2.5vl:7b`), then `voice-agent models`.
   Expect: the model is listed with its preset and marked `<- vision`; exit code 0.

4. **Doctor before permissions.** `voice-agent doctor`
   Expect: Ollama and the model OK; "Permissions go to" names your terminal app; Accessibility,
   Screen Recording, Input Monitoring FAIL (or WARN) with `--fix-permissions` hints; Microphone
   permission "not asked yet" or FAIL. No traceback.

5. **Permissions.** `voice-agent doctor --fix-permissions`
   Expect: it walks Accessibility, Screen Recording, Input Monitoring and Microphone one at a
   time. For each missing one: the system prompt, then exactly one System Settings pane opens
   with your terminal app already listed (no manual "+" needed), and it waits for Enter before
   re-checking. The microphone prompt's answer is picked up before it moves on. Quit and reopen
   the terminal app, run `voice-agent doctor` again: every permission row OK. Inside tmux, the
   "Permissions go to" row names the terminal app (iTerm2) or says "the terminal app that
   started the tmux server", never "tmux".

## First turns

6. **Dry run without the screen.** Temporarily turn Screen Recording off for the terminal and run
   `voice-agent text --dry-run "what's on my screen?"`.
   Expect: one `setup error: ... Screen Recording ...` line plus a `fix:` line, exit code 3
   (`echo $?`), no traceback. Turn the permission back on.

7. **Dry run.** `voice-agent text --dry-run --app TextEdit "what's on my screen?"`
   Expect: TextEdit comes to the front (even though `text` runs without an AppKit run loop); the
   reply describes TextEdit (not the terminal); the trace shows each step with a duration; exit
   code 0.

7b. **Never the terminal.** Click TextEdit, then the terminal, and run
   `voice-agent text --dry-run "what's on my screen?"` without `--app`.
   Expect: a warning that it acts on TextEdit (the app behind the terminal), TextEdit comes to the
   front, and the reply describes TextEdit. With only the terminal open (quit other apps or use a
   fresh Space with nothing else on it), expect `setup error: Say which app to act on with --app
   NAME` and exit code 3. It must never type into the terminal.

8. **Real text turn.** Open a new TextEdit document, then
   `voice-agent text --app TextEdit "type hello world"`.
   Expect: "hello world" appears in TextEdit, typed once, nothing typed into the terminal.
   Note the seconds per step from the trace.

8b. **Focus pin.** Run `voice-agent text --app TextEdit "type the alphabet slowly five times"` and,
   while it types, click the terminal or Finder.
   Expect: it brings TextEdit back once, or stops with "I stopped because a different app came to
   the front." Nothing is ever typed into the app you clicked. Repeat with a TextEdit window on
   another Space.

9. **Labels from accessibility.** `voice-agent text --dry-run --app Finder "what buttons can you see?"`
   with `-v`. Expect: the log shows element labels (toolbar buttons, sidebar items), not only
   coordinates. Open a Finder list view with hundreds of files: the snapshot still finishes in
   under about 2 s and includes the toolbar.

## Voice and overlay

10. **Run.** `voice-agent run`
    Expect: overlay at the top right, "Getting ready..." and "Loading the speech model…", then a
    spoken "Ready." once both the vision model and the speech model are loaded (on a first run the
    speech model may still be downloading after 60 s: then "Ready." comes with a notice that speech
    is still loading; note how long it took). No "Python" icon
    in the Dock or in cmd+Tab. The overlay stays visible when you switch Spaces and over a
    full-screen app.

11. **Push to talk.** In TextEdit, hold right Option, say "type good morning", release.
    Expect: the pill goes listening, transcribing, thinking, acting; the text appears in TextEdit;
    a short spoken reply. The orange mic indicator stays on while voice-agent runs (expected).

12. **Spoken reply and barge-in.** Ask "what's on my screen?" and press right Option while it is
    answering. Expect: speech stops immediately.

13. **Confirmation by voice.** In Mail, open a new message to yourself with a subject and body,
    then say "send it". Expect: one spoken question about the outcome ("Send this email in
    Mail?"), no key chords read aloud; the overlay card shows the same question and "Details" with
    the keys. Say "no". Expect: nothing is sent, a short acknowledgement, the turn ends.
    Repeat and say "yes": the mail is sent once.
    Repeat and answer "no, change the subject to Lunch instead" without pressing the talk key:
    expect "Okay, I didn't do that. What would you like instead?" and the overlay's waiting card;
    nothing else runs. Repeat, but hold right Option while you say it: expect "Okay, I'll change
    the subject to Lunch instead." and then the new request runs (still asking before any send).

14. **Echo check.** Repeat step 13 on laptop speakers with no headphones and say nothing.
    Expect: the agent does not approve itself from its own voice; after the timeout it counts as no.

15. **Confirmation by overlay.** Repeat step 13 and click Yes on the overlay (Yes is disabled for
    a moment, focus starts on No). Expect: the send goes to Mail, not to the overlay, even though
    the click focused the overlay.

16. **Stop.** Ask for something long ("type the alphabet slowly five times") and press
    ctrl+alt+cmd+K mid-way. Expect: typing stops within a fraction of a second, nothing more is
    typed, "Okay, stopped." Repeat with Esc three times, and with the overlay's STOP button.

17. **Corner fail-safe.** During a multi-step task, throw the mouse into a screen corner.
    Expect: "Stopped: you moved the mouse to a screen corner." and no further actions, in both
    `run` and `text` mode.

## Apps and edge cases

18. **Chrome and Slack labels.** Open Gmail in Chrome, then Slack. In each, with `-v`, ask "what
    can you click here?". Expect: web content buttons appear by name (the log says the app was
    asked to expose web content, once per app: Chrome gets `AXManualAccessibility` and
    `AXEnhancedUserInterface`, Slack only `AXManualAccessibility`). Clicking an unlabeled icon in
    Slack asks first. Mail, Finder and Calculator are never asked (no such log line). After
    quitting voice-agent, Chrome's window animations and window-manager tools (Rectangle,
    Magnet) behave normally again.

19. **The agent never sees or clicks itself.** Move the overlay over a target app's toolbar and ask
    "what's on my screen?". Expect: the reply never mentions STOP, Yes/No or "voice-agent"; with
    `debug.save_captures = true` the saved screenshot shows a gray box (or nothing) exactly where
    the overlay is, and nowhere else (in particular not over the top-left corner, the Apple menu
    or a Finder sidebar). Move the overlay and repeat: the gray box follows it. Ask it to click
    something under the overlay: it refuses or asks you to move it. Your own screenshot (cmd+shift+4)
    does not show the overlay either (expected).

19b. **The overlay is hidden from the agent.** Open Mail with a message selected and drag the
    overlay over Mail's toolbar. Ask "what buttons can you see?". Expect: Mail's buttons (Reply,
    Archive, Delete and so on) and no Stop, Yes, No, Details or talk button in the answer, and no
    element named "voice-agent" in the `-v` log's element list. Then say "click the Stop button".
    Expect: nothing is clicked; the agent says there is no such button or that the step isn't
    allowed (the gate blocks the overlay's area), and the overlay stays as it was.

20. **Second display.** Put a Mail window on an external display and ask "what's on my screen?".
    Expect: a notice that the window seems to be on another display (v0.1 sees only the main one).

21. **Two-model mode.** Set `planner_model = "qwen3:14b"` (or another text model you have) and
    repeat steps 8 and 13. Expect: it works; note seconds per step and memory use.

22. **Late permission grant.** Start `voice-agent run` with Accessibility off, then turn it on.
    Expect: the next turn uses labels without restarting.

22b. **Typed-text preview.** Ask it to type a sentence into TextEdit. Expect: the overlay's "Now"
    card shows the text in quotes before it appears in TextEdit, and no "step N ok" rows appear for
    spoken replies.

23. **Secure Input.** Focus a password field (or turn on Terminal > Secure Keyboard Entry) and run
    `voice-agent doctor`. Expect: a "Secure keyboard entry" warning; hotkeys do nothing until it
    is off.

24. **Input source switch.** While `voice-agent run` is up, switch keyboard input source and press
    Caps Lock a few times. Expect: no crash (pynput reads keyboard layouts off the main thread).

## Filing results

- Logs: `~/Library/Application Support/voice-agent/logs/voice-agent.log` (typed text and secrets
  are redacted). Re-run failing steps with `-v` for debug detail.
- `voice-agent doctor --json > doctor.json` captures the environment.
- Write the results into this file under a dated "Results" heading (step number, pass/fail,
  seconds per step where relevant, notes), or into an issue once the project has a repository.
- Do not attach screenshots that show private content; describe them instead.
