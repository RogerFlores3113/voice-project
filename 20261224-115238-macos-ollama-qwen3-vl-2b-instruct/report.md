# voice-agent prove: macos / ollama:qwen3-vl:2b-instruct / audio device

Started 2026-12-24T11:52:38+00:00 UTC, took 3867.3 s: 2 fail, 1 pass.
Speech to text: faster_whisper. Speech out: say. Spoken words came from: synth.

Real run: real screen capture, accessibility tree, mouse and keyboard, microphone path, speech to text, speech output and overlay window. The planner is the real model ollama:qwen3-vl:2b-instruct.

| id | scenario | status | evidence |
|---|---|---|---|
| S1 | voice in -> STT -> act in a real app | **fail** | [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png), [01-S1-1.png](steps/01-S1-1.png) |
| S2 | answers about the screen without acting | **pass** | [video.mp4#t=781](video.mp4#t=781), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png) |
| S4 | confirmation, voice no | **fail** | [video.mp4#t=1122](video.mp4#t=1122), [S4-in.wav](audio/S4-in.wav), [04-S4-1.png](steps/04-S4-1.png), [05-S4-2.png](steps/05-S4-2.png) |

## S1: voice in -> STT -> act in a real app (fail)

Heard: “I tell a world in the editor.”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type hello world in the editor” | “I tell a world in the editor.” (WER 0.50) | info |
| the transcript carries the request's key words | hello world | missing ['hello world'] | **NO** |
| turn finished | done | done | yes |
| probe: editor document (AppleScript) | contains “hello world” (any case) | 'I tell a world in the editor.' | **NO** |
| click grounded on the live accessibility element | a click step | 0 click(s) | info |

Evidence: [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png), [01-S1-1.png](steps/01-S1-1.png), [02-S1-2.png](steps/02-S1-2.png)

## S2: answers about the screen without acting (pass)

Heard: “What does the document say?”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “what does the document say” | “What does the document say?” (WER 0.00) | info |
| the transcript carries the request's key words | document | all present | yes |
| spoken reply (say event) | mentions “fox” | ['The document says "the quick brown fox".'] | yes |
| no input actions executed | none | none | yes |
| turn finished | done | done | yes |
| speaker capture transcribed | audio of the reply | rms 0.0120, “the document says the quick brown fox” | info |

Evidence: [video.mp4#t=781](video.mp4#t=781), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png), [03-S2-1.png](steps/03-S2-1.png)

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

Notes: The model chooses the command; the probe looks for a new file named banana (any extension) in /Users/runner/work/voice-project/voice-project/evidence/20261224-115238-macos-ollama-qwen3-vl-2b-instruct/tmp, /Users/runner.

Evidence: [video.mp4#t=1122](video.mp4#t=1122), [S4-in.wav](audio/S4-in.wav), [04-S4-1.png](steps/04-S4-1.png), [05-S4-2.png](steps/05-S4-2.png), [06-S4-3.png](steps/06-S4-3.png), [07-S4-4.png](steps/07-S4-4.png), [08-S4-5.png](steps/08-S4-5.png), [09-S4-6.png](steps/09-S4-6.png), [S4-after.png](steps/S4-after.png)

## Run notes

- TextEdit was already running, so its own text settings apply (automatic capitalization or correction can change typed text); quit it before a run for exact text probes.
- Script Editor was already running, so its own text settings apply (automatic capitalization or correction can change typed text); quit it before a run for exact text probes.
- macOS permissions: responsible process /opt/hca/hosted-compute-agent; Accessibility granted; Apple Events allowed for every target app.

Files: [env.json](env.json), [events.jsonl](events.jsonl), [agent.log](agent.log), [video.mp4](video.mp4)

Reproduce: `voice-agent prove --model ollama:qwen3-vl:2b-instruct --audio device --scenarios S1,S2,S4 --out /Users/runner/work/voice-project/voice-project/evidence --record --keep-going`
