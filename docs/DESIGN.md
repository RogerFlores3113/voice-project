# voice-agent design

A voice-driven computer-use agent on local Ollama models, modeled on ChatGPT's Sky for Mac: a
floating assistant that sees the screen, acts inside apps and answers out loud. Setup and usage
are in the [README](../README.md); the safety rules are in [SAFETY.md](SAFETY.md); module names
other code relies on are in [CONTRACTS.md](CONTRACTS.md).

Status: v0.1. Built and tested on Linux with fakes (scripted Ollama, rendered screens, fake
pyobjc, fake audio). The Mac paths have not run on a real Mac yet: see
[MAC_SMOKE_TEST.md](MAC_SMOKE_TEST.md).

## Goals

1. Talk, it acts: push-to-talk (default), hands-free or wake word; local STT; a vision model that
   reads the screen; an executor that clicks, types, scrolls, presses keys, opens apps and runs
   (confirmed) AppleScript and Shortcuts.
2. Sky paradigms: an always-on-top overlay, "what's on my screen?" answers, follow-ups that keep
   context, short spoken replies with barge-in, user-written skills.
3. Local and private: Ollama on loopback unless opted in, no telemetry, screenshots in memory.
4. Safe: risky steps confirmed by voice or overlay, a hard Stop, a kill hotkey, the corner
   fail-safe.
5. Swappable parts behind small protocols, each with a fake for tests.

Non-goals for v0.1: cloud models, displays other than the main one, a signed .app bundle, a
shell action.

## Architecture

```
hotkey / wake word -> mic -> VAD -> STT -> utterance
                                            |
        Agent turn loop: observe -> Brain.decide -> SafetyGate -> (confirm) -> Executor
                                            |
                          TTS reply + EventBus -> overlay (FastAPI websocket)
```

One asyncio process. Blocking work (capture, AX, pyautogui, STT) runs in worker threads. With
the overlay window, pywebview owns the main thread and the asyncio loop runs in a background
thread.

| Package | Role |
|---|---|
| `brain/` | Ollama client, prompts with a context budget, tolerant JSON parsing, grounding, two-model mode, readiness check and warm-up |
| `safety/` | the gate (context tiers, labels, keys, scripts, URLs) and strict yes/no parsing |
| `agent.py`, `confirm_broker.py` | turn loop, confirmations (voice and overlay race), stop and cancellation |
| `screen/` | capture, accessibility snapshot per platform, the Observer, fake scenes |
| `actions/` | desktop executor (pyautogui), macOS helpers (open, AppleScript, Shortcuts, activation) |
| `audio/` | mic + VAD, STT and TTS backends, wake word |
| `ui/` | overlay server and page, pywebview window, menu bar, global hotkeys |
| `runtime.py`, `cli.py`, `doctor.py` | wiring, startup checks, commands |

## Key decisions

**Observation.** One `observe()` builds an `Observation`: a screenshot of the main display
downscaled to `screen.max_image_side`, the frontmost app and window title, and up to
`screen.max_elements` accessibility elements renumbered 1..N in reading order and drawn as
numbered marks. It also carries a `fingerprint` (quantized thumbnail plus element labels) so the
brain can tell when an action changed nothing.

**macOS accessibility.** A breadth-first AX walk with a per-message timeout and a wall-clock
budget that is enforced inside the per-attribute fallback too; a busy subtree is skipped instead
of waited out. Tables and lists are read through their visible rows. Chromium and Electron apps
(by bundle id or Electron framework), or any app showing an empty web area, get
`AXManualAccessibility` once per process when their tree comes back nearly empty (Chromium
browsers also `AXEnhancedUserInterface`), are re-read, and are restored at shutdown. Elements
carry a field's current `value` and a control's `checked` state (never for password fields).
A late Accessibility grant is picked up without a restart.

**The agent never watches or drives itself (D4).** The overlay window is excluded from captures
(`NSWindow.sharingType = none`), reports its frame so the Observer masks it with gray, and AX
snapshots skip our own process (falling back to the last other app). Elements under the overlay
are dropped and the gate refuses pointer actions on it; its frame comes from pywebview's own
window geometry (the page's JavaScript report is only a fallback). The overlay runs as an
accessory app (no Dock icon) on every Space.

**Focus pin (D7).** Right before every executor call the agent reads the real frontmost app. If
it is the agent itself (overlay, the CLI's terminal) or not the app the gate judged, it
re-activates the judged app once; if that fails, it does not act, says "I stopped because a
different app came to the front." and ends the turn. `voice-agent text` acts on `--app NAME` or
the app behind the terminal, never the terminal itself.

**Grounding.** Set-of-marks element ids first; model-native coordinates (norm1000 for Qwen3-VL,
pixels of the image actually sent for Qwen2.5-VL) as a fallback. Out-of-range coordinates are an
error the model sees, not a clamp.

**Brain.** One action per call, JSON schema output, `think` off and `num_predict` capped by
default, a token budget that trims the element list and history to fit `num_ctx`. Two-model mode
lets a text planner decide from the vision model's description. A repeat guard warns the model,
then ends the turn, when the same action keeps changing nothing.

**Safety.** Risk comes mainly from context (comms, terminal and power apps), plus risky labels,
destructive keys, scripts and data-carrying URLs. Details in SAFETY.md.

**Confirmations (D2).** Spoken prompts name the outcome; the overlay card adds the technical
detail. Any negation is no and ends the task; hedges are unclear; "stop" ends the turn.
Listening starts after our own speech has finished, audio heard during playback is dropped, and
transcripts that echo the prompt are discarded.

**Stop is a hard stop (D3).** The executor checks a cancel flag between sub-operations (typing is
chunked), a new turn cannot act until the old action has returned, and the corner fail-safe is a
kill in every mode. Only the newest pending utterance runs.

**First run (D6, D14).** `run` checks Ollama, the models and the screen, warms the model and the
speech recognizer up (every STT backend has `warmup()`) and only then says "Ready"; problems are spoken once and shown with the fix. `text` raises the same
problems as one friendly line with exit code 3. `doctor` checks every permission that can be
checked (including Input Monitoring and the microphone authorization), names the app
permissions attach to, suggests an already-pulled model, reports unknown config keys, and
`--fix-permissions` triggers the macOS prompts.

**Privacy.** Loopback Ollama unless `privacy.allow_remote_ollama`; local STT/TTS only;
screenshots and audio never written unless `debug.save_captures`; logs redact typed text, secrets
and the overlay token; the overlay server is loopback-only with a per-run token, Origin and Host
checks and a strict CSP.

## Testing

Everything is tested on Linux: `tests/stub_ollama.py` (scripted Ollama), `screen/scenes.py`
(rendered fake screens with matching AX trees), fake pyobjc modules for the macOS AX, capture and
permission code, `RecordingExecutor`, fake mic/STT/TTS, the overlay server through FastAPI's test
client, and the real overlay JavaScript under a DOM shim in Node. What only a Mac can prove is
the smoke test.

## Known limits

- Only the main display is captured; a window elsewhere triggers a notice.
- The capture APIs (`CGDisplayCreateImage`) are deprecated in the macOS 15 SDK; ScreenCaptureKit is
  the planned replacement.
- With the overlay window shown there is no menu bar icon (rumps and pywebview both want the main
  thread).
- Open context menus belong to the app element, not the window, so they are not in the snapshot.
- A handoff of web sub-tasks to Search's MCP server is a possible extension, not built.
