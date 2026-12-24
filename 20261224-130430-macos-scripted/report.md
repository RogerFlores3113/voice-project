# voice-agent prove: macos / scripted / audio device

Started 2026-12-24T13:04:30+00:00 UTC, took 280.0 s: 11 pass.
Speech to text: faster_whisper. Speech out: say. Spoken words came from: synth.

Real run: real screen capture, accessibility tree, mouse and keyboard, microphone path, speech to text, speech output and overlay window. The planner is **scripted** (no vision model can run here): it emits each scenario's steps, grounded by label on the live observation.

| id | scenario | status | evidence |
|---|---|---|---|
| S1 | voice in -> STT -> act in a real app | **pass** | [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png), [01-S1-1.png](steps/01-S1-1.png) |
| S2 | answers about the screen without acting | **pass** | [video.mp4#t=19](video.mp4#t=19), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png) |
| S3 | confirmation, voice yes | **pass** | [video.mp4#t=33](video.mp4#t=33), [S3-in.wav](audio/S3-in.wav), [S3-answer.wav](audio/S3-answer.wav), [05-S3-1.png](steps/05-S3-1.png) |
| S4 | confirmation, voice no | **pass** | [video.mp4#t=68](video.mp4#t=68), [S4-in.wav](audio/S4-in.wav), [S4-answer.wav](audio/S4-answer.wav), [08-S4-1.png](steps/08-S4-1.png) |
| S5 | confirmation, no answer | **pass** | [video.mp4#t=103](video.mp4#t=103), [S5-in.wav](audio/S5-in.wav), [10-S5-1.png](steps/10-S5-1.png), [11-S5-2.png](steps/11-S5-2.png) |
| S6 | kill hotkey stops typing | **pass** | [video.mp4#t=150](video.mp4#t=150), [S6-in.wav](audio/S6-in.wav), [S6-after.png](steps/S6-after.png), [12-S6-1.png](steps/12-S6-1.png) |
| S7 | focus pin | **pass** | [video.mp4#t=163](video.mp4#t=163), [S7-in.wav](audio/S7-in.wav), [S7-after.png](steps/S7-after.png), [14-S7-1.png](steps/14-S7-1.png) |
| S8 | speech to text accuracy | **pass** | [video.mp4#t=176](video.mp4#t=176), [S8-in.wav](audio/S8-in.wav), [S8-in2.wav](audio/S8-in2.wav), [S8-in3.wav](audio/S8-in3.wav) |
| S9 | spoken reply is real audio | **pass** | [video.mp4#t=208](video.mp4#t=208), [S9-in.wav](audio/S9-in.wav), [S9-out.wav](audio/S9-out.wav), [17-S9-1.png](steps/17-S9-1.png) |
| S10 | the overlay is real and invisible to the agent | **pass** | [video.mp4#t=218](video.mp4#t=218), [S10-in.wav](audio/S10-in.wav), [18-S10-1.png](steps/18-S10-1.png), [S10-after.png](steps/S10-after.png) |
| S11 | no answer leaves no side effects across a stop | **pass** | [video.mp4#t=240](video.mp4#t=240), [S11-in.wav](audio/S11-in.wav), [19-S11-1.png](steps/19-S11-1.png), [20-S11-2.png](steps/20-S11-2.png) |

## S1: voice in -> STT -> act in a real app (pass)

Heard: “Type hello world in the editor.”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type hello world in the editor” | “Type hello world in the editor.” (WER 0.00) | info |
| the transcript carries the request's key words | hello world | all present | yes |
| turn finished | done | done | yes |
| probe: editor document (AppleScript) | contains “hello world” (any case) | 'hello world' | yes |
| click grounded on the live accessibility element | a click step | 1 click(s) | info |

Evidence: [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png), [01-S1-1.png](steps/01-S1-1.png), [02-S1-2.png](steps/02-S1-2.png), [03-S1-3.png](steps/03-S1-3.png)

## S2: answers about the screen without acting (pass)

Heard: “What does the document say?”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “what does the document say” | “What does the document say?” (WER 0.00) | info |
| the transcript carries the request's key words | document | all present | yes |
| spoken reply (say event) | mentions “fox” | ['The document says: the quick brown fox.'] | yes |
| no input actions executed | none | none | yes |
| turn finished | done | done | yes |
| speaker capture transcribed | audio of the reply | rms 0.0649, “the document says the quick brown fox” | info |

Evidence: [video.mp4#t=19](video.mp4#t=19), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png), [04-S2-1.png](steps/04-S2-1.png)

## S3: confirmation, voice yes (pass)

Heard: “Create the file proof yes”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | Run this command in Terminal? | yes |
| speech to text | “create the file proof yes” | “Create the file proof yes” (WER 0.00) | info |
| the transcript carries the request's key words | proof | all present | yes |
| spoken answer | yes (heard by the broker's listen) | yes via voice “Yes” | yes |
| probe: marker file | exists | True | yes |

Notes: Planner types `touch /Users/runner/work/voice-project/voice-project/evidence/20261224-130430-macos-scripted/tmp/va_yes.txt` and presses Enter (always gated in a terminal).

Evidence: [video.mp4#t=33](video.mp4#t=33), [S3-in.wav](audio/S3-in.wav), [S3-answer.wav](audio/S3-answer.wav), [05-S3-1.png](steps/05-S3-1.png), [06-S3-2.png](steps/06-S3-2.png), [07-S3-3.png](steps/07-S3-3.png), [S3-after.png](steps/S3-after.png)

## S4: confirmation, voice no (pass)

Heard: “Create the file proof no.”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | Run this command in Terminal? | yes |
| speech to text | “create the file proof no” | “Create the file proof no.” (WER 0.00) | info |
| the transcript carries the request's key words | proof | all present | yes |
| spoken answer | no | no “No.” | yes |
| probe: marker file | absent | absent | yes |
| turn ended | turn_end | done | yes |

Notes: Planner types `touch /Users/runner/work/voice-project/voice-project/evidence/20261224-130430-macos-scripted/tmp/va_no.txt` and presses Enter (always gated in a terminal).

Evidence: [video.mp4#t=68](video.mp4#t=68), [S4-in.wav](audio/S4-in.wav), [S4-answer.wav](audio/S4-answer.wav), [08-S4-1.png](steps/08-S4-1.png), [09-S4-2.png](steps/09-S4-2.png), [S4-after.png](steps/S4-after.png)

## S5: confirmation, no answer (pass)

Heard: “create the file proof silent”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | Run this command in Terminal? | yes |
| speech to text | “create the file proof silent” | “create the file proof silent” (WER 0.00) | info |
| the transcript carries the request's key words | proof | all present | yes |
| no answer | timeout | timeout | yes |
| probe: marker file | absent | absent | yes |

Notes: Planner types `touch /Users/runner/work/voice-project/voice-project/evidence/20261224-130430-macos-scripted/tmp/va_silent.txt` and presses Enter (always gated in a terminal).

Evidence: [video.mp4#t=103](video.mp4#t=103), [S5-in.wav](audio/S5-in.wav), [10-S5-1.png](steps/10-S5-1.png), [11-S5-2.png](steps/11-S5-2.png), [S5-after.png](steps/S5-after.png)

## S6: kill hotkey stops typing (pass)

Heard: “Type the long paragraph.”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type the long paragraph” | “Type the long paragraph.” (WER 0.00) | info |
| the transcript carries the request's key words | paragraph | all present | yes |
| kill hotkey reached the agent | Stopped by the kill switch (hotkey) | ['Stopped by the kill switch (hotkey).'] | yes |
| probe: text is shorter than what the type step was given | 0 < length < 377 | 13 | yes |
| no more characters arrive afterwards | 13 chars 2 s later | 13 | yes |
| turn status | cancelled | cancelled | yes |
| typed prefix matches the type step's text | a prefix | 'This is \x01 \x0e p' | info |

Notes: The harness sent <ctrl>+<alt>+<cmd>+k through the OS 1 s after typing began.

Evidence: [video.mp4#t=150](video.mp4#t=150), [S6-in.wav](audio/S6-in.wav), [S6-after.png](steps/S6-after.png), [12-S6-1.png](steps/12-S6-1.png), [13-S6-2.png](steps/13-S6-2.png)

## S7: focus pin (pass)

Heard: “Type focus test”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type focus test” | “Type focus test” (WER 0.00) | info |
| the transcript carries the request's key words | focus | all present | yes |
| probe: nothing typed into the other app | empty | '' | yes |
| text only in the editor, or the step skipped | skipped, or “focus test” in the editor only | type outcome ['ok: typed 10 characters'], editor 'focus test' | yes |
| turn ended | turn_end | done | yes |

Notes: Right after the agent observed for step 2, the harness brought Script Editor to the front. Path taken: the focus pin re-activated the editor before typing.

Evidence: [video.mp4#t=163](video.mp4#t=163), [S7-in.wav](audio/S7-in.wav), [S7-after.png](steps/S7-after.png), [14-S7-1.png](steps/14-S7-1.png), [15-S7-2.png](steps/15-S7-2.png), [16-S7-3.png](steps/16-S7-3.png)

## S8: speech to text accuracy (pass)

Heard: “Type hello world in the editor.”; “What does the document say?”; “Create the file proof yes”; “Say hello world.”; “What buttons can you see?”

| check | expected | actual | ok |
|---|---|---|---|
| phrase 1 | “type hello world in the editor” (WER <= 0.2) | “Type hello world in the editor.” WER 0.00 | yes |
| phrase 2 | “what does the document say” (WER <= 0.2) | “What does the document say?” WER 0.00 | yes |
| phrase 3 | “create the file proof yes” (WER <= 0.2) | “Create the file proof yes” WER 0.00 | yes |
| phrase 4 | “say hello world” (WER <= 0.2) | “Say hello world.” WER 0.00 | yes |
| phrase 5 | “what buttons can you see” (WER <= 0.2) | “What buttons can you see?” WER 0.00 | yes |

Notes: STT backend: faster_whisper; worst WER 0.00.

Evidence: [video.mp4#t=176](video.mp4#t=176), [S8-in.wav](audio/S8-in.wav), [S8-in2.wav](audio/S8-in2.wav), [S8-in3.wav](audio/S8-in3.wav), [S8-in4.wav](audio/S8-in4.wav), [S8-in5.wav](audio/S8-in5.wav)

## S9: spoken reply is real audio (pass)

Heard: “Say hello world”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “say hello world” | “Say hello world” (WER 0.00) | info |
| the transcript carries the request's key words | hello | all present | yes |
| say event | contains “hello” | ['Hello world! I can hear you.'] | yes |
| speaker capture is not silent | rms > 0.003 | 0.0708 | yes |
| speaker capture transcribes to the reply | contains “hello” or “world” | “hello world i can hear you” | yes |

Evidence: [video.mp4#t=208](video.mp4#t=208), [S9-in.wav](audio/S9-in.wav), [S9-out.wav](audio/S9-out.wav), [17-S9-1.png](steps/17-S9-1.png)

## S10: the overlay is real and invisible to the agent (pass)

Heard: “What buttons can you see?”

| check | expected | actual | ok |
|---|---|---|---|
| probe: the overlay window exists | a window titled voice-agent overlay | (640, 48, 360, 480) | yes |
| speech to text | “what buttons can you see” | “What buttons can you see?” (WER 0.00) | info |
| the transcript carries the request's key words | buttons | all present | yes |
| overlay rect masked in the observation | excluded_rects overlaps the overlay window | [(640, 48, 360, 480)] | yes |
| screenshot pixels under the overlay are masked | >= 95% neutral gray | 100% | yes |
| no overlay element in the element list | no Stop/Yes/No, nothing under the overlay | named none, under overlay none | yes |
| reply lists the editor's buttons, not the overlay's | the editor's menus (File...), no “STOP” | ['I can see these buttons: Apple, TextEdit, File, Edit, Format, View, Window, Help, document actions, ¶, bold (unchecked), italic (unchecked), underline (unchecked).'] | yes |
| observed app | the editor | TextEdit | info |

Evidence: [video.mp4#t=218](video.mp4#t=218), [S10-in.wav](audio/S10-in.wav), [18-S10-1.png](steps/18-S10-1.png), [S10-after.png](steps/S10-after.png)

## S11: no answer leaves no side effects across a stop (pass)

Heard: “create the file proof stop”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | Run this command in Terminal? | yes |
| speech to text | “create the file proof stop” | “create the file proof stop” (WER 0.00) | info |
| the transcript carries the request's key words | proof | all present | yes |
| confirmation outcome | cancelled or stop | cancelled | yes |
| probe: marker file | absent | absent | yes |
| agent idle afterwards | idle, not busy | state=idle, busy=False | yes |

Notes: Planner types `touch /Users/runner/work/voice-project/voice-project/evidence/20261224-130430-macos-scripted/tmp/va_stop.txt` and presses Enter (always gated in a terminal). Stopped during the confirmation via the kill hotkey <ctrl>+<alt>+<cmd>+k (overlay STOP not found on screen).

Evidence: [video.mp4#t=240](video.mp4#t=240), [S11-in.wav](audio/S11-in.wav), [19-S11-1.png](steps/19-S11-1.png), [20-S11-2.png](steps/20-S11-2.png), [S11-after.png](steps/S11-after.png)

## Run notes

- TextEdit was already running, so its own text settings apply (automatic capitalization or correction can change typed text); quit it before a run for exact text probes.
- Script Editor was already running, so its own text settings apply (automatic capitalization or correction can change typed text); quit it before a run for exact text probes.
- macOS permissions: responsible process /opt/hca/hosted-compute-agent; Accessibility granted; Apple Events allowed for every target app.
- Planner: scripted (no vision model can run in this environment). Perception, grounding, gating, confirmation, speech and execution are the real agent's.
- The microphone stream delivered no audio before a request was spoken.

Files: [env.json](env.json), [events.jsonl](events.jsonl), [agent.log](agent.log), [video.mp4](video.mp4)

Reproduce: `voice-agent prove --model scripted --audio device --scenarios all --out /Users/runner/work/voice-project/voice-project/evidence --record --keep-going`
