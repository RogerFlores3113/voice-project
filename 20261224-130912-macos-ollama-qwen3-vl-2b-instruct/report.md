# voice-agent prove: macos / ollama:qwen3-vl:2b-instruct / audio device

Started 2026-12-24T13:09:12+00:00 UTC, took 3337.7 s: 1 fail, 1 pass.
Speech to text: faster_whisper. Speech out: say. Spoken words came from: synth.

Real run: real screen capture, accessibility tree, mouse and keyboard, microphone path, speech to text, speech output and overlay window. The planner is the real model ollama:qwen3-vl:2b-instruct.

| id | scenario | status | evidence |
|---|---|---|---|
| S1 | voice in -> STT -> act in a real app | **fail** | [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png), [01-S1-1.png](steps/01-S1-1.png) |
| S2 | answers about the screen without acting | **pass** | [video.mp4#t=2716](video.mp4#t=2716), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png) |

## S1: voice in -> STT -> act in a real app (fail)

Heard: “Type hello world in the editor.”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type hello world in the editor” | “Type hello world in the editor.” (WER 0.00) | info |
| the transcript carries the request's key words | hello world | all present | yes |
| turn finished | done | no turn end | **NO** |
| probe: editor document (AppleScript) | contains “hello world” (any case) | 'hello worldhello worldhello worldhello worldhello worldhello world' | yes |
| click grounded on the live accessibility element | a click step | 0 click(s) | info |

Evidence: [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png), [01-S1-1.png](steps/01-S1-1.png), [02-S1-2.png](steps/02-S1-2.png), [03-S1-3.png](steps/03-S1-3.png), [04-S1-4.png](steps/04-S1-4.png), [05-S1-5.png](steps/05-S1-5.png), [06-S1-6.png](steps/06-S1-6.png)

## S2: answers about the screen without acting (pass)

Heard: “What does the document say?”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “what does the document say” | “What does the document say?” (WER 0.00) | info |
| the transcript carries the request's key words | document | all present | yes |
| spoken reply (say event) | mentions “fox” | ['The document says "the quick brown fox".'] | yes |
| no input actions executed | none | none | yes |
| turn finished | done | done | yes |
| speaker capture transcribed | audio of the reply | rms 0.0091, “the document says the quick brown fox” | info |

Evidence: [video.mp4#t=2716](video.mp4#t=2716), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png), [07-S2-1.png](steps/07-S2-1.png)

## Run notes

- TextEdit was already running, so its own text settings apply (automatic capitalization or correction can change typed text); quit it before a run for exact text probes.
- Script Editor was already running, so its own text settings apply (automatic capitalization or correction can change typed text); quit it before a run for exact text probes.
- macOS permissions: responsible process /opt/hca/hosted-compute-agent; Accessibility granted; Apple Events allowed for every target app.
- The microphone stream delivered no audio before a request was spoken.

Files: [env.json](env.json), [events.jsonl](events.jsonl), [agent.log](agent.log), [video.mp4](video.mp4)

Reproduce: `voice-agent prove --model ollama:qwen3-vl:2b-instruct --audio device --scenarios S1,S2 --out /Users/runner/work/voice-project/voice-project/evidence --record --keep-going`
