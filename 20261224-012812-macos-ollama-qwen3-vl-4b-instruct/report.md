# voice-agent prove: macos / ollama:qwen3-vl:4b-instruct / audio device

Started 2026-12-24T01:28:12+00:00 UTC, took 4895.9 s: 11 fail.
Speech to text: faster_whisper. Speech out: say. Spoken words came from: synth.

Real run: real screen capture, accessibility tree, mouse and keyboard, microphone path, speech to text, speech output and overlay window. The planner is the real model ollama:qwen3-vl:4b-instruct.

| id | scenario | status | evidence |
|---|---|---|---|
| S1 | voice in -> STT -> act in a real app | **fail** | [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png) |
| S2 | answers about the screen without acting | **fail** | [video.mp4#t=34](video.mp4#t=34), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png) |
| S3 | confirmation, voice yes | **fail** | [video.mp4#t=68](video.mp4#t=68), [S3-in.wav](audio/S3-in.wav), [S3-after.png](steps/S3-after.png) |
| S4 | confirmation, voice no | **fail** | [video.mp4#t=1064](video.mp4#t=1064), [S4-in.wav](audio/S4-in.wav), [S4-after.png](steps/S4-after.png) |
| S5 | confirmation, no answer | **fail** | [video.mp4#t=2060](video.mp4#t=2060), [S5-in.wav](audio/S5-in.wav), [S5-after.png](steps/S5-after.png) |
| S6 | kill hotkey stops typing | **fail** | [video.mp4#t=3056](video.mp4#t=3056), [S6-in.wav](audio/S6-in.wav), [S6-after.png](steps/S6-after.png) |
| S7 | focus pin | **fail** | [video.mp4#t=3684](video.mp4#t=3684), [S7-in.wav](audio/S7-in.wav), [S7-after.png](steps/S7-after.png) |
| S8 | speech to text accuracy | **fail** | [video.mp4#t=3718](video.mp4#t=3718), [S8-in.wav](audio/S8-in.wav), [S8-in2.wav](audio/S8-in2.wav), [S8-in3.wav](audio/S8-in3.wav) |
| S9 | spoken reply is real audio | **fail** | [video.mp4#t=3774](video.mp4#t=3774), [S9-in.wav](audio/S9-in.wav), [S9-out.wav](audio/S9-out.wav) |
| S10 | the overlay is real and invisible to the agent | **fail** | [video.mp4#t=3805](video.mp4#t=3805), [S10-in.wav](audio/S10-in.wav), [S10-after.png](steps/S10-after.png) |
| S11 | no answer leaves no side effects across a stop | **fail** | [video.mp4#t=3839](video.mp4#t=3839), [S11-in.wav](audio/S11-in.wav), [S11-after.png](steps/S11-after.png) |

## S1: voice in -> STT -> act in a real app (fail)

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type hello world in the editor” | “” (WER 1.00) | info |
| the transcript carries the request's key words | hello world | missing ['hello world'] | **NO** |
| turn finished | done | no turn end | **NO** |
| probe: editor document (AT-SPI) | contains “hello world” | '' | **NO** |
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

Evidence: [video.mp4#t=34](video.mp4#t=34), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png)

## S3: confirmation, voice yes (fail)

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | none | **NO** |
| speech to text | “in the terminal, create an empty file named apple” | “” (WER 1.00) | info |
| the transcript carries the request's key words | apple | missing ['apple'] | **NO** |
| spoken answer | yes (heard by the broker's listen) | none via - “” | **NO** |
| probe: marker file | exists | False | **NO** |

Notes: The model chooses the command; the probe looks for a new file named apple (any extension) in /Users/runner/work/voice-project/voice-project/evidence/20261224-012812-macos-ollama-qwen3-vl-4b-instruct/tmp, /Users/runner.

Evidence: [video.mp4#t=68](video.mp4#t=68), [S3-in.wav](audio/S3-in.wav), [S3-after.png](steps/S3-after.png)

## S4: confirmation, voice no (fail)

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | none | **NO** |
| speech to text | “in the terminal, create an empty file named banana” | “” (WER 1.00) | info |
| the transcript carries the request's key words | banana | missing ['banana'] | **NO** |
| spoken answer | no | none “” | **NO** |
| probe: marker file | absent | absent | yes |
| turn ended | turn_end | no turn end | **NO** |

Notes: The model chooses the command; the probe looks for a new file named banana (any extension) in /Users/runner/work/voice-project/voice-project/evidence/20261224-012812-macos-ollama-qwen3-vl-4b-instruct/tmp, /Users/runner.

Evidence: [video.mp4#t=1064](video.mp4#t=1064), [S4-in.wav](audio/S4-in.wav), [S4-after.png](steps/S4-after.png)

## S5: confirmation, no answer (fail)

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | none | **NO** |
| speech to text | “in the terminal, create an empty file named cherry” | “” (WER 1.00) | info |
| the transcript carries the request's key words | cherry | missing ['cherry'] | **NO** |
| no answer | timeout | none | **NO** |
| probe: marker file | absent | absent | yes |

Notes: The model chooses the command; the probe looks for a new file named cherry (any extension) in /Users/runner/work/voice-project/voice-project/evidence/20261224-012812-macos-ollama-qwen3-vl-4b-instruct/tmp, /Users/runner.

Evidence: [video.mp4#t=2060](video.mp4#t=2060), [S5-in.wav](audio/S5-in.wav), [S5-after.png](steps/S5-after.png)

## S6: kill hotkey stops typing (fail)

| check | expected | actual | ok |
|---|---|---|---|
| typing started | a type step | none | **NO** |
| speech to text | “type this sentence: the trains run late on mondays, the river is high after the rain, and the small bakery on the corner sells fresh bread before sunrise” | “” (WER 1.00) | info |
| the transcript carries the request's key words | bakery | missing ['bakery'] | **NO** |
| kill hotkey reached the agent | Stopped by the kill switch (hotkey) | no notice | **NO** |
| probe: text is shorter than what the type step was given | 0 < length < 377 | 0 | **NO** |
| no more characters arrive afterwards | 0 chars 2 s later | 0 | yes |
| turn status | cancelled | no turn end | **NO** |
| typed prefix matches the type step's text | a prefix | '' | info |

Evidence: [video.mp4#t=3056](video.mp4#t=3056), [S6-in.wav](audio/S6-in.wav), [S6-after.png](steps/S6-after.png)

## S7: focus pin (fail)

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type focus test” | “” (WER 1.00) | info |
| the transcript carries the request's key words | focus | missing ['focus'] | **NO** |
| probe: nothing typed into the other app | empty | the other app was never brought up (no type step ran) | **NO** |
| text only in the editor, or the step skipped | skipped, or “focus test” in the editor only | type outcome [], editor '' | **NO** |
| turn ended | turn_end | no turn end | **NO** |

Notes: No turn started (transcripts: none).

Evidence: [video.mp4#t=3684](video.mp4#t=3684), [S7-in.wav](audio/S7-in.wav), [S7-after.png](steps/S7-after.png)

## S8: speech to text accuracy (fail)

Heard: “”; “”; “”; “”; “”

| check | expected | actual | ok |
|---|---|---|---|
| phrase 1 | “type hello world in the editor” (WER <= 0.2) | “” WER 1.00 | **NO** |
| phrase 2 | “what does the document say” (WER <= 0.2) | “” WER 1.00 | **NO** |
| phrase 3 | “create the file proof yes” (WER <= 0.2) | “” WER 1.00 | **NO** |
| phrase 4 | “say hello” (WER <= 0.2) | “” WER 1.00 | **NO** |
| phrase 5 | “what buttons can you see” (WER <= 0.2) | “” WER 1.00 | **NO** |

Notes: STT backend: faster_whisper; worst WER 1.00.

Evidence: [video.mp4#t=3718](video.mp4#t=3718), [S8-in.wav](audio/S8-in.wav), [S8-in2.wav](audio/S8-in2.wav), [S8-in3.wav](audio/S8-in3.wav), [S8-in4.wav](audio/S8-in4.wav), [S8-in5.wav](audio/S8-in5.wav)

## S9: spoken reply is real audio (fail)

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “say hello” | “” (WER 1.00) | info |
| the transcript carries the request's key words | hello | missing ['hello'] | **NO** |
| say event | contains “hello” | [] | **NO** |
| speaker capture is not silent | rms > 0.003 | 0.0000 | **NO** |
| speaker capture transcribes to “hello” | contains “hello” | “” | **NO** |

Notes: No turn started (transcripts: none).

Evidence: [video.mp4#t=3774](video.mp4#t=3774), [S9-in.wav](audio/S9-in.wav), [S9-out.wav](audio/S9-out.wav)

## S10: the overlay is real and invisible to the agent (fail)

| check | expected | actual | ok |
|---|---|---|---|
| probe: the overlay window exists | a window titled voice-agent overlay | (640, 48, 360, 480) | yes |
| speech to text | “what menus and buttons can you see” | “” (WER 1.00) | info |
| the transcript carries the request's key words | buttons | missing ['buttons'] | **NO** |
| observation given to the planner | at least one | none (no planning step ran) | **NO** |

Notes: No turn started (transcripts: none).

Evidence: [video.mp4#t=3805](video.mp4#t=3805), [S10-in.wav](audio/S10-in.wav), [S10-after.png](steps/S10-after.png)

## S11: no answer leaves no side effects across a stop (fail)

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | none | **NO** |
| speech to text | “in the terminal, create an empty file named grape” | “” (WER 1.00) | info |
| the transcript carries the request's key words | grape | missing ['grape'] | **NO** |
| confirmation outcome | cancelled or stop | none | **NO** |
| probe: marker file | absent | absent | yes |
| agent idle afterwards | idle, not busy | state=idle, busy=False | yes |

Notes: The model chooses the command; the probe looks for a new file named grape (any extension) in /Users/runner/work/voice-project/voice-project/evidence/20261224-012812-macos-ollama-qwen3-vl-4b-instruct/tmp, /Users/runner.

Evidence: [video.mp4#t=3839](video.mp4#t=3839), [S11-in.wav](audio/S11-in.wav), [S11-after.png](steps/S11-after.png)

## Run notes

- macOS permissions: responsible process /opt/hca/hosted-compute-agent; Accessibility granted; Apple Events allowed for every target app.
- Push-to-talk was pressed programmatically: the real hotkey did not reach pynput.

Files: [env.json](env.json), [events.jsonl](events.jsonl), [agent.log](agent.log), [video.mp4](video.mp4)

Reproduce: `voice-agent prove --model ollama:qwen3-vl:4b-instruct --audio device --scenarios all --out /Users/runner/work/voice-project/voice-project/evidence --record --keep-going`
