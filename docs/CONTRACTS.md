# Module contracts (for contributors)

These are the public names each module exposes. Code against these, not against internals. All shared models are in `voice_agent/models.py`, config in `voice_agent/config.py`, events in `voice_agent/events.py`, protocols in `*/base.py`, fakes in `*/fake.py`.

## brain (`voice_agent/brain/`)
- `ollama.py`: `class OllamaClient(host: str, timeout_s: float, allow_remote: bool = False)`; `async chat(model, messages: list[dict], images: list[bytes] | None = None, format_schema: dict | None = None, options: dict | None = None, keep_alive: str | None = None) -> str` (assistant content); `async list_models() -> list[str]`; `async ensure_model(name) -> None` raises `ModelMissing` with a "run `ollama pull NAME`" message; `class OllamaError(RuntimeError)`, `class OllamaUnavailable(OllamaError)`, `class ModelMissing(OllamaError)`. Constructor raises `ValueError` for non-loopback host unless allow_remote.
  - `async chat_full(model, messages, images=None, format_schema=None, options=None, keep_alive=None, timeout=None, ...) -> ChatReply` (`content`, `thinking` (never parsed as the answer), `done_reason`, `prompt_tokens`, `output_tokens`, `total_ms`).
  - `async load(model, keep_alive=None, options=None) -> None` loads a model without generating.
  - `async capabilities(model) -> set[str] | None` ("vision", "thinking"... from /api/show; None when unknown).
- `prompts.py`: `SYSTEM_PROMPT`, `ACTION_SCHEMA: dict` (JSON schema for `{"thought", "action"}`), `build_messages(obs, conversation, turn, coord_mode, skill_text=None) -> list[dict]`.
- `parse.py`: `parse_decision(text: str) -> Decision` (raises `ParseError`), tolerant of code fences, trailing prose, single quotes, missing `action` wrapper.
- `grounding.py`: `ground(action, obs, coord_mode) -> tuple[point | None, point2 | None]` in screen points; raises `GroundingError` when an element id is unknown, coordinates are missing for a pointer action, or they fall outside the image. `describe_target(action, obs, coord_mode="norm1000") -> str` names what an action is aimed at (`button "Send"`). `normalize_app_name(name) -> str` ("/Applications/Mail.app" -> "Mail").
- `__init__.py`: `class Brain(cfg: Config, client: OllamaClient)`, `async decide(obs, conversation: list[Turn], turn: Turn, skill_text: str | None = None) -> Decision`. Two-model mode when `cfg.ollama.planner_model` is set. `make_brain(cfg) -> Brain`.
  - `async warmup(force=False) -> bool` loads the model(s) (honours `ollama.warmup`); raises `OllamaError` on failure.
  - `async check_ready() -> list[str]`: problems that would stop the first request, as sentences with the exact `ollama pull` command and an installed alternative ([] = ready).
  - `last_stats: dict` (model_ms, prompt/output tokens, done_reason, total_ms of the last decide).
  - `repeat_streak(turn) -> int`: steps in a row that repeated the same action with no visible effect; the agent ends the turn at `STUCK_STOP_AT` (the prompt warns from `STUCK_WARN_AT`).

