# CI: proving voice-agent on real Linux, Windows and macOS machines

Three GitHub Actions workflows run the real-run harness (`voice-agent prove`, see
[PROVING.md](PROVING.md)) on GitHub-hosted runners and keep the evidence. A fourth way, for your
own machines, is a script per OS (bottom of this page). The results page,
[RESULTS.md](RESULTS.md), is regenerated from the evidence folders these produce.

Nothing here has run on GitHub yet: the project has no GitHub repository. Everything below that
depends on GitHub's runners is marked as a claim to check on the first run.

## The workflows

| Workflow | Runner (default) | Desktop and apps | Audio path | Model |
|---|---|---|---|---|
| `.github/workflows/prove-linux.yml` | `ubuntu-24.04` (same as the dev container) | Xvfb + openbox, AT-SPI, mousepad, xterm | `device` (PulseAudio virtual mic) | CPU |
| `.github/workflows/prove-windows.yml` | `windows-latest` | the runner's desktop session, Notepad, PowerShell, UI Automation | `device` if VB-Audio Virtual Cable installs, else `file` | CPU |
| `.github/workflows/prove-macos.yml` | `macos-15` (Apple Silicon) | the runner's desktop session, TextEdit, Terminal, AppleScript | `device` if BlackHole installs, else `file` | CPU (see limits) |

Each job:

1. checks out the code and installs voice-agent the way a user would
   (`pip install -e ".[desktop,audio]"` plus `pocketsphinx` on Linux or `windows` on Windows, `.[mac]` on macOS);
2. installs Ollama the official way for that OS (Linux: the install script; Windows: the official
   `OllamaSetup.exe`, winget as a fallback; macOS: Homebrew), starts `ollama serve` with its
   models in a cached folder and pulls the model (fallback model if the first pull fails);
3. runs `voice-agent doctor --json` (saved as `doctor.json`);
4. runs `voice-agent prove --model scripted ...` and then `voice-agent prove --model ollama:<model> ...`,
   both with `--record --keep-going`;
5. writes `RESULTS-<os>.md` for this job, the job summary (each `report.md`), and uploads the
   whole evidence folder as an artifact, also when something failed;
6. fails the job unless both prove runs exited 0.

Triggers: every push to `main` (except changes that only touch `docs/` or Markdown files), and
by hand from the Actions tab ("Run workflow") or the GitHub CLI:

```sh
gh workflow run prove-linux.yml
gh workflow run prove-windows.yml -f model=qwen3-vl:2b -f scenarios=S1,S3,S8
gh workflow run prove-macos.yml -f runner=macos-26 -f audio=file
```

| Input | Default | Meaning |
|---|---|---|
| `model` | `qwen3-vl:2b` | Ollama vision model for the real-model run (1.9 GB, needs Ollama 0.12.7+) |
| `fallback_model` | `qwen2.5vl:3b` | pulled when `model` can't be |
| `scenarios` | `all` | `all` or a list like `S1,S3,S8` |
| `audio` | `auto` | `auto` uses `device` when a virtual mic exists, else `file`; or force one |
| `runner` | per OS, above | any runner label, for example `macos-26` or a larger runner |
| `run_ollama` | `true` | `false` runs only the scripted pass (fast, no model download) |

Concurrency: one run per workflow and branch; a new push cancels the older push run, manual runs
are never cancelled. Job timeout 240 minutes; the scripted pass has 60, the model pass 150.

