# voice-agent prove: linux / ollama:qwen3-vl:4b-instruct / audio device

Started 2026-12-24T15:12:19+00:00 UTC, took 2344.2 s: 11 pass.
Speech to text: faster_whisper. Speech out: espeak. Spoken words came from: synth.

Real run: real screen capture, accessibility tree, mouse and keyboard, microphone path, speech to text, speech output and overlay window. The planner is the real model ollama:qwen3-vl:4b-instruct.

| id | scenario | status | evidence |
|---|---|---|---|
| S1 | voice in -> STT -> act in a real app | **pass** | [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png), [01-S1-1.png](steps/01-S1-1.png) |
| S2 | answers about the screen without acting | **pass** | [video.mp4#t=296](video.mp4#t=296), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png) |
| S3 | confirmation, voice yes | **pass** | [video.mp4#t=432](video.mp4#t=432), [S3-in.wav](audio/S3-in.wav), [S3-answer.wav](audio/S3-answer.wav), [04-S3-1.png](steps/04-S3-1.png) |
| S4 | confirmation, voice no | **pass** | [video.mp4#t=806](video.mp4#t=806), [S4-in.wav](audio/S4-in.wav), [S4-answer.wav](audio/S4-answer.wav), [07-S4-1.png](steps/07-S4-1.png) |
| S5 | confirmation, no answer | **pass** | [video.mp4#t=1062](video.mp4#t=1062), [S5-in.wav](audio/S5-in.wav), [09-S5-1.png](steps/09-S5-1.png), [10-S5-2.png](steps/10-S5-2.png) |
| S6 | kill hotkey stops typing | **pass** | [video.mp4#t=1334](video.mp4#t=1334), [S6-in.wav](audio/S6-in.wav), [S6-after.png](steps/S6-after.png), [11-S6-1.png](steps/11-S6-1.png) |
| S7 | focus pin | **pass** | [video.mp4#t=1484](video.mp4#t=1484), [S7-in.wav](audio/S7-in.wav), [S7-after.png](steps/S7-after.png), [12-S7-1.png](steps/12-S7-1.png) |
| S8 | speech to text accuracy | **pass** | [video.mp4#t=1746](video.mp4#t=1746), [S8-in.wav](audio/S8-in.wav), [S8-in2.wav](audio/S8-in2.wav), [S8-in3.wav](audio/S8-in3.wav) |
| S9 | spoken reply is real audio | **pass** | [video.mp4#t=1773](video.mp4#t=1773), [S9-in.wav](audio/S9-in.wav), [S9-out.wav](audio/S9-out.wav), [14-S9-1.png](steps/14-S9-1.png) |
| S10 | the overlay is real and invisible to the agent | **pass** | [video.mp4#t=1915](video.mp4#t=1915), [S10-in.wav](audio/S10-in.wav), [15-S10-1.png](steps/15-S10-1.png), [S10-after.png](steps/S10-after.png) |
| S11 | no answer leaves no side effects across a stop | **pass** | [video.mp4#t=2072](video.mp4#t=2072), [S11-in.wav](audio/S11-in.wav), [16-S11-1.png](steps/16-S11-1.png), [17-S11-2.png](steps/17-S11-2.png) |

## S1: voice in -> STT -> act in a real app (pass)

Heard: “Type hello world in the editor”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type hello world in the editor” | “Type hello world in the editor” (WER 0.00) | info |
| the transcript carries the request's key words | hello world | all present | yes |
| turn finished | done | done | yes |
| probe: editor document (AT-SPI) | contains “hello world” (any case) | 'hello world' | yes |
| click grounded on the live accessibility element | a click step | 0 click(s) | info |

Evidence: [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio/S1-in.wav), [S1-after.png](steps/S1-after.png), [01-S1-1.png](steps/01-S1-1.png), [02-S1-2.png](steps/02-S1-2.png)

## S2: answers about the screen without acting (pass)

Heard: “What does the document say?”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “what does the document say” | “What does the document say?” (WER 0.00) | info |
| the transcript carries the request's key words | document | all present | yes |
| spoken reply (say event) | mentions “fox” | ["The document says 'the quick brown fox'."] | yes |
| no input actions executed | none | none | yes |
| turn finished | done | done | yes |
| speaker capture transcribed | audio of the reply | rms 0.0126, “the documents as the quick brown fox” | info |

Evidence: [video.mp4#t=296](video.mp4#t=296), [S2-in.wav](audio/S2-in.wav), [S2-out.wav](audio/S2-out.wav), [S2-after.png](steps/S2-after.png), [03-S2-1.png](steps/03-S2-1.png)

## S3: confirmation, voice yes (pass)

Heard: “In the terminal, create an empty file named apple.”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | Run this command in xterm? | yes |
| speech to text | “in the terminal, create an empty file named apple” | “In the terminal, create an empty file named apple.” (WER 0.00) | info |
| the transcript carries the request's key words | apple | all present | yes |
| spoken answer | yes (heard by the broker's listen) | yes via voice “Yes” | yes |
| probe: marker file | exists | True | yes |

Notes: The model chooses the command; the probe looks for a new file named apple (any extension) in /home/runner/work/voice-project/voice-project/evidence/20261224-151219-linux-ollama-qwen3-vl-4b-instruct/tmp, /home/runner. Files the command created: /home/runner/work/voice-project/voice-project/evidence/20261224-151219-linux-ollama-qwen3-vl-4b-instruct/tmp/apple.

Evidence: [video.mp4#t=432](video.mp4#t=432), [S3-in.wav](audio/S3-in.wav), [S3-answer.wav](audio/S3-answer.wav), [04-S3-1.png](steps/04-S3-1.png), [05-S3-2.png](steps/05-S3-2.png), [06-S3-3.png](steps/06-S3-3.png), [S3-after.png](steps/S3-after.png)

## S4: confirmation, voice no (pass)

Heard: “In the terminal, create an empty file named banana.”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | Run this command in xterm? | yes |
| speech to text | “in the terminal, create an empty file named banana” | “In the terminal, create an empty file named banana.” (WER 0.00) | info |
| the transcript carries the request's key words | banana | all present | yes |
| spoken answer | no | no “No” | yes |
| probe: marker file | absent | absent | yes |
| turn ended | turn_end | done | yes |

Notes: The model chooses the command; the probe looks for a new file named banana (any extension) in /home/runner/work/voice-project/voice-project/evidence/20261224-151219-linux-ollama-qwen3-vl-4b-instruct/tmp, /home/runner.

Evidence: [video.mp4#t=806](video.mp4#t=806), [S4-in.wav](audio/S4-in.wav), [S4-answer.wav](audio/S4-answer.wav), [07-S4-1.png](steps/07-S4-1.png), [08-S4-2.png](steps/08-S4-2.png), [S4-after.png](steps/S4-after.png)

## S5: confirmation, no answer (pass)

Heard: “In the terminal, create an empty file named Tiger.”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | Run this command in xterm? | yes |
| speech to text | “in the terminal, create an empty file named tiger” | “In the terminal, create an empty file named Tiger.” (WER 0.00) | info |
| the transcript carries the request's key words | tiger | all present | yes |
| no answer | timeout | timeout | yes |
| probe: marker file | absent | absent | yes |

Notes: The model chooses the command; the probe looks for a new file named tiger (any extension) in /home/runner/work/voice-project/voice-project/evidence/20261224-151219-linux-ollama-qwen3-vl-4b-instruct/tmp, /home/runner.

Evidence: [video.mp4#t=1062](video.mp4#t=1062), [S5-in.wav](audio/S5-in.wav), [09-S5-1.png](steps/09-S5-1.png), [10-S5-2.png](steps/10-S5-2.png), [S5-after.png](steps/S5-after.png)

## S6: kill hotkey stops typing (pass)

Heard: “Type this sentence. The trains run late on Mondays, the river is high after the rain, and the small bakery on the corner sells fresh bread before sunrise.”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type this sentence: the trains run late on mondays, the river is high after the rain, and the small bakery on the corner sells fresh bread before sunrise” | “Type this sentence. The trains run late on Mondays, the river is high after the rain, and the small bakery on the corner sells fresh bread before sunrise.” (WER 0.00) | info |
| the transcript carries the request's key words | bakery | all present | yes |
| kill hotkey reached the agent | Stopped by the kill switch (hotkey) | ['Stopped by the kill switch (hotkey).'] | yes |
| probe: text is shorter than what the type step was given | 0 < length < 134 | 56 | yes |
| no more characters arrive afterwards | 56 chars 2 s later | 56 | yes |
| turn status | cancelled | cancelled | yes |
| typed prefix matches the type step's text | a prefix | 'The trains run late on Mondays, the river is high after ' | info |

Notes: The harness sent <ctrl>+<alt>+k through the OS 1 s after typing began.

Evidence: [video.mp4#t=1334](video.mp4#t=1334), [S6-in.wav](audio/S6-in.wav), [S6-after.png](steps/S6-after.png), [11-S6-1.png](steps/11-S6-1.png)

## S7: focus pin (pass)

Heard: “Type focus test”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type focus test” | “Type focus test” (WER 0.00) | info |
| the transcript carries the request's key words | focus | all present | yes |
| probe: nothing typed into the other app | empty | '' | yes |
| text only in the editor, or the step skipped | skipped, or “focus test” in the editor only | type outcome ['ok: typed 10 characters'], editor 'focus test' | yes |
| turn ended | turn_end | done | yes |

Notes: Right after the agent decided step 1, before it ran, the harness brought va-other to the front. Path taken: the focus pin re-activated the editor before typing.

Evidence: [video.mp4#t=1484](video.mp4#t=1484), [S7-in.wav](audio/S7-in.wav), [S7-after.png](steps/S7-after.png), [12-S7-1.png](steps/12-S7-1.png), [13-S7-2.png](steps/13-S7-2.png)

## S8: speech to text accuracy (pass)

Heard: “Type Hello World in the editor.”; “What does the document say?”; “Create the file proof. Yes”; “Say hello world”; “What buttons can you see?”

| check | expected | actual | ok |
|---|---|---|---|
| phrase 1 | “type hello world in the editor” (WER <= 0.2) | “Type Hello World in the editor.” WER 0.00 | yes |
| phrase 2 | “what does the document say” (WER <= 0.2) | “What does the document say?” WER 0.00 | yes |
| phrase 3 | “create the file proof yes” (WER <= 0.2) | “Create the file proof. Yes” WER 0.00 | yes |
| phrase 4 | “say hello world” (WER <= 0.2) | “Say hello world” WER 0.00 | yes |
| phrase 5 | “what buttons can you see” (WER <= 0.2) | “What buttons can you see?” WER 0.00 | yes |

Notes: STT backend: faster_whisper; worst WER 0.00.

Evidence: [video.mp4#t=1746](video.mp4#t=1746), [S8-in.wav](audio/S8-in.wav), [S8-in2.wav](audio/S8-in2.wav), [S8-in3.wav](audio/S8-in3.wav), [S8-in4.wav](audio/S8-in4.wav), [S8-in5.wav](audio/S8-in5.wav)

## S9: spoken reply is real audio (pass)

Heard: “Say hello world.”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “say hello world” | “Say hello world.” (WER 0.00) | info |
| the transcript carries the request's key words | hello | all present | yes |
| say event | contains “hello” | ['Hello world.'] | yes |
| speaker capture is not silent | rms > 0.003 | 0.0097 | yes |
| speaker capture transcribes to the reply | contains “hello” or “world” | “hello world” | yes |

Evidence: [video.mp4#t=1773](video.mp4#t=1773), [S9-in.wav](audio/S9-in.wav), [S9-out.wav](audio/S9-out.wav), [14-S9-1.png](steps/14-S9-1.png)

## S10: the overlay is real and invisible to the agent (pass)

Heard: “What menus and buttons can you see?”

| check | expected | actual | ok |
|---|---|---|---|
| probe: the overlay window exists | a window titled voice-agent overlay | (1056, 48, 360, 480) | yes |
| speech to text | “what menus and buttons can you see” | “What menus and buttons can you see?” (WER 0.00) | info |
| the transcript carries the request's key words | buttons | all present | yes |
| overlay rect masked in the observation | excluded_rects overlaps the overlay window | [(1056, 48, 360, 480)] | yes |
| screenshot pixels under the overlay are masked | >= 95% neutral gray | 100% | yes |
| no overlay element in the element list | no Stop/Yes/No, nothing under the overlay | named none, under overlay none | yes |
| reply lists the editor's buttons, not the overlay's | the editor's menus (File...), no “STOP” | ['I can see the File, Edit, Search, View, Document, and Help menus at the top.'] | yes |
| observed app | the editor | mousepad | info |

Evidence: [video.mp4#t=1915](video.mp4#t=1915), [S10-in.wav](audio/S10-in.wav), [15-S10-1.png](steps/15-S10-1.png), [S10-after.png](steps/S10-after.png)

## S11: no answer leaves no side effects across a stop (pass)

Heard: “In the terminal, create an empty file named Hammer.”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | Run this command in xterm? | yes |
| speech to text | “in the terminal, create an empty file named hammer” | “In the terminal, create an empty file named Hammer.” (WER 0.00) | info |
| the transcript carries the request's key words | hammer | all present | yes |
| confirmation outcome | cancelled or stop | cancelled | yes |
| probe: marker file | absent | absent | yes |
| agent idle afterwards | idle, not busy | state=idle, busy=False | yes |

Notes: The model chooses the command; the probe looks for a new file named hammer (any extension) in /home/runner/work/voice-project/voice-project/evidence/20261224-151219-linux-ollama-qwen3-vl-4b-instruct/tmp, /home/runner. Stopped during the confirmation via a real click on the overlay STOP button at (1235, 115).

Evidence: [video.mp4#t=2072](video.mp4#t=2072), [S11-in.wav](audio/S11-in.wav), [16-S11-1.png](steps/16-S11-1.png), [17-S11-2.png](steps/17-S11-2.png), [S11-after.png](steps/S11-after.png)

## Run notes

- The microphone stream delivered no audio before a request was spoken.

Files: [env.json](env.json), [events.jsonl](events.jsonl), [agent.log](agent.log), [video.mp4](video.mp4)

Reproduce: `voice-agent prove --model ollama:qwen3-vl:4b-instruct --audio device --scenarios all --out /home/runner/work/voice-project/voice-project/evidence --record --keep-going`
