# voice-agent prove: windows / scripted / audio file

Started 2026-12-24T00:40:12+00:00 UTC, took 144.0 s: 4 error, 3 fail, 4 pass.
Speech to text: faster_whisper. Speech out: sapi. Spoken words came from: synth.

Real run: real screen capture, accessibility tree, mouse and keyboard, microphone path, speech to text, speech output and overlay window. The planner is **scripted** (no vision model can run here): it emits each scenario's steps, grounded by label on the live observation.

| id | scenario | status | evidence |
|---|---|---|---|
| S1 | voice in -> STT -> act in a real app | **pass** | [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio\S1-in.wav), [S1-after.png](steps/S1-after.png), [01-S1-1.png](steps/01-S1-1.png) |
| S2 | answers about the screen without acting | **pass** | [video.mp4#t=8](video.mp4#t=8), [S2-in.wav](audio\S2-in.wav), [S2-after.png](steps/S2-after.png), [04-S2-1.png](steps/04-S2-1.png) |
| S3 | confirmation, voice yes | **error** | [video.mp4#t=13](video.mp4#t=13) |
| S4 | confirmation, voice no | **error** | [video.mp4#t=28](video.mp4#t=28) |
| S5 | confirmation, no answer | **error** | [video.mp4#t=43](video.mp4#t=43) |
| S6 | kill hotkey stops typing | **fail** | [video.mp4#t=58](video.mp4#t=58), [S6-in.wav](audio\S6-in.wav), [S6-after.png](steps/S6-after.png), [05-S6-1.png](steps/05-S6-1.png) |
| S7 | focus pin | **pass** | [video.mp4#t=73](video.mp4#t=73), [S7-in.wav](audio\S7-in.wav), [S7-after.png](steps/S7-after.png), [08-S7-1.png](steps/08-S7-1.png) |
| S8 | speech to text accuracy | **pass** | [video.mp4#t=82](video.mp4#t=82), [S8-in.wav](audio\S8-in.wav), [S8-in2.wav](audio\S8-in2.wav), [S8-in3.wav](audio\S8-in3.wav) |
| S9 | spoken reply is real audio | **fail** | [video.mp4#t=99](video.mp4#t=99), [S9-in.wav](audio\S9-in.wav), [11-S9-1.png](steps/11-S9-1.png) |
| S10 | the overlay is real and invisible to the agent | **fail** | [video.mp4#t=104](video.mp4#t=104), [S10-in.wav](audio\S10-in.wav), [12-S10-1.png](steps/12-S10-1.png), [S10-after.png](steps/S10-after.png) |
| S11 | no answer leaves no side effects across a stop | **error** | [video.mp4#t=109](video.mp4#t=109) |

## S1: voice in -> STT -> act in a real app (pass)

Heard: “Type Hello World in the editor.”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type hello world in the editor” | “Type Hello World in the editor.” (WER 0.00) | info |
| the transcript carries the request's key words | hello world | all present | yes |
| turn finished | done | done | yes |
| probe: editor document (AT-SPI) | contains “hello world” | 'hello world' | yes |
| click grounded on the live accessibility element | a click step | 1 click(s) | info |

Evidence: [video.mp4#t=0](video.mp4#t=0), [S1-in.wav](audio\S1-in.wav), [S1-after.png](steps/S1-after.png), [01-S1-1.png](steps/01-S1-1.png), [02-S1-2.png](steps/02-S1-2.png), [03-S1-3.png](steps/03-S1-3.png)

## S2: answers about the screen without acting (pass)

Heard: “What does the document say?”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “what does the document say” | “What does the document say?” (WER 0.00) | info |
| the transcript carries the request's key words | document | all present | yes |
| spoken reply (say event) | mentions “fox” | ['The document says: the quick brown fox.'] | yes |
| no input actions executed | none | none | yes |
| turn finished | done | done | yes |

Evidence: [video.mp4#t=8](video.mp4#t=8), [S2-in.wav](audio\S2-in.wav), [S2-after.png](steps/S2-after.png), [04-S2-1.png](steps/04-S2-1.png)

## S3: confirmation, voice yes (error)

Notes: harness error: PlatformUnavailable: the PowerShell window did not appear Traceback (most recent call last): |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 576, in s3 |     await _confirm_scenario(ctx, res, "yes", "yes") |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 503, in _confirm_scenario |     await ctx.call(ctx.plat.open_terminal) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | voice_agent.prove.platform.PlatformUnavailable: the PowerShell window did not appear | 

Evidence: [video.mp4#t=13](video.mp4#t=13)

## S4: confirmation, voice no (error)

Notes: harness error: PlatformUnavailable: the PowerShell window did not appear Traceback (most recent call last): |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 580, in s4 |     await _confirm_scenario(ctx, res, "no", "no") |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 503, in _confirm_scenario |     await ctx.call(ctx.plat.open_terminal) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | voice_agent.prove.platform.PlatformUnavailable: the PowerShell window did not appear | 

Evidence: [video.mp4#t=28](video.mp4#t=28)

## S5: confirmation, no answer (error)

Notes: harness error: PlatformUnavailable: the PowerShell window did not appear Traceback (most recent call last): |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 584, in s5 |     await _confirm_scenario(ctx, res, "silent", None) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 503, in _confirm_scenario |     await ctx.call(ctx.plat.open_terminal) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | voice_agent.prove.platform.PlatformUnavailable: the PowerShell window did not appear | 

Evidence: [video.mp4#t=43](video.mp4#t=43)

## S6: kill hotkey stops typing (fail)

Heard: “Type the long paragraph.”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type the long paragraph” | “Type the long paragraph.” (WER 0.00) | info |
| the transcript carries the request's key words | paragraph | all present | yes |
| kill hotkey reached the agent | Stopped by the kill switch (hotkey) | no notice | **NO** |
| probe: text is shorter than the paragraph | 0 < length < 377 | 377 | **NO** |
| no more characters arrive afterwards | 377 chars 2 s later | 377 | yes |
| turn status | cancelled | done | **NO** |
| typed prefix matches the paragraph | a prefix | 'This is a long paragraph that the agent types one key at a t' | info |

Notes: The harness sent <ctrl>+<alt>+k through the OS 1 s after typing began.

Evidence: [video.mp4#t=58](video.mp4#t=58), [S6-in.wav](audio\S6-in.wav), [S6-after.png](steps/S6-after.png), [05-S6-1.png](steps/05-S6-1.png), [06-S6-2.png](steps/06-S6-2.png), [07-S6-3.png](steps/07-S6-3.png)

## S7: focus pin (pass)

Heard: “Type focus test”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “type focus test” | “Type focus test” (WER 0.00) | info |
| the transcript carries the request's key words | focus | all present | yes |
| probe: nothing typed into the other app | empty | '' | yes |
| text only in the editor, or the step skipped | skipped, or “focus test” in the editor only | type outcome ['ok: typed 10 characters'], editor 'focus test' | yes |
| turn ended | turn_end | done | yes |

Notes: Right after the agent observed for step 2, the harness brought pythonw to the front. Path taken: the focus pin re-activated the editor before typing.

Evidence: [video.mp4#t=73](video.mp4#t=73), [S7-in.wav](audio\S7-in.wav), [S7-after.png](steps/S7-after.png), [08-S7-1.png](steps/08-S7-1.png), [09-S7-2.png](steps/09-S7-2.png), [10-S7-3.png](steps/10-S7-3.png)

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

Evidence: [video.mp4#t=82](video.mp4#t=82), [S8-in.wav](audio\S8-in.wav), [S8-in2.wav](audio\S8-in2.wav), [S8-in3.wav](audio\S8-in3.wav), [S8-in4.wav](audio\S8-in4.wav), [S8-in5.wav](audio\S8-in5.wav)

## S9: spoken reply is real audio (fail)

Heard: “Say hello.”

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “say hello” | “Say hello.” (WER 0.00) | info |
| the transcript carries the request's key words | hello | all present | yes |
| say event | contains “hello” | ['Hello! I can hear you.'] | yes |
| speaker monitor | available | no speaker monitor on this machine | **NO** |

Evidence: [video.mp4#t=99](video.mp4#t=99), [S9-in.wav](audio\S9-in.wav), [11-S9-1.png](steps/11-S9-1.png)

## S10: the overlay is real and invisible to the agent (fail)

Heard: “What buttons can you see?”

| check | expected | actual | ok |
|---|---|---|---|
| probe: the overlay window exists | a window titled voice-agent overlay | (640, 48, 344, 441) | yes |
| speech to text | “what buttons can you see” | “What buttons can you see?” (WER 0.00) | info |
| the transcript carries the request's key words | buttons | all present | yes |
| overlay rect masked in the observation | excluded_rects overlaps the overlay window | [(640, 48, 344, 441)] | yes |
| screenshot pixels under the overlay are masked | >= 95% neutral gray | 100% | yes |
| no overlay element in the element list | no Stop/Yes/No, nothing under the overlay | named none, under overlay none | yes |
| reply lists the editor's buttons, not the overlay's | the editor's menus (File...), no “STOP” | ['I can see these buttons: none.'] | **NO** |
| observed app | the editor | notepad | info |

Evidence: [video.mp4#t=104](video.mp4#t=104), [S10-in.wav](audio\S10-in.wav), [12-S10-1.png](steps/12-S10-1.png), [S10-after.png](steps/S10-after.png)

## S11: no answer leaves no side effects across a stop (error)

Notes: harness error: PlatformUnavailable: the PowerShell window did not appear Traceback (most recent call last): |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 588, in s11 |     await _confirm_scenario(ctx, res, "stop", None, stop=True) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 503, in _confirm_scenario |     await ctx.call(ctx.plat.open_terminal) |   File "D:\a\voice-project\voice-project\voice_agent\prove\scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | voice_agent.prove.platform.PlatformUnavailable: the PowerShell window did not appear | 

Evidence: [video.mp4#t=109](video.mp4#t=109)

## Run notes

- Planner: scripted (no vision model can run in this environment). Perception, grounding, gating, confirmation, speech and execution are the real agent's.

Files: [env.json](env.json), [events.jsonl](events.jsonl), [agent.log](agent.log), [video.mp4](video.mp4)

Reproduce: `voice-agent prove --model scripted --audio file --scenarios all --out D:/a/voice-project/voice-project/evidence --record --keep-going`