Caches: pip (by `pyproject.toml`), Ollama models (by model names), and the Hugging Face cache
(faster-whisper's speech model). A 2B model is about 2 GB of the repository's 10 GB cache quota.

Settings passed to the agent through environment variables (CPU inference is slow):

| Variable | CI value | Why |
|---|---|---|
| `VA_OLLAMA__REQUEST_TIMEOUT_S` | `900` | one CPU call with an image can take minutes |
| `VA_SCREEN__MAX_IMAGE_SIDE` | `768` | fewer image tokens than the 1280 default |
| `VA_AGENT__MAX_STEPS` | `10` | a lost model gives up sooner |
| `VA_OLLAMA__KEEP_ALIVE` | `2h` | the model stays loaded between scenarios |
| `VA_DEBUG__LOG_LEVEL` | `DEBUG` | full `agent.log` in the evidence |
| `VA_AUDIO__STT` (macOS) | `faster_whisper` | mlx-whisper needs Metal, which the runner VM may not expose |
| `VA_UI__MENUBAR` (macOS) | `false` | no menu bar icon on a headless runner |

## What each run proves

- **`--model scripted`** drives everything real (screen capture, accessibility tree, mouse and
  keyboard, confirmation gate, kill hotkey, focus pin, overlay masking, speech to text and speech
  out) with a planner that emits each scenario's steps grounded on the live screen. It proves
  every row of RESULTS.md except "Real vision model planning" and "Ollama local-only".
- **`--model ollama:<model>`** repeats the scenarios with the real Brain and a real local model.
  That is what proves planning. A small model on a CPU runner is the weakest setting the project
  will ever run in: a failure there says "this model on this hardware", a pass is strong evidence.
  Your own machines (16 GB GPU, M-series Mac) are where the default `qwen3-vl:8b` belongs.
- **Audio path** is recorded in every report: `device` means the speech went through a real audio
  device into the agent's real microphone input; `file` means the same WAV went straight into the
  same speech to text. Only `device` proves the microphone path; both prove speech to text.

## Runner limits (and what is uncertain)

| | Linux | Windows | macOS |
|---|---|---|---|
| CPU / RAM (public repo) | 4 / 16 GB | 4 / 16 GB | 3 (M1) / 7 GB |
| CPU / RAM (private repo) | 2 / 8 GB | 2 / 8 GB | 3 (M1) / 7 GB |
| GPU | none | none | no GPU acceleration in the VM (assume CPU) |
| Sound card | none; PulseAudio null sinks stand in | none; Windows Audio service off by default | none; BlackHole is a software device |
| Screen | Xvfb 1440x900 | the runner session's resolution (often 1024x768) | the runner session's display |

Uncertain until the first run, and how each is handled:

- **macOS privacy (TCC).** Hosted macOS runners ship with SIP disabled. macOS charges every
  privacy permission to the *responsible process*, and on a hosted runner that is the runner agent
  (`/opt/hca/hosted-compute-agent`) for every process the job starts, whatever binary asks. The
  image (`configure-tccdb-macos.sh` in actions/runner-images) grants that agent Accessibility,
  Screen Recording and Microphone, but Apple Events only to Finder, System Events and Safari. The
  first macOS run (51471868825) showed the result: every Apple Event to TextEdit and Terminal hung
  for 15 s on a consent dialog nobody can click, while System Events answered, so every scenario
  errored. `scripts/macos_ci_tcc.sh` now finds the responsible process of the job's shell (and its
  ancestors, plus the known runner agents and the job's Python, ffmpeg and shells) and grants them
  Accessibility, Screen Recording, Microphone, PostEvent, Input Monitoring and Apple Events to
  TextEdit, Terminal, Script Editor, System Events and Finder, each Apple Events row carrying the
  target's code identity, in both TCC databases. The next step prints the rows
  (`ci-logs/tcc-after-grant.txt`) and sends a real Apple Event to each app with a 10 s timeout
  (`python -m voice_agent.prove.platform_macos --check`, `ci-logs/automation-check.json`). The
  harness probes the same apps at start: a missing permission fails the scenarios that need it
  at once with a message naming the app and the responsible process. TextEdit and Script Editor
  also have a route without Apple Events (`open -a` plus the Accessibility API), used when only
  Accessibility is granted. Apple documents none of this; the schema changes between releases
  and macOS 27 moves the user database (the script handles that path).
- **macOS Metal.** GitHub says its M1 runners have no GPU acceleration. Ollama then runs on the
  CPU (slow) or may fail to load the model; `ci-logs/ollama.log` says which. `macos-14` was retired
  in November 2026, so the default is `macos-15`; `macos-26` (= `macos-latest`) also works as an input.
  So the macOS real-model pass runs `qwen3-vl:2b-instruct` on S1, S2 and S4 only (inputs `model` and
  `model_scenarios` override it); the full real-model proof on a Mac comes from
  `scripts/prove_my_mac.sh` on real hardware. Run 51479519804's 4B pass took 4896 s without asking the
  model anything: the agent's microphone stream had stopped (see the BlackHole note),
  so every scenario waited out its model-step timeouts.
- **BlackHole on macOS.** `brew install --cask blackhole-2ch blackhole-16ch` installs CoreAudio drivers with sudo
  (passwordless on hosted runners) and the job restarts `coreaudiod`. Whether the device then
  appears in a hosted VM, and whether the job may record from it, is not documented anywhere;
  `ci-logs/audio-devices.txt` shows what macOS saw. Without it the run uses `file`. The agent records
  the BlackHole 2ch input (the harness sets `audio.input_device`; the first run recorded the
  default input, which is digital silence on the VM), and BlackHole 16ch is made the system output
  (`SwitchAudioSource`) so the S9 speaker monitor hears `say`. Opening an output stream on BlackHole 2ch while the agent
  recorded it made CoreAudio stop the agent's input stream (`AUHAL err -10863: cannot do in current
  context`), and every later phrase was silence (runs 51479519804, 51503366007). The harness now opens
  one output stream at setup, before the agent's microphone, and keeps it open; the agent's
  microphone reopens a stream that stops by itself. The speaker monitor keeps the loudest BlackHole
  16ch channel (macOS put `say` on the third). `ci-logs/audio-selftest.json` checks both loopbacks
  without the agent.
- **Virtual audio on Windows.** The runner has no audio endpoint at all, so SAPI cannot speak
  (`SPERR_NOT_FOUND`) and S9 has nothing to record. `scripts/windows_ci_audio.ps1` (run for every
  audio choice) starts the audio services, installs the Scream virtual sound card (its driver
  publisher is trusted first, then `devcon` creates the device) so SAPI has speakers and the
  harness can record them back through WASAPI loopback (`soundcard`, in the `prove` extra), and
  tries VB-Audio Virtual Cable through Chocolatey for the `device` path. The step log lists the
  audio endpoints it ended with; `ci-logs/sound-devices.txt` shows them too.
- **Windows desktop session.** The runner image makes Windows Terminal the default terminal; the
  job pins classic conhost (`HKCU\Console\%%Startup` delegation keys) so the confirmation
  scenarios' PowerShell window is a plain console. The harness starts it with no inherited
  standard handles (the first run passed the step's redirected handles down, and the window closed
  within a second or never showed) and falls back to a console of the default terminal, noting why.
- **Ollama on Windows.** The installer starts the tray app; the job stops it and runs its own
  `ollama serve` so models land in the cached folder.
- **Linux AT-SPI.** `pyatspi` is not on PyPI; it comes from apt (`python3-pyatspi`) and is built for
  Ubuntu's own Python, so the Linux job uses Ubuntu's Python 3.12 in a venv with system site
  packages instead of `actions/setup-python`. For the same reason `pip install -e ".[linux]"`
  cannot succeed today (that extra asks PyPI for `pyatspi`).
- **CPU time.** Eleven scenarios with a 2B model on 2 to 4 CPU cores can take more than an hour.
  Use `scenarios` to split work, or `run_ollama=false` for a quick scripted pass.

## Reading the artifacts

Each job uploads `prove-<os>-<run id>-<attempt>` (kept 30 days). Download with
`gh run download <run id>` or from the run page. Inside:

```
evidence/
  doctor.json                       voice-agent doctor --json before the runs
  RESULTS-<os>.md                   the results page for this job alone
  ci-logs/                          ollama.log, audio and TCC state, desktop logs (Linux)
  <timestamp>-<os>-scripted/        one evidence folder per prove run (format: PROVING.md)
    report.md, report.json          what passed, each check's expected vs actual
    video.mp4                       the whole run (when ffmpeg could record)
    steps/NN-<scenario>-<step>.png  what the agent saw at each step, with marks
    audio/<scenario>-in.wav         what was spoken in;  <scenario>-out.wav what the agent said
    events.jsonl, agent.log         every bus event and the agent's log
    env.json                        OS, versions, model digest, speech backends, screen, devices
  <timestamp>-<os>-<planner>/       the same for the real-model run (planner ollama:<model>)
```

Start with the job summary: it shows each run's exit code and pass count and embeds each
`report.md`. For a failure, open that scenario in `report.md` (the failing check says what was
expected and what the probe saw), then its `steps/` screenshots, then `agent.log`. Exit codes:
0 all selected scenarios passed, 1 some failed, 3 setup problem (no evidence folder may exist).

## Updating RESULTS.md

```sh
gh run download <run id> -D runs/<run id>          # once per workflow run
voice-agent prove --report runs/*/ prove-evidence/ --results docs/RESULTS.md
```

`--report` takes evidence folders or any folder above them and finds every `report.json`. A cell
turns "proven" only from a passing scenario in a real run; links point at the evidence folders,
so keep them next to the page (or commit the folders you cite).

## On your own machines

These scripts install into a venv, run doctor, run the scripted pass and the real-model pass, and
write the evidence under `prove-evidence/`. They never send anything anywhere; you send back the
one zip they print.

| Machine | Command |
|---|---|
| Windows PC | `powershell -ExecutionPolicy Bypass -File scripts\prove_my_pc.ps1` |
| Mac | `bash scripts/prove_my_mac.sh` |
| Linux / the dev container | `bash scripts/prove_linux_here.sh` (`--install-deps`, `--install-ollama`) |

The Windows and Mac scripts list your installed models with whether each can see images (from
Ollama's `/api/show` capabilities), suggest your best vision model (`qwen3-vl:8b` if installed,
then any other installed model that reports vision), and offer to pull `qwen3-vl:8b` when
none can. For the speech scenarios of the real-model run you choose how speech reaches your real
microphone: `human` (you read each phrase aloud), `speakers` (the computer says it and the mic
picks it up), `virtual` (VB-Cable / BlackHole when installed) or `file`. The `human` and
`speakers` modes need the harness's `--speech` option; until it exists the scripts say so and use
the virtual device or `file`. The scripted pass never needs you to speak.

On the Mac, grant permissions to your terminal app first (`voice-agent doctor --fix-permissions`;
the script offers it). Never run `scripts/macos_ci_tcc.sh` or `scripts/windows_ci_audio.ps1` on your
own machine: they refuse to run outside CI.

Helper scripts used by all of the above: `scripts/ollama_models.py` (local Ollama only: wait,
list with vision flag, best, ensure, check-vision), `scripts/detect_audio_path.py`,
`scripts/ci_summary.py`, `scripts/linux_install_deps.sh`, `scripts/linux_desktop_up.sh`.
