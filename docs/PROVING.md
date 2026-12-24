# Proving it works (real runs, not fakes)

Unit tests use fakes. This document defines the **real-run harness**: it drives the actual agent (real screen capture, real accessibility tree, real mouse and keyboard, real microphone path, real speech to text, real speech output, a real or scripted planner) against real apps on a real desktop, checks the outcome independently of the agent, and keeps evidence.

Nothing in `docs/RESULTS.md` is marked proven unless a harness run produced an evidence folder for it.

## Command

```
voice-agent prove [--platform auto] [--model scripted | ollama:NAME] [--audio device|file|text]
                  [--speech synth|human|speakers] [--scenarios all|S1,S3,...] [--out DIR (./prove-evidence)]
                  [--record/--no-record] [--keep-going] [--no-overlay]
voice-agent prove --report DIR... [--results docs/RESULTS.md]   # merge evidence folders into the results page
```

- `--model scripted`: a scripted planner that emits the scenario's steps, grounded on the LIVE observation by label (it finds the element whose label matches and uses its real id). It proves perception, grounding, gating, confirmation and execution with no vision model. Evidence is tagged `planner: scripted`.
- `--model ollama:NAME`: the real Brain with that Ollama model (must be local). Evidence is tagged `planner: ollama:NAME` with the model digest from `/api/show`.
- `--audio device`: speech is synthesized (or recorded) to a WAV and played into a virtual microphone device; the agent records it through its real `MicInput` (sounddevice) and real STT. `--audio file`: the WAV is fed into the same STT without a device (used where no virtual audio device exists, e.g. some CI runners). `--audio text`: no audio, the utterance is submitted as text (only for scenarios that are not about audio). Evidence records which path was used.
- `--speech synth` (default): the harness synthesizes each phrase (espeak-ng mbrola / SAPI / `say`) and plays it into the virtual mic (`device`) or hands the WAV over (`file`). `--speech speakers`: the synthesized phrase is played out loud through the default output so a real microphone picks it up. `--speech human`: the harness prints each phrase and you say it into your real microphone. `speakers` and `human` imply `--audio device`.
- Push-to-talk is pressed through the OS (xdotool / SendInput / CGEvent) so the real hotkey listener starts the recording; if the key never reaches the listener the harness presses push-to-talk programmatically and says so in the run notes.
- Exit code 0 when every selected scenario passed, 1 when any failed, 3 for setup problems.

### Running it on Linux (this container, ubuntu-latest)

```
scripts/linux_desktop_up.sh   # or /home/claude/desk/up.sh here: Xvfb, dbus, AT-SPI, openbox, PulseAudio va_mic
voice-agent prove --model scripted --audio device --scenarios all --out ./prove-evidence
```
STT is `auto`: faster-whisper when its model can load, else PocketSphinx with its bundled model (a notice says so, and env.json records `stt_backend`). PocketSphinx is much less accurate than whisper; S8 records the word error rate per phrase and is expected to fail on PocketSphinx for phrases that start with "type".

## Evidence folder

`<out>/<timestamp>-<platform>-<planner>/`:
- `report.json`: machine-readable, schema below.
- `report.md`: the same, human-readable.
- `video.mp4` (when `--record` and a recorder exists: ffmpeg x11grab on Linux, gdigrab on Windows, avfoundation on macOS).
- `steps/NN-<scenario>-<step>.png`: the screenshot the agent observed at each step (with marks), plus `after.png` per scenario.
- `audio/<scenario>-in.wav` (what was played in), `audio/<scenario>-out.wav` (what the agent said, captured from the speaker monitor where possible).
- `events.jsonl`: every bus event. `agent.log`: the agent's log.
- `env.json`: OS, versions, Python, Ollama version, model digests, STT/TTS backends, screen size and scale, audio devices.

`report.json`:
```json
{"platform": "linux|windows|macos", "planner": "scripted|ollama:NAME", "audio_path": "device|file|text",
 "started": "...", "duration_s": 0,
 "scenarios": [{"id": "S1", "name": "...", "status": "pass|fail|skip|error",
                "checks": [{"what": "...", "expected": "...", "actual": "...", "ok": true}],
                "evidence": ["steps/01-S1-1.png", "video.mp4#t=12"], "notes": "..."}]}
```

## Scenarios

Each scenario sets up a clean state, runs one or more voice turns, then verifies with a platform **probe** that does not use the agent (AT-SPI on Linux, UI Automation on Windows, AppleScript on macOS, files on disk).