## safety (`voice_agent/safety/`)
- `gate.py`: `class SafetyGate(cfg: SafetyConfig)`; `check(action: Action, obs: Observation, point: tuple[int, int] | None = None, point2: tuple[int, int] | None = None, typed_so_far: str = "") -> Verdict` (`typed_so_far`: text the agent already typed into the same field this turn, put in front of a `type` action's text for the URL and secret rules). `decision` is `"block"`, `"confirm"` or `"allow"`; `prompt` is a plain sentence like "I'm about to click Send in Mail. Should I go ahead?".
- `confirm.py`: `parse_yes_no(text: str) -> bool | None` (True only for a clear yes; False for a clear no; None when unclear, which callers treat as no).
- `patterns.py`: data only.

## agent (`voice_agent/agent.py`, `voice_agent/confirm_broker.py`, `voice_agent/skills.py`)
- `class Agent(cfg, brain, observer, executor, gate, bus, tts, confirmer, skills=None)`:
  - `async handle_utterance(text: str) -> TurnResult`
  - `stop(reason: str = "user") -> None` cancels the current turn (thread safe: may be called from a hotkey thread via `loop.call_soon_threadsafe`).
  - `state: str`, `conversation: list[Turn]`, `busy: bool`.
- Observer protocol: `async observe() -> Observation`.
- `class ConfirmationBroker(bus, tts, listen: Callable[[float], Awaitable[str]] | None, timeout_s)`: `async ask(prompt: str) -> bool` (emits `confirm_request`, speaks the prompt, races overlay answer vs spoken answer vs timeout; default False); `resolve(request_id: str, approved: bool, via: str = "overlay") -> bool`; `cancel_all()`.
- `skills.py`: `class Skill(name, triggers: list[str], body: str, apps: list[str])`; `class SkillLibrary(dir: Path)`: `load()`, `all() -> list[Skill]`, `match(utterance) -> Skill | None`, `get(name) -> Skill | None`.

## audio (`voice_agent/audio/`)
- `make_stt(cfg: AudioConfig) -> STT`, `make_tts(cfg: AudioConfig) -> TTS`, `make_input(cfg: AudioConfig) -> AudioInput | None` (None when sounddevice missing), `make_wake(cfg) -> WakeWord | None`. Missing optional deps give a clear `BackendUnavailable(name, install_hint)` exception, never an ImportError at import time.
- `capture.py`: `MicInput`, `EnergyVAD`, `segment(audio) -> list[np.ndarray]`. `MicInput.record_utterance(timeout_s, *, pre_roll=True)` is bounded (raises `MicStalled` when the stream stops mid-speech); `MicInput.discard_buffered()` drops the pre-roll ring; `is_digital_silence(audio)` spots a denied macOS mic.
- `stt.py`: every backend (`FasterWhisperSTT`, `MlxWhisperSTT`, `WhisperCppSTT`, and `FakeSTT`) has `async warmup()` that loads the model now (raises on failure).

## screen (`voice_agent/screen/`)
- `make_observer(cfg: Config, screen: Screen | None = None, a11y: Accessibility | None = None, bus=None, exclude_rect: Callable[[], rect | list[rect] | None] | None = None) -> Observer`
- `observer.py`: `class Observer(screen, a11y, screen_cfg, bus=None, exclude_rect=None)` builds an `Observation`: captures, downscales to `max_image_side`, masks `exclude_rect()` (the overlay, screen points) with gray and drops elements under it, draws numbered marks when `draw_marks`, fills `screen_size`, `image_size`, `excluded_rects` and `fingerprint` (16 hex chars; equal means the screen did not change). Emits a notice when the frontmost window is not on the main display.
- `make_screen() -> Screen`, `make_accessibility(platform=sys.platform, *, web_accessibility=True) -> Accessibility` pick the platform backend and fall back to a `NullAccessibility` (`available=False`). On macOS the AX backend is returned even without permission (`available` re-checks it each time); it never reads this process (the overlay), records `last_window_frame`, fills `UIElement.value` / `checked`, and `restore_web_accessibility() -> int` turns off the web accessibility switches it set (call at shutdown).
- `macos.py`: `autorelease_pool()`, `TargetTracker` / `TRACKER` (last frontmost app that is not the agent; `add_self(pid)` marks another pid, e.g. the CLI's terminal, as "the agent").
- `windows.py` (Windows): `frontmost_window() -> WindowInfo(hwnd, name, pid, title) | None`, `frontmost_app() -> (name, pid) | None` (process name without .exe; UWP frame windows resolved to the app), `front_window_title(pid)`, `app_behind(skip_pids)`, `activate_app(name_or_pid, timeout_s=1.0) -> bool` (SetForegroundWindow, AttachThreadInput, double Alt tap; verified), `ancestor_pids()`, `input_blocked(pid)` (UIPI), `Win32` (ctypes layer; every function takes `api=` for tests), shares `macos.TRACKER`.
- `dpi.py` (Windows): `enable_dpi_awareness()` (per-monitor v2; called on `import voice_agent`), `current_awareness()`, `system_scale()`, `executor_divisor()`, `physical_to_executor(rect, divisor)`.
- `scenes.py`: `scene(name) -> tuple[FakeScreen, FakeAccessibility]` for `"mail_compose"`, `"finder"`, `"browser_injection"`, `"notes"`, `"desktop"`; images rendered with Pillow, elements with matching bboxes.

## actions (`voice_agent/actions/`)
- `make_executor(cfg: Config) -> Executor` (RecordingExecutor with logging when `agent.dry_run`).
- `desktop.py`: `class DesktopExecutor(platform: str = sys.platform)`.
- `mac.py`: helpers `open_app`, `run_applescript`, `run_shortcut`, `paste_text` (used by DesktopExecutor on darwin), `frontmost_app() -> (name, pid) | None`, `activate_app(name_or_pid, timeout_s=1.0) -> bool`.
- `windows.py` (Windows): `open_app(name)` (known names, Start menu `Get-StartApps` + `shell:AppsFolder`, App Paths; never a shell or PATH), `open_url(url)`, `paste_text(text, press_paste)` (kept out of Clipboard History), `type_unicode(text)` (SendInput Unicode), `check_input_allowed()`.
- `keys.py`: `canonical_keys(keys, platform=None) -> tuple[str, ...]`, shared by the gate and the executor. `base.py`: `FailSafeTriggered(ActionError)` (the corner fail-safe; a kill).

## ui (`voice_agent/ui/`), `cli.py`, `runtime.py`
- `runtime.py`: `class Runtime(cfg, warnings=None)`: `build()` wires everything; `async run_forever()`; `async text_turn(text, app=None) -> TurnResult` (raises `SetupError` for setup problems); `overlay_rect` (set by the UI server).
- `ui/server.py`: `create_app(runtime_like, token: str) -> FastAPI` where runtime_like exposes `agent`, `bus`, `broker`, `submit_utterance(text)`, `stop()`, and optionally `ptt_press()`, `ptt_release()`, `toggle_listening()`, `request_shutdown()` and a settable `overlay_rect`. Websocket commands: `utterance`, `stop`, `confirm`, `mic`, `mic_toggle`, `frame` (`x, y, w, h` in screen points, validated and clamped), `quit`, `ping`. `confirm_request` events may carry `detail` (shown collapsible on the card); `step` may carry `summary`, `target`, `timing` and `preview` (the text a `type` step is about to type, already masked when secret; shown in the "Now" card); `step_result` may carry `timing` (ms per phase) or `duration_ms`. A `step_result` without a matching `step` row is ignored.
- `ui/overlay.py`: `run_overlay(url, *, on_closed=None, on_frame=None)`; `frame_sink(rt)` builds an `on_frame` that stores pywebview's native window frame on `rt.overlay_rect` and sets `rt.overlay_frame_native`, after which the page's `frame` messages are ignored.
- `ui/hotkeys.py`: `HotkeyManager(...)`: `start()`, `stop()`, `kill_available`; events pynput marks as injected (posted by us) are ignored.
- `ui/hotkeys.py` on Windows: `win_vk_char(key, keyboard)` (ctrl+letter matching), `HARNESS_TAG` (dwExtraInfo of the proof harness's SendInput keys, handled like real keys).
- `doctor_win.py`: `windows_checks(doctor, probe=None)`, `fix_permissions_windows(...)`, `WindowsProbe`.
- `cli.py`: `main(argv=None) -> int`. `doctor.py`: `run_checks(cfg, **injectables) -> list[Check]`, `model_fix(name, installed, role)`, `fix_permissions()`, `SetupError(message, fix)`.
