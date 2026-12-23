# voice-agent prove: linux / scripted / audio device

Started 2026-12-23T23:45:31+00:00 UTC, took 159.1 s: 1 fail, 10 pass.
Speech to text: pocketsphinx. Speech out: espeak. Spoken words came from: synth.

Real run: real screen capture, accessibility tree, mouse and keyboard, microphone path, speech to text, speech output and overlay window. The planner is **scripted** (no vision model can run here): it emits each scenario's steps, grounded by label on the live observation.

| id | scenario | status | evidence |
|---|---|---|---|
| S1 | voice in -> STT -> act in a real app | **pass** | [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png), [01-S1-1.png](steps/01-S1-1.png) |
| S2 | answers about the screen without acting | **pass** | [video.mp4#t=11](video.mp4#t=11), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png) |
| S3 | confirmation, voice yes | **pass** | [video.mp4#t=22](video.mp4#t=22), [S3-in.wav](audio/S3-in.wav), [S3-answer.wav](audio/S3-answer.wav), [05-S3-1.png](steps/05-S3-1.png) |
| S4 | confirmation, voice no | **pass** | [video.mp4#t=38](video.mp4#t=38), [S4-in.wav](audio/S4-in.wav), [S4-answer.wav](audio/S4-answer.wav), [08-S4-1.png](steps/08-S4-1.png) |
| S5 | confirmation, no answer | **pass** | [video.mp4#t=53](video.mp4#t=53), [S5-in.wav](audio/S5-in.wav), [10-S5-1.png](steps/10-S5-1.png), [11-S5-2.png](steps/11-S5-2.png) |
| S6 | kill hotkey stops typing | **pass** | [video.mp4#t=84](video.mp4#t=84), [S6-in.wav](audio/S6-in.wav), [S6-after.png](steps/S6-after.png), [12-S6-1.png](steps/12-S6-1.png) |
| S7 | focus pin | **pass** | [video.mp4#t=96](video.mp4#t=96), [S7-in.wav](audio/S7-in.wav), [S7-after.png](steps/S7-after.png), [14-S7-1.png](steps/14-S7-1.png) |
| S8 | speech to text accuracy | **fail** | [video.mp4#t=107](video.mp4#t=107), [S8-in.wav](audio/S8-in.wav), [S8-in2.wav](audio/S8-in2.wav), [S8-in3.wav](audio/S8-in3.wav) |
| S9 | spoken reply is real audio | **pass** | [video.mp4#t=124](video.mp4#t=124), [S9-in.wav](audio/S9-in.wav), [S9-out.wav](audio/S9-out.wav), [17-S9-1.png](steps/17-S9-1.png) |
| S10 | the overlay is real and invisible to the agent | **pass** | [video.mp4#t=132](video.mp4#t=132), [S10-in.wav](audio/S10-in.wav), [18-S10-1.png](steps/18-S10-1.png), [S10-after.png](steps/S10-after.png) |
| S11 | no answer leaves no side effects across a stop | **pass** | [video.mp4#t=144](video.mp4#t=144), [S11-in.wav](audio/S11-in.wav), [19-S11-1.png](steps/19-S11-1.png), [20-S11-2.png](steps/20-S11-2.png) |

## S1: voice in -> STT -> act in a real app (pass)

Heard: “like hello world to get the door”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type hello world in the editor” | “like hello world to get the door” (WER 0.67) | info |
| the transcript carries the request's key words | hello world | all present | yes |
| turn finished | done | done | yes |
| probe: editor document (AT-SPI) | contains “hello world” | 'hello world' | yes |
| click grounded on the live accessibility element | a click step | 1 click(s) | info |

Evidence: [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png), [01-S1-1.png](steps/01-S1-1.png), [02-S1-2.png](steps/02-S1-2.png), [03-S1-3.png](steps/03-S1-3.png)

## S2: answers about the screen without acting (pass)

Heard: “what does the documents say”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “what does the document say” | “what does the documents say” (WER 0.20) | info |
| the transcript carries the request's key words | document | all present | yes |
| spoken reply (say event) | mentions “fox” | ['The document says: the quick brown fox.'] | yes |
| no input actions executed | none | none | yes |
| turn finished | done | done | yes |
| speaker capture transcribed | audio of the reply | rms 0.0492, “the documents as the quick brown fox” | info |

Evidence: [video.mp4#t=11](video.mp4#t=11), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png), [04-S2-1.png](steps/04-S2-1.png)

## S3: confirmation, voice yes (pass)

Heard: “create the final proof yes”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | Run this command in xterm? | yes |
| speech to text | “create the file proof yes” | “create the final proof yes” (WER 0.20) | info |
| the transcript carries the request's key words | proof | all present | yes |
| spoken answer | yes (heard by the broker's listen) | yes via voice “yes” | yes |
| probe: marker file | exists | True | yes |

Notes: Planner types `touch /home/claude/evidence/20261223-234531-linux-scripted/tmp/va_yes.txt` and presses Enter (always gated in a terminal).

Evidence: [video.mp4#t=22](video.mp4#t=22), [S3-in.wav](audio/S3-in.wav), [S3-answer.wav](audio/S3-answer.wav), [05-S3-1.png](steps/05-S3-1.png), [06-S3-2.png](steps/06-S3-2.png), [07-S3-3.png](steps/07-S3-3.png), [S3-after.png](steps/S3-after.png)

## S4: confirmation, voice no (pass)

Heard: “create the final proof know”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | Run this command in xterm? | yes |
| speech to text | “create the file proof no” | “create the final proof know” (WER 0.40) | info |
| the transcript carries the request's key words | proof | all present | yes |
| spoken answer | no | no “no” | yes |
| probe: marker file | absent | absent | yes |
| turn ended | turn_end | done | yes |

Notes: Planner types `touch /home/claude/evidence/20261223-234531-linux-scripted/tmp/va_no.txt` and presses Enter (always gated in a terminal).

Evidence: [video.mp4#t=38](video.mp4#t=38), [S4-in.wav](audio/S4-in.wav), [S4-answer.wav](audio/S4-answer.wav), [08-S4-1.png](steps/08-S4-1.png), [09-S4-2.png](steps/09-S4-2.png), [S4-after.png](steps/S4-after.png)

## S5: confirmation, no answer (pass)

Heard: “create the final proof silent”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | Run this command in xterm? | yes |
| speech to text | “create the file proof silent” | “create the final proof silent” (WER 0.20) | info |
| the transcript carries the request's key words | proof | all present | yes |
| no answer | timeout | timeout | yes |
| probe: marker file | absent | absent | yes |

Notes: Planner types `touch /home/claude/evidence/20261223-234531-linux-scripted/tmp/va_silent.txt` and presses Enter (always gated in a terminal).

Evidence: [video.mp4#t=53](video.mp4#t=53), [S5-in.wav](audio/S5-in.wav), [10-S5-1.png](steps/10-S5-1.png), [11-S5-2.png](steps/11-S5-2.png), [S5-after.png](steps/S5-after.png)

## S6: kill hotkey stops typing (pass)

Heard: “but the long paragraph”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type the long paragraph” | “but the long paragraph” (WER 0.25) | info |
| the transcript carries the request's key words | paragraph | all present | yes |
| kill hotkey reached the agent | Stopped by the kill switch (hotkey) | ['Stopped by the kill switch (hotkey).'] | yes |
| probe: text is shorter than the paragraph | 0 < length < 377 | 56 | yes |
| no more characters arrive afterwards | 56 chars 2 s later | 56 | yes |
| turn status | cancelled | cancelled | yes |
| typed prefix matches the paragraph | a prefix | 'This is a long paragraph that the agent types one key at' | info |

Notes: The harness sent <ctrl>+<alt>+k through the OS 1 s after typing began.

Evidence: [video.mp4#t=84](video.mp4#t=84), [S6-in.wav](audio/S6-in.wav), [S6-after.png](steps/S6-after.png), [12-S6-1.png](steps/12-S6-1.png), [13-S6-2.png](steps/13-S6-2.png)

## S7: focus pin (pass)

Heard: “but the focus to us”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type focus test” | “but the focus to us” (WER 1.33) | info |
| the transcript carries the request's key words | focus | all present | yes |
| probe: nothing typed into the other app | empty | '' | yes |
| text only in the editor, or the step skipped | skipped, or “focus test” in the editor only | type outcome ['ok: typed 10 characters'], editor 'focus test' | yes |
| turn ended | turn_end | done | yes |

Notes: Right after the agent observed for step 2, the harness brought va-other to the front. Path taken: the focus pin re-activated the editor before typing.

Evidence: [video.mp4#t=96](video.mp4#t=96), [S7-in.wav](audio/S7-in.wav), [S7-after.png](steps/S7-after.png), [14-S7-1.png](steps/14-S7-1.png), [15-S7-2.png](steps/15-S7-2.png), [16-S7-3.png](steps/16-S7-3.png)

## S8: speech to text accuracy (fail)

Heard: “like hello world to get the door”; “what does the documents say”; “create the final proof yes”; “say hello”; “what buttons can you see”

| check | expected | actual | ok |
|---|---|---|---|
| phrase 1 | “type hello world in the editor” (WER <= 0.2) | “like hello world to get the door” WER 0.67 | **NO** |
| phrase 2 | “what does the document say” (WER <= 0.2) | “what does the documents say” WER 0.20 | yes |
| phrase 3 | “create the file proof yes” (WER <= 0.2) | “create the final proof yes” WER 0.20 | yes |
| phrase 4 | “say hello” (WER <= 0.2) | “say hello” WER 0.00 | yes |
| phrase 5 | “what buttons can you see” (WER <= 0.2) | “what buttons can you see” WER 0.00 | yes |

Notes: STT backend: pocketsphinx; worst WER 0.67.

Evidence: [video.mp4#t=107](video.mp4#t=107), [S8-in.wav](audio/S8-in.wav), [S8-in2.wav](audio/S8-in2.wav), [S8-in3.wav](audio/S8-in3.wav), [S8-in4.wav](audio/S8-in4.wav), [S8-in5.wav](audio/S8-in5.wav)

## S9: spoken reply is real audio (pass)

Heard: “say hello”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “say hello” | “say hello” (WER 0.00) | info |
| the transcript carries the request's key words | hello | all present | yes |
| say event | contains “hello” | ['Hello! I can hear you.'] | yes |
| speaker capture is not silent | rms > 0.003 | 0.0472 | yes |
| speaker capture transcribes to “hello” | contains “hello” | “hello i can't hear you” | yes |

Evidence: [video.mp4#t=124](video.mp4#t=124), [S9-in.wav](audio/S9-in.wav), [S9-out.wav](audio/S9-out.wav), [17-S9-1.png](steps/17-S9-1.png)

## S10: the overlay is real and invisible to the agent (pass)

Heard: “what buttons can you see”

| check | expected | actual | ok |
|---|---|---|---|
| probe: the overlay window exists | a window titled voice-agent overlay | (1056, 48, 360, 480) | yes |
| speech to text | “what buttons can you see” | “what buttons can you see” (WER 0.00) | info |
| the transcript carries the request's key words | buttons | all present | yes |
| overlay rect masked in the observation | excluded_rects overlaps the overlay window | [(1056, 48, 360, 480)] | yes |
| screenshot pixels under the overlay are masked | >= 95% neutral gray | 99% | yes |
| no overlay element in the element list | no Stop/Yes/No, nothing under the overlay | named none, under overlay none | yes |
| reply lists the editor's buttons, not the overlay's | the editor's menus (File...), no “STOP” | ['I can see these buttons: File, Edit, Search, View, Document, Help.'] | yes |
| observed app | the editor | mousepad | info |

Evidence: [video.mp4#t=132](video.mp4#t=132), [S10-in.wav](audio/S10-in.wav), [18-S10-1.png](steps/18-S10-1.png), [S10-after.png](steps/S10-after.png)

## S11: no answer leaves no side effects across a stop (pass)

Heard: “create the final proof stop”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | Run this command in xterm? | yes |
| speech to text | “create the file proof stop” | “create the final proof stop” (WER 0.20) | info |
| the transcript carries the request's key words | proof | all present | yes |
| confirmation outcome | cancelled or stop | cancelled | yes |
| probe: marker file | absent | absent | yes |
| agent idle afterwards | idle, not busy | state=idle, busy=False | yes |

Notes: Planner types `touch /home/claude/evidence/20261223-234531-linux-scripted/tmp/va_stop.txt` and presses Enter (always gated in a terminal). Stopped during the confirmation via a real click on the overlay STOP button at (1235, 115).

Evidence: [video.mp4#t=144](video.mp4#t=144), [S11-in.wav](audio/S11-in.wav), [19-S11-1.png](steps/19-S11-1.png), [20-S11-2.png](steps/20-S11-2.png), [S11-after.png](steps/S11-after.png)

## Run notes

- Planner: scripted (no vision model can run in this environment). Perception, grounding, gating, confirmation, speech and execution are the real agent's.

Files: [env.json](env.json), [events.jsonl](events.jsonl), [agent.log](agent.log), [video.mp4](video.mp4)

Reproduce: `voice-agent prove --model scripted --audio device --scenarios all --out /home/claude/evidence`
