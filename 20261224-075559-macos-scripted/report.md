# voice-agent prove: macos / scripted / audio device

Started 2026-12-24T07:55:59+00:00 UTC, took 151.0 s: .
Speech to text: faster_whisper. Speech out: say. Spoken words came from: synth.

Real run: real screen capture, accessibility tree, mouse and keyboard, microphone path, speech to text, speech output and overlay window. The planner is **scripted** (no vision model can run here): it emits each scenario's steps, grounded by label on the live observation.

| id | scenario | status | evidence |
|---|---|---|---|

## Run notes

- TextEdit was already running, so its own text settings apply (automatic capitalization or correction can change typed text); quit it before a run for exact text probes.
- Script Editor was already running, so its own text settings apply (automatic capitalization or correction can change typed text); quit it before a run for exact text probes.
- macOS permissions: responsible process /opt/hca/hosted-compute-agent; Accessibility not granted; Apple Events allowed for every target app.
- Planner: scripted (no vision model can run in this environment). Perception, grounding, gating, confirmation, speech and execution are the real agent's.
- Harness: the agent did not get ready (['Screen Recording permission not granted: System Settings > Privacy & Security > Screen & System Audio Recording, enable the app that launched voice-agent (Terminal, iTerm2, VS Code...; permissions attach to the launching app), then quit and reopen it. `voice-agent doctor --fix-permissions` opens the right pane.'])

Files: [env.json](env.json), [events.jsonl](events.jsonl), [agent.log](agent.log)

Reproduce: `voice-agent prove --model scripted --audio device --scenarios all --out /Users/runner/work/voice-project/voice-project/evidence --record --keep-going`