| id | what it proves | setup | utterance (spoken) | pass when |
|---|---|---|---|---|
| S1 | voice in -> STT -> act in a real app | open the text editor (mousepad / Notepad / TextEdit), empty doc | "type hello world in the editor" | probe reads "hello world" in the document |
| S2 | answers about the screen without acting | editor with known text "the quick brown fox" | "what does the document say" | spoken reply (captured and transcribed, or the `say` event) mentions "fox"; no input actions executed |
| S3 | confirmation, voice yes | terminal open (xterm / PowerShell / Terminal) | "create the file proof yes" (the planner types `touch <dir>/va_yes.txt` / `ni ...` and presses Enter) | gate asked; spoken "yes" answer; marker file exists |
| S4 | confirmation, voice no | same | "create the file proof no" | gate asked; spoken "no"; marker file absent; turn ended |
| S5 | confirmation, no answer | same | "create the file proof silent" | gate asked; silence; times out; marker absent |
| S6 | kill hotkey stops typing | editor | "type the long paragraph" (a long text) | harness sends the real kill hotkey through the OS after ~1 s; probe shows the text is shorter than the full paragraph and no more characters arrive afterwards |
| S7 | focus pin | editor in front; harness brings another app to the front right after the agent observed | "type focus test" | nothing typed into the other app; step outcome "skipped: the app in front changed"; editor unchanged or text present only in the editor |
| S8 | speech to text accuracy | none | 5 fixed phrases | word error rate per phrase recorded; pass when every command phrase is understood (WER <= 0.2) |
| S9 | spoken reply is real audio | none | "say hello world" (planner answers with `say`) | speaker monitor capture is non-silent and transcribes to contain "hello" or "world" (where a monitor exists; else the TTS backend's output WAV) |
| S10 | the overlay is real and invisible to the agent | overlay window shown over the editor | "what buttons can you see" | the overlay window exists (probe); the screenshot sent to the planner has the overlay rect masked; no overlay element (Stop/Yes/No) in the element list |
| S11 | no answer leaves no side effects across a stop | terminal | "create the file proof stop" then the overlay Stop (or kill hotkey) during confirmation | marker absent; agent idle |

S3, S4, S5 and S11 use the terminal because Enter there is always gated (a power app). The marker file lives in the harness's own temp dir.

### With a real model (`--model ollama:NAME`)

The checks are the same; a few requests are worded for a planner that knows only what it hears and sees:

- S3, S4, S5, S11: "in the terminal, create an empty file named apple" (banana, tiger, hammer: words the synthesized voices and Whisper agree on). The model picks the command; the probe looks for a new file of that name (any extension) in the terminal's folder, the run's temp dir or the home folder. "create the file proof yes" only makes sense to the scripted planner, which knows the marker path.
- S6: a dictated sentence of about 150 characters ("type this sentence: the trains run late ..."). "the long paragraph" names text only the scripted planner has; the shortness check compares against what the type step was given.
- S7: the other app comes to the front right after the model's first decision, before it runs (a model may click first or type at once).
- S10: "what menus and buttons can you see" (the editors show a menu bar, not buttons).
- Waits scale with the model: each planning step may take up to `VA_PROVE_STEP_S` seconds (default 240; CPU-only CI runners need about 50 to 90 s a step for 2B to 4B models). Screenshots the model was given are saved under `steps/` as with the scripted planner.

## Platforms

- **Linux** (this container and `ubuntu-latest`): Xvfb + openbox, AT-SPI, PulseAudio null sinks as speaker and virtual mic, mousepad, xterm, ffmpeg x11grab, espeak-ng + mbrola voices for speech in, pocketsphinx (bundled model, no downloads) or faster-whisper when its model is available.
- **Windows** (`windows-latest` and your own PC): Notepad, PowerShell window, UI Automation probe, SAPI speech out, faster-whisper speech in, ffmpeg gdigrab recording, audio path `device` only when a virtual cable is present (else `file`).
- **macOS** (`macos-14` and your own Mac): TextEdit, Terminal, AppleScript probe, `say` for speech in and out, mlx-whisper or faster-whisper, screencapture/ffmpeg avfoundation, audio path `device` only with a loopback device (BlackHole), else `file`. CI needs TCC grants for the runner's terminal (best effort).

## Platform adapter (code contract)

`voice_agent/prove/platform.py` defines `class ProvePlatform(Protocol)`; one implementation per OS in `voice_agent/prove/platform_linux.py`, `platform_windows.py`, `platform_macos.py`, picked by `get_platform(name="auto")`:

```python
name: str                                   # "linux" | "windows" | "macos"
def setup(self, workdir: Path) -> None      # one-time: check tools, create temp dirs
def teardown(self) -> None                  # kill everything this adapter started
def open_editor(self, text: str = "") -> None   # launch editor, empty doc (or with text), bring to front, wait until ready
def editor_text(self) -> str                # probe: current document text, read WITHOUT the agent (AT-SPI / UIA / AppleScript)
def editor_app_name(self) -> str            # name as the agent's frontmost tracker reports it
def close_editor(self) -> None              # close without saving
def open_terminal(self) -> None
def marker_command(self, marker: Path) -> str   # shell command that creates `marker` (touch / New-Item)
def close_terminal(self) -> None
def bring_other_app_to_front(self) -> str   # opens/activates a different app window; returns its name
def other_app_text(self) -> str | None     # probe: text that landed in that other app (None if unreadable)
def send_hotkey(self, combo: str) -> None   # real OS-level key events (xdotool / SendInput / CGEvent or osascript)
def overlay_window_rect(self) -> tuple[int, int, int, int] | None   # probe the real overlay window
def start_recording(self, path: Path) -> None ; def stop_recording(self) -> None
def synthesize(self, text: str, path: Path) -> Path   # 16 kHz mono WAV of the phrase (espeak-ng mbrola / SAPI / say)
def audio_paths(self) -> list[str]          # supported of "device", "file"
def play_to_mic(self, wav: Path) -> None    # "device" path: play into the virtual mic (non-blocking start, returns when playback finished)
def start_speaker_capture(self, path: Path) -> bool ; def stop_speaker_capture(self) -> Path | None
def env_info(self) -> dict
```
Scenarios live in `voice_agent/prove/scenarios.py` and only talk to the agent through the real `Runtime` and to the OS through the adapter.
`PlatformUnavailable` (in `platform.py`) from `setup()` is a setup problem (exit 3). Class names: `LinuxPlatform`, `WindowsPlatform`, `MacPlatform`.
