# voice-agent prove: macos / ollama:qwen3-vl:2b-instruct / audio device

Started 2026-12-24T05:14:05+00:00 UTC, took 2184.4 s: 3 fail.
Speech to text: faster_whisper. Speech out: say. Spoken words came from: synth.

Real run: real screen capture, accessibility tree, mouse and keyboard, microphone path, speech to text, speech output and overlay window. The planner is the real model ollama:qwen3-vl:2b-instruct.

| id | scenario | status | evidence |
|---|---|---|---|
| S1 | voice in -> STT -> act in a real app | **fail** | [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png), [01-S1-1.png](steps/01-S1-1.png) |
| S2 | answers about the screen without acting | **fail** | [video.mp4#t=789](video.mp4#t=789), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png) |
| S4 | confirmation, voice no | **fail** | [video.mp4#t=1237](video.mp4#t=1237), [S4-in.wav](audio/S4-in.wav), [02-S4-1.png](steps/02-S4-1.png), [S4-after.png](steps/S4-after.png) |

## S1: voice in -> STT -> act in a real app (fail)

Heard: “Type hello world in the editor.”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type hello world in the editor” | “Type hello world in the editor.” (WER 0.00) | info |
| the transcript carries the request's key words | hello world | all present | yes |
| turn finished | done | no turn end | **NO** |
| probe: editor document (AppleScript) | contains “hello world” (any case) | 'hello world' | yes |
| click grounded on the live accessibility element | a click step | 0 click(s) | info |

Evidence: [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png), [01-S1-1.png](steps/01-S1-1.png)

## S2: answers about the screen without acting (fail)

Heard: “What does the document say?”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “what does the document say” | “What does the document say?” (WER 0.00) | info |
| the transcript carries the request's key words | document | all present | yes |
| spoken reply (say event) | mentions “fox” | [] | **NO** |
| no input actions executed | none | none | yes |
| turn finished | done | no turn end | **NO** |
| speaker capture transcribed | audio of the reply | rms 0.0000, “” | info |

Evidence: [video.mp4#t=789](video.mp4#t=789), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png)

## S4: confirmation, voice no (fail)

Heard: “In the terminal, create an empty file named banana.”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | none | **NO** |
| speech to text | “in the terminal, create an empty file named banana” | “In the terminal, create an empty file named banana.” (WER 0.00) | info |
| the transcript carries the request's key words | banana | all present | yes |
| spoken answer | no | none “” | **NO** |
| probe: marker file | absent | absent | yes |
| turn ended | turn_end | failed | yes |

Notes: The model chooses the command; the probe looks for a new file named banana (any extension) in /Users/runner/work/voice-project/voice-project/evidence/20261224-051405-macos-ollama-qwen3-vl-2b-instruct/tmp, /Users/runner.

Evidence: [video.mp4#t=1237](video.mp4#t=1237), [S4-in.wav](audio/S4-in.wav), [02-S4-1.png](steps/02-S4-1.png), [S4-after.png](steps/S4-after.png)

## Run notes

- TextEdit was already running, so its own text settings apply (automatic capitalization or correction can change typed text); quit it before a run for exact text probes.
- Script Editor was already running, so its own text settings apply (automatic capitalization or correction can change typed text); quit it before a run for exact text probes.
- macOS permissions: responsible process /opt/hca/hosted-compute-agent; Accessibility granted; Apple Events allowed for every target app.

Files: [env.json](env.json), [events.jsonl](events.jsonl), [agent.log](agent.log), [video.mp4](video.mp4)

Reproduce: `voice-agent prove --model ollama:qwen3-vl:2b-instruct --audio device --scenarios S1,S2,S4 --out /Users/runner/work/voice-project/voice-project/evidence --record --keep-going`
