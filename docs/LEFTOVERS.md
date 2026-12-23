# Leftover list (v0.1)

What is known to be missing or weak after three persona review rounds. Ordered by how much it matters for daily use. Items 1 to 3 are the first things to do after the Mac smoke test.

## Needs a real Mac first
1. Everything in docs/MAC_SMOKE_TEST.md. No code here has run on macOS, against a real Ollama model, a real microphone or real speakers. The fixes for focus switching, TCC permissions, Retina coordinates, accessibility speed and the overlay window are written against the real APIs and tested with fake pyobjc modules only.
2. Model quality. Prompts, the set-of-marks rendering and the coordinate handling were reviewed for qwen3-vl:8b and qwen2.5vl:7b, but no real model has driven a real screen yet. Expect prompt tuning after the first real runs.
3. Speech round trip. The faster-whisper, mlx-whisper, piper, kokoro and openWakeWord paths are written and unit tested with fakes; model downloads were blocked in the build container, so no real audio has gone through them.

## Safety gaps accepted for v0.1 (see docs/SAFETY.md)
4. Unlabeled clicks outside comms and power apps are allowed (otherwise screenshot-only mode would ask on every click). In a browser whose accessibility tree is empty, a click on an icon-only button is not checked.
5. Short http(s) links with little data in them are opened without asking, so a determined prompt injection could leak a few words through a URL.
6. Secret detection is shape based. Near-misses (partial card numbers, unusual key formats) get through.
7. Hands-free mode can in theory hear its own speech or a background voice. Answers heard by the hands-free listener are never treated as new instructions, and the echo guard drops the agent's own prompt, but push-to-talk is the safer default and stays the default.
8. The focus pin compares the app, pid and window title. Two windows of the same app with the same title are not told apart.

## Missing Sky-style features
9. A summon hotkey that shows and focuses the overlay, and auto-listening after the agent asks a question.
10. A spoken "stop" while the agent is busy in hands-free mode (the hotkey, the overlay Stop button and the screen-corner fail-safe all work).
11. Handing web sub-tasks to Search's MCP server (`lba mcp`). The design leaves room for it; nothing is built.
12. A native non-activating panel (NSPanel) for the overlay. The current pywebview window takes focus when clicked; the agent compensates by re-activating the target app before acting. When the overlay falls back to a browser tab, that re-activation cannot tell the tab apart from your own browser.

## Platform limits
13. Only the main display is captured. A frontmost window on another display triggers a notice.
14. Screen capture uses Quartz/mss, not ScreenCaptureKit. Fine on current macOS, but Apple is moving capture to ScreenCaptureKit.
15. After you grant Screen Recording, the terminal app usually has to be restarted before capture works.
16. Restoring web accessibility at shutdown turns the Chromium/Electron switches off even if another tool had turned them on.
17. The overlay may open on the wrong display on multi-monitor setups.
18. Linux (AT-SPI) is best effort. Windows (UI Automation, focus switching, DPI, SAPI, the overlay's capture exclusion, the proof adapter) is written against the real APIs to the depth of the macOS code but has only run against fakes on Linux: docs/WINDOWS_SMOKE_TEST.md and a `windows-latest` harness run are the first real proof.
19. No signed and notarized .app bundle; run from a terminal.

## Code-level lows
20. Some events are emitted from a worker thread (observer notices); harmless today because the bus is thread tolerant, but worth moving to the loop.
21. A push-to-talk answer can race the broker's own listener during a confirmation; both outcomes are safe.
22. Qwen's native tool-call output format and "label instead of id" replies are not parsed; they cause a retry.
23. Set-of-mark tags can cover short labels in dense toolbars.

## Windows specifics (after the first real run)
24. Windows 11 Notepad opens a file as a new tab in an existing window by default; the proof adapter closes only its own tab (ctrl+W, then "Don't save"). If Notepad's session restore brings tabs back, close Notepad before running `voice-agent prove`.
25. Elevated (administrator) windows ignore input from a non-elevated agent and hide keys from its hotkeys (UIPI). The agent detects it and says so, but cannot work around it short of running as administrator; a signed build with `uiAccess` would be the real fix.
26. The overlay is excluded from captures with `WDA_EXCLUDEFROMCAPTURE` (Windows 10 2004+). On older builds it falls back to `WDA_MONITOR` (black in captures) and the observer's gray mask. Because of the exclusion the proof harness cannot find the overlay's STOP button by colour on screen and falls back to the kill hotkey (S11).
27. The harness's synthetic keys are tagged (`dwExtraInfo`) so the hotkey listener accepts them; real proof of the physical keyboard path needs a person at the PC (smoke test steps 14 and 18).
28. faster-whisper on CUDA needs cuBLAS 12 and cuDNN 9 DLLs; when they are missing it falls back to the CPU. A missing cuDNN found only at the first transcription is caught, but a crash inside the CUDA runtime itself would still end the process.
29. Only the primary monitor is captured. Mixed-DPI multi-monitor setups are handled by per-monitor awareness, but a window on a secondary monitor still gets the "another display" notice.
30. Context menus and drop-downs are read as separate popup windows of the same process (up to three); flyouts owned by another process (the Windows shell's own menus, some XAML popups) are not.
31. A Chromium or Electron window that is still empty after one re-read (some Electron apps only build their tree when a screen reader flag is set) falls back to screenshot-only; setting the system screen-reader flag is not done because it changes behaviour of every app.
