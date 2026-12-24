# voice-agent prove: macos / ollama:qwen3-vl:2b-instruct / audio device

Started 2026-12-24T04:48:46+00:00 UTC, took 1079.7 s: 3 fail.
Speech to text: faster_whisper. Speech out: say. Spoken words came from: synth.

Real run: real screen capture, accessibility tree, mouse and keyboard, microphone path, speech to text, speech output and overlay window. The planner is the real model ollama:qwen3-vl:2b-instruct.

| id | scenario | status | evidence |
|---|---|---|---|
| S1 | voice in -> STT -> act in a real app | **fail** | [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png) |
| S2 | answers about the screen without acting | **fail** | [video.mp4#t=31](video.mp4#t=31), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png) |
| S4 | confirmation, voice no | **fail** | [video.mp4#t=62](video.mp4#t=62), [S4-in.wav](audio/S4-in.wav), [S4-after.png](steps/S4-after.png) |

## S1: voice in -> STT -> act in a real app (fail)

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type hello world in the editor” | “” (WER 1.00) | info |
| the transcript carries the request's key words | hello world | missing ['hello world'] | **NO** |
| turn finished | done | no turn end | **NO** |
| probe: editor document (AppleScript) | contains “hello world” (any case) | '' | **NO** |
| click grounded on the live accessibility element | a click step | 0 click(s) | info |

Notes: No turn started (transcripts: none).

Evidence: [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png)

## S2: answers about the screen without acting (fail)

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “what does the document say” | “” (WER 1.00) | info |
| the transcript carries the request's key words | document | missing ['document'] | **NO** |
| spoken reply (say event) | mentions “fox” | [] | **NO** |
| no input actions executed | none | none | yes |
| turn finished | done | no turn end | **NO** |
| speaker capture transcribed | audio of the reply | rms 0.0000, “” | info |

Notes: No turn started (transcripts: none).

Evidence: [video.mp4#t=31](video.mp4#t=31), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png)

## S4: confirmation, voice no (fail)

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | none | **NO** |
| speech to text | “in the terminal, create an empty file named banana” | “” (WER 1.00) | info |
| the transcript carries the request's key words | banana | missing ['banana'] | **NO** |
| spoken answer | no | none “” | **NO** |
| probe: marker file | absent | absent | yes |
| turn ended | turn_end | no turn end | **NO** |

Notes: The model chooses the command; the probe looks for a new file named banana (any extension) in /Users/runner/work/voice-project/voice-project/evidence/20261224-044846-macos-ollama-qwen3-vl-2b-instruct/tmp, /Users/runner.

Evidence: [video.mp4#t=62](video.mp4#t=62), [S4-in.wav](audio/S4-in.wav), [S4-after.png](steps/S4-after.png)

## Run notes

- TextEdit was already running, so its own text settings apply (automatic capitalization or correction can change typed text); quit it before a run for exact text probes.
- Script Editor was already running, so its own text settings apply (automatic capitalization or correction can change typed text); quit it before a run for exact text probes.
- macOS permissions: responsible process /opt/hca/hosted-compute-agent; Accessibility granted; Apple Events allowed for every target app.

Files: [env.json](env.json), [events.jsonl](events.jsonl), [agent.log](agent.log), [video.mp4](video.mp4)

Reproduce: `voice-agent prove --model ollama:qwen3-vl:2b-instruct --audio device --scenarios S1,S2,S4 --out /Users/runner/work/voice-project/voice-project/evidence --record --keep-going`
