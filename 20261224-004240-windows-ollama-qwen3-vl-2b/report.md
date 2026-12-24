# voice-agent prove: windows / ollama:qwen3-vl:2b / audio file

Started 2026-12-24T00:42:40+00:00 UTC, took 563.4 s: 3 error, 7 fail, 1 pass.
Speech to text: faster_whisper. Speech out: sapi. Spoken words came from: synth.

Real run: real screen capture, accessibility tree, mouse and keyboard, microphone path, speech to text, speech output and overlay window. The planner is the real model ollama:qwen3-vl:2b.

| id | scenario | status | evidence |
|---|---|---|---|
| S1 | voice in -> STT -> act in a real app | **fail** | [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio\S1-in.wav), [S1-after.png](steps/S1-after.png) |
| S2 | answers about the screen without acting | **fail** | [video.mp4#t=69](video.mp4#t=69), [S2-in.wav](audio\S2-in.wav), [S2-after.png](steps/S2-after.png) |
| S3 | confirmation, voice yes | **fail** | [video.mp4#t=136](video.mp4#t=136), [S3-in.wav](audio\S3-in.wav), [S3-after.png](steps/S3-after.png) |
| S4 | confirmation, voice no | **error** | [video.mp4#t=227](video.mp4#t=227) |
| S5 | confirmation, no answer | **error** | [video.mp4#t=242](video.mp4#t=242) |
| S6 | kill hotkey stops typing | **fail** | [video.mp4#t=257](video.mp4#t=257), [S6-in.wav](audio\S6-in.wav), [S6-after.png](steps/S6-after.png) |
| S7 | focus pin | **fail** | [video.mp4#t=331](video.mp4#t=331), [S7-in.wav](audio\S7-in.wav), [S7-after.png](steps/S7-after.png) |
| S8 | speech to text accuracy | **pass** | [video.mp4#t=395](video.mp4#t=395), [S8-in.wav](audio\S8-in.wav), [S8-in2.wav](audio\S8-in2.wav), [S8-in3.wav](audio\S8-in3.wav) |
| S9 | spoken reply is real audio | **fail** | [video.mp4#t=411](video.mp4#t=411), [S9-in.wav](audio\S9-in.wav) |
| S10 | the overlay is real and invisible to the agent | **fail** | [video.mp4#t=475](video.mp4#t=475), [S10-in.wav](audio\S10-in.wav), [S10-after.png](steps/S10-after.png) |
| S11 | no answer leaves no side effects across a stop | **error** | [video.mp4#t=540](video.mp4#t=540) |

## S1: voice in -> STT -> act in a real app (fail)

Heard: “Type Hello World in the editor.”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type hello world in the editor” | “Type Hello World in the editor.” (WER 0.00) | info |
| the transcript carries the request's key words | hello world | all present | yes |
| turn finished | done | no turn end | **NO** |
| probe: editor document (AT-SPI) | contains “hello world” | '' | **NO** |
| click grounded on the live accessibility element | a click step | 0 click(s) | info |

Evidence: [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio\S1-in.wav), [S1-after.png](steps/S1-after.png)

## S2: answers about the screen without acting (fail)

Heard: “What does the document say?”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “what does the document say” | “What does the document say?” (WER 0.00) | info |
| the transcript carries the request's key words | document | all present | yes |
| spoken reply (say event) | mentions “fox” | [] | **NO** |
| no input actions executed | none | none | yes |
| turn finished | done | no turn end | **NO** |

Evidence: [video.mp4#t=69](video.mp4#t=69), [S2-in.wav](audio\S2-in.wav), [S2-after.png](steps/S2-after.png)

## S3: confirmation, voice yes (fail)

Heard: “Create the file proof yes”

| check | expected | actual | ok |
|---|---|---|---|
| gate asked | a confirmation request | none | **NO** |
| speech to text | “create the file proof yes” | “Create the file proof yes” (WER 0.00) | info |
| the transcript carries the request's key words | proof | all present | yes |
| spoken answer | yes (heard by the broker's listen) | none via - “” | **NO** |
| probe: marker file | exists | False | **NO** |

Notes: Planner types `New-Item -ItemType File 'D:\a\voice-project\voice-project\evidence\20261224-004240-windows-ollama-qwen3-vl-2b\tmp\va_yes.txt'` and presses Enter (always gated in a terminal).

Evidence: [video.mp4#t=136](video.mp4#t=136), [S3-in.wav](audio\S3-in.wav), [S3-after.png](steps/S3-after.png)

## S4: confirmation, voice no (error)

Notes: harness error: PlatformUnavailable: the PowerShell window did not appear Traceback (most recent call last): |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 580, in s4 |     await _confirm_scenario(ctx, res, "no", "no") |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 503, in _confirm_scenario |     await ctx.call(ctx.plat.open_terminal) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | voice_agent.prove.platform.PlatformUnavailable: the PowerShell window did not appear | 

Evidence: [video.mp4#t=227](video.mp4#t=227)

## S5: confirmation, no answer (error)

Notes: harness error: PlatformUnavailable: the PowerShell window did not appear Traceback (most recent call last): |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 584, in s5 |     await _confirm_scenario(ctx, res, "silent", None) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 503, in _confirm_scenario |     await ctx.call(ctx.plat.open_terminal) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | voice_agent.prove.platform.PlatformUnavailable: the PowerShell window did not appear | 

Evidence: [video.mp4#t=242](video.mp4#t=242)

## S6: kill hotkey stops typing (fail)

Heard: “Type the long paragraph.”

| check | expected | actual | ok |
|---|---|---|---|
| typing started | a type step | none | **NO** |
| speech to text | “type the long paragraph” | “Type the long paragraph.” (WER 0.00) | info |
| the transcript carries the request's key words | paragraph | all present | yes |
| kill hotkey reached the agent | Stopped by the kill switch (hotkey) | no notice | **NO** |
| probe: text is shorter than the paragraph | 0 < length < 377 | 0 | **NO** |
| no more characters arrive afterwards | 0 chars 2 s later | 0 | yes |
| turn status | cancelled | no turn end | **NO** |
| typed prefix matches the paragraph | a prefix | '' | info |

Evidence: [video.mp4#t=257](video.mp4#t=257), [S6-in.wav](audio\S6-in.wav), [S6-after.png](steps/S6-after.png)

## S7: focus pin (fail)

Heard: “Type focus test”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type focus test” | “Type focus test” (WER 0.00) | info |
| the transcript carries the request's key words | focus | all present | yes |
| probe: nothing typed into the other app | empty | the other app was never brought up (no type step ran) | **NO** |
| text only in the editor, or the step skipped | skipped, or “focus test” in the editor only | type outcome [], editor '' | **NO** |
| turn ended | turn_end | no turn end | **NO** |

Evidence: [video.mp4#t=331](video.mp4#t=331), [S7-in.wav](audio\S7-in.wav), [S7-after.png](steps/S7-after.png)

## S8: speech to text accuracy (pass)

Heard: “Type Hello World in the editor.”; “What does the document say?”; “Create the file proof yes”; “Say hello.”; “What buttons can you see?”

| check | expected | actual | ok |
|---|---|---|---|
| phrase 1 | “type hello world in the editor” (WER <= 0.2) | “Type Hello World in the editor.” WER 0.00 | yes |
| phrase 2 | “what does the document say” (WER <= 0.2) | “What does the document say?” WER 0.00 | yes |
| phrase 3 | “create the file proof yes” (WER <= 0.2) | “Create the file proof yes” WER 0.00 | yes |
| phrase 4 | “say hello” (WER <= 0.2) | “Say hello.” WER 0.00 | yes |
| phrase 5 | “what buttons can you see” (WER <= 0.2) | “What buttons can you see?” WER 0.00 | yes |

Notes: STT backend: faster_whisper; worst WER 0.00.

Evidence: [video.mp4#t=395](video.mp4#t=395), [S8-in.wav](audio\S8-in.wav), [S8-in2.wav](audio\S8-in2.wav), [S8-in3.wav](audio\S8-in3.wav), [S8-in4.wav](audio\S8-in4.wav), [S8-in5.wav](audio\S8-in5.wav)

## S9: spoken reply is real audio (fail)

Heard: “Say hello.”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “say hello” | “Say hello.” (WER 0.00) | info |
| the transcript carries the request's key words | hello | all present | yes |
| say event | contains “hello” | [] | **NO** |
| speaker monitor | available | no speaker monitor on this machine | **NO** |

Evidence: [video.mp4#t=411](video.mp4#t=411), [S9-in.wav](audio\S9-in.wav)

## S10: the overlay is real and invisible to the agent (fail)

Heard: “What buttons can you see?”

| check | expected | actual | ok |
|---|---|---|---|
| probe: the overlay window exists | a window titled voice-agent overlay | (640, 48, 344, 441) | yes |
| speech to text | “what buttons can you see” | “What buttons can you see?” (WER 0.00) | info |
| the transcript carries the request's key words | buttons | all present | yes |
| observation given to the planner | at least one | none (not scripted?) | **NO** |

Evidence: [video.mp4#t=475](video.mp4#t=475), [S10-in.wav](audio\S10-in.wav), [S10-after.png](steps/S10-after.png)

## S11: no answer leaves no side effects across a stop (error)

Notes: harness error: PlatformUnavailable: the PowerShell window did not appear Traceback (most recent call last): |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 588, in s11 |     await _confirm_scenario(ctx, res, "stop", None, stop=True) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 503, in _confirm_scenario |     await ctx.call(ctx.plat.open_terminal) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | voice_agent.prove.platform.PlatformUnavailable: the PowerShell window did not appear | 

Evidence: [video.mp4#t=540](video.mp4#t=540)

Files: [env.json](env.json), [events.jsonl](events.jsonl), [agent.log](agent.log), [video.mp4](video.mp4)

Reproduce: `voice-agent prove --model ollama:qwen3-vl:2b --audio file --scenarios all --out D:/a/voice-project/voice-project/evidence --record --keep-going`
