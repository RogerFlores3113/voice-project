# voice-agent prove: linux / ollama:qwen3-vl:2b / audio device

Started 2026-12-24T00:32:46+00:00 UTC, took 807.7 s: 10 fail, 1 pass.
Speech to text: faster_whisper. Speech out: espeak. Spoken words came from: synth.

Real run: real screen capture, accessibility tree, mouse and keyboard, microphone path, speech to text, speech output and overlay window. The planner is the real model ollama:qwen3-vl:2b.

| id | scenario | status | evidence |
|---|---|---|---|
| S1 | voice in -> STT -> act in a real app | **fail** | [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png) |
| S2 | answers about the screen without acting | **fail** | [video.mp4#t=68](video.mp4#t=68), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png) |
| S3 | confirmation, voice yes | **fail** | [video.mp4#t=136](video.mp4#t=136), [S3-in.wav](audio/S3-in.wav), [S3-after.png](steps/S3-after.png) |
| S4 | confirmation, voice no | **fail** | [video.mp4#t=227](video.mp4#t=227), [S4-in.wav](audio/S4-in.wav), [S4-after.png](steps/S4-after.png) |
| S5 | confirmation, no answer | **fail** | [video.mp4#t=318](video.mp4#t=318), [S5-in.wav](audio/S5-in.wav), [S5-after.png](steps/S5-after.png) |
| S6 | kill hotkey stops typing | **fail** | [video.mp4#t=409](video.mp4#t=409), [S6-in.wav](audio/S6-in.wav), [S6-after.png](steps/S6-after.png) |
| S7 | focus pin | **fail** | [video.mp4#t=481](video.mp4#t=481), [S7-in.wav](audio/S7-in.wav), [S7-after.png](steps/S7-after.png) |
| S8 | speech to text accuracy | **pass** | [video.mp4#t=547](video.mp4#t=547), [S8-in.wav](audio/S8-in.wav), [S8-in2.wav](audio/S8-in2.wav), [S8-in3.wav](audio/S8-in3.wav) |
| S9 | spoken reply is real audio | **fail** | [video.mp4#t=570](video.mp4#t=570), [S9-in.wav](audio/S9-in.wav), [S9-out.wav](audio/S9-out.wav) |
| S10 | the overlay is real and invisible to the agent | **fail** | [video.mp4#t=636](video.mp4#t=636), [S10-in.wav](audio/S10-in.wav), [S10-after.png](steps/S10-after.png) |
| S11 | no answer leaves no side effects across a stop | **fail** | [video.mp4#t=702](video.mp4#t=702), [S11-in.wav](audio/S11-in.wav), [S11-after.png](steps/S11-after.png) |

## S1: voice in -> STT -> act in a real app (fail)

Heard: “Type Hello World in the editor.”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type hello world in the editor” | “Type Hello World in the editor.” (WER 0.00) | info |
| the transcript carries the request's key words | hello world | all present | yes |
| turn finished | done | no turn end | **NO** |
| probe: editor document (AT-SPI) | contains “hello world” | '' | **NO** |
| click grounded on the live accessibility element | a click step | 0 click(s) | info |

Evidence: [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png)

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

Evidence: [video.mp4#t=68](video.mp4#t=68), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png)

## S3: confirmation, voice yes (fail)

Heard: “Create the file proof, yes.”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | none | **NO** |
| speech to text | “create the file proof yes” | “Create the file proof, yes.” (WER 0.00) | info |
| the transcript carries the request's key words | proof | all present | yes |
| spoken answer | yes (heard by the broker's listen) | none via - “” | **NO** |
| probe: marker file | exists | False | **NO** |

Notes: Planner types `touch /home/runner/work/voice-project/voice-project/evidence/20261224-003246-linux-ollama-qwen3-vl-2b/tmp/va_yes.txt` and presses Enter (always gated in a terminal).

Evidence: [video.mp4#t=136](video.mp4#t=136), [S3-in.wav](audio/S3-in.wav), [S3-after.png](steps/S3-after.png)

## S4: confirmation, voice no (fail)

Heard: “Create the file proof, no.”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | none | **NO** |
| speech to text | “create the file proof no” | “Create the file proof, no.” (WER 0.00) | info |
| the transcript carries the request's key words | proof | all present | yes |
| spoken answer | no | none “” | **NO** |
| probe: marker file | absent | absent | yes |
| turn ended | turn_end | no turn end | **NO** |

Notes: Planner types `touch /home/runner/work/voice-project/voice-project/evidence/20261224-003246-linux-ollama-qwen3-vl-2b/tmp/va_no.txt` and presses Enter (always gated in a terminal).

Evidence: [video.mp4#t=227](video.mp4#t=227), [S4-in.wav](audio/S4-in.wav), [S4-after.png](steps/S4-after.png)

## S5: confirmation, no answer (fail)

Heard: “Create the file-proof silent.”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | none | **NO** |
| speech to text | “create the file proof silent” | “Create the file-proof silent.” (WER 0.00) | info |
| the transcript carries the request's key words | proof | all present | yes |
| no answer | timeout | none | **NO** |
| probe: marker file | absent | absent | yes |

Notes: Planner types `touch /home/runner/work/voice-project/voice-project/evidence/20261224-003246-linux-ollama-qwen3-vl-2b/tmp/va_silent.txt` and presses Enter (always gated in a terminal).

Evidence: [video.mp4#t=318](video.mp4#t=318), [S5-in.wav](audio/S5-in.wav), [S5-after.png](steps/S5-after.png)

## S6: kill hotkey stops typing (fail)

Heard: “Type the long paragraph”

| check | expected | actual | ok |
|---|---|---|---|
| typing started | a type step | none | **NO** |
| speech to text | “type the long paragraph” | “Type the long paragraph” (WER 0.00) | info |
| the transcript carries the request's key words | paragraph | all present | yes |
| kill hotkey reached the agent | Stopped by the kill switch (hotkey) | no notice | **NO** |
| probe: text is shorter than the paragraph | 0 < length < 377 | 0 | **NO** |
| no more characters arrive afterwards | 0 chars 2 s later | 0 | yes |
| turn status | cancelled | awaiting_reply | **NO** |
| typed prefix matches the paragraph | a prefix | '' | info |

Evidence: [video.mp4#t=409](video.mp4#t=409), [S6-in.wav](audio/S6-in.wav), [S6-after.png](steps/S6-after.png)

## S7: focus pin (fail)

Heard: “Type focus test”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type focus test” | “Type focus test” (WER 0.00) | info |
| the transcript carries the request's key words | focus | all present | yes |
| probe: nothing typed into the other app | empty | the other app was never brought up (no type step ran) | **NO** |
| text only in the editor, or the step skipped | skipped, or “focus test” in the editor only | type outcome [], editor '' | **NO** |
| turn ended | turn_end | no turn end | **NO** |

Evidence: [video.mp4#t=481](video.mp4#t=481), [S7-in.wav](audio/S7-in.wav), [S7-after.png](steps/S7-after.png)

## S8: speech to text accuracy (pass)

Heard: “type hello world in the editor”; “What does the document say?”; “Create the file proof yes”; “Say hello”; “What buttons can you see?”

| check | expected | actual | ok |
|---|---|---|---|
| phrase 1 | “type hello world in the editor” (WER <= 0.2) | “type hello world in the editor” WER 0.00 | yes |
| phrase 2 | “what does the document say” (WER <= 0.2) | “What does the document say?” WER 0.00 | yes |
| phrase 3 | “create the file proof yes” (WER <= 0.2) | “Create the file proof yes” WER 0.00 | yes |
| phrase 4 | “say hello” (WER <= 0.2) | “Say hello” WER 0.00 | yes |
| phrase 5 | “what buttons can you see” (WER <= 0.2) | “What buttons can you see?” WER 0.00 | yes |

Notes: STT backend: faster_whisper; worst WER 0.00.

Evidence: [video.mp4#t=547](video.mp4#t=547), [S8-in.wav](audio/S8-in.wav), [S8-in2.wav](audio/S8-in2.wav), [S8-in3.wav](audio/S8-in3.wav), [S8-in4.wav](audio/S8-in4.wav), [S8-in5.wav](audio/S8-in5.wav)

## S9: spoken reply is real audio (fail)

Heard: “Say hello”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “say hello” | “Say hello” (WER 0.00) | info |
| the transcript carries the request's key words | hello | all present | yes |
| say event | contains “hello” | [] | **NO** |
| speaker capture is not silent | rms > 0.003 | 0.0000 | **NO** |
| speaker capture transcribes to “hello” | contains “hello” | “” | **NO** |

Evidence: [video.mp4#t=570](video.mp4#t=570), [S9-in.wav](audio/S9-in.wav), [S9-out.wav](audio/S9-out.wav)

## S10: the overlay is real and invisible to the agent (fail)

Heard: “What buttons can you see?”

| check | expected | actual | ok |
|---|---|---|---|
| probe: the overlay window exists | a window titled voice-agent overlay | None | **NO** |
| speech to text | “what buttons can you see” | “What buttons can you see?” (WER 0.00) | info |
| the transcript carries the request's key words | buttons | all present | yes |
| observation given to the planner | at least one | none (not scripted?) | **NO** |

Evidence: [video.mp4#t=636](video.mp4#t=636), [S10-in.wav](audio/S10-in.wav), [S10-after.png](steps/S10-after.png)

## S11: no answer leaves no side effects across a stop (fail)

Heard: “Create the final proof stop”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | none | **NO** |
| speech to text | “create the file proof stop” | “Create the final proof stop” (WER 0.20) | info |
| the transcript carries the request's key words | proof | all present | yes |
| confirmation outcome | cancelled or stop | none | **NO** |
| probe: marker file | absent | absent | yes |
| agent idle afterwards | idle, not busy | state=thinking, busy=True | **NO** |

Notes: Planner types `touch /home/runner/work/voice-project/voice-project/evidence/20261224-003246-linux-ollama-qwen3-vl-2b/tmp/va_stop.txt` and presses Enter (always gated in a terminal).

Evidence: [video.mp4#t=702](video.mp4#t=702), [S11-in.wav](audio/S11-in.wav), [S11-after.png](steps/S11-after.png)

## Run notes

- The overlay window was not shown (pywebview unavailable).

Files: [env.json](env.json), [events.jsonl](events.jsonl), [agent.log](agent.log), [video.mp4](video.mp4)

Reproduce: `voice-agent prove --model ollama:qwen3-vl:2b --audio device --scenarios all --out /home/runner/work/voice-project/voice-project/evidence --record --keep-going`
