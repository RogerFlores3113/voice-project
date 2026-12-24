# voice-agent prove: macos / scripted / audio device

Started 2026-12-24T00:57:23+00:00 UTC, took 254.8 s: 9 error, 2 fail.
Speech to text: mlx_whisper. Speech out: say. Spoken words came from: synth.

Real run: real screen capture, accessibility tree, mouse and keyboard, microphone path, speech to text, speech output and overlay window. The planner is **scripted** (no vision model can run here): it emits each scenario's steps, grounded by label on the live observation.

| id | scenario | status | evidence |
|---|---|---|---|
| S1 | voice in -> STT -> act in a real app | **error** | [video.mp4#t=0](video.mp4#t=0) |
| S2 | answers about the screen without acting | **error** | [video.mp4#t=15](video.mp4#t=15) |
| S3 | confirmation, voice yes | **error** | [video.mp4#t=30](video.mp4#t=30) |
| S4 | confirmation, voice no | **error** | [video.mp4#t=45](video.mp4#t=45) |
| S5 | confirmation, no answer | **error** | [video.mp4#t=60](video.mp4#t=60) |
| S6 | kill hotkey stops typing | **error** | [video.mp4#t=75](video.mp4#t=75) |
| S7 | focus pin | **error** | [video.mp4#t=90](video.mp4#t=90) |
| S8 | speech to text accuracy | **fail** | [video.mp4#t=105](video.mp4#t=105), [S8-in.wav](audio/S8-in.wav), [S8-in2.wav](audio/S8-in2.wav), [S8-in3.wav](audio/S8-in3.wav) |
| S9 | spoken reply is real audio | **fail** | [video.mp4#t=161](video.mp4#t=161), [S9-in.wav](audio/S9-in.wav) |
| S10 | the overlay is real and invisible to the agent | **error** | [video.mp4#t=192](video.mp4#t=192) |
| S11 | no answer leaves no side effects across a stop | **error** | [video.mp4#t=207](video.mp4#t=207) |

## S1: voice in -> STT -> act in a real app (error)

Notes: harness error: TimeoutExpired: Command '['osascript', '-e', 'tell application "TextEdit"\nactivate\nclose every document saving no\nmake new document with properties {text:""}\nend tell']' timed out after 15.0 seconds Traceback (most recent call last): |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 444, in s1 |     await ctx.call(ctx.plat.open_editor, "") |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ |   File "/Library/Frameworks/Python.framework/Versions/3.12/lib/python3.12/asyncio/threads.py", line 25, in to_thread |     return await loop.run_in_executor(None, func_call) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | subprocess.TimeoutExpired: Command '['osascript', '-e', 'tell application "TextEdit"\nactivate\nclose every document saving no\nmake new document with properties {text:""}\nend tell']' timed out after 15.0 seconds | 

Evidence: [video.mp4#t=0](video.mp4#t=0)

## S2: answers about the screen without acting (error)

Notes: harness error: TimeoutExpired: Command '['osascript', '-e', 'tell application "TextEdit"\nactivate\nclose every document saving no\nmake new document with properties {text:"the quick brown fox"}\nend tell']' timed out after 15.0 seconds Traceback (most recent call last): |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 468, in s2 |     await ctx.call(ctx.plat.open_editor, "the quick brown fox") |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ |   File "/Library/Frameworks/Python.framework/Versions/3.12/lib/python3.12/asyncio/threads.py", line 25, in to_thread |     return await loop.run_in_executor(None, func_call) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | subprocess.TimeoutExpired: Command '['osascript', '-e', 'tell application "TextEdit"\nactivate\nclose every document saving no\nmake new document with properties {text:"the quick brown fox"}\nend tell']' timed out after 15.0 seconds | 

Evidence: [video.mp4#t=15](video.mp4#t=15)

## S3: confirmation, voice yes (error)

Notes: harness error: TimeoutExpired: Command '['osascript', '-e', 'tell application "Terminal"\nactivate\nset t to do script ""\ndelay 0.5\nreturn id of front window\nend tell']' timed out after 15.0 seconds Traceback (most recent call last): |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 576, in s3 |     await _confirm_scenario(ctx, res, "yes", "yes") |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 503, in _confirm_scenario |     await ctx.call(ctx.plat.open_terminal) |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | subprocess.TimeoutExpired: Command '['osascript', '-e', 'tell application "Terminal"\nactivate\nset t to do script ""\ndelay 0.5\nreturn id of front window\nend tell']' timed out after 15.0 seconds | 

Evidence: [video.mp4#t=30](video.mp4#t=30)

## S4: confirmation, voice no (error)

Notes: harness error: TimeoutExpired: Command '['osascript', '-e', 'tell application "Terminal"\nactivate\nset t to do script ""\ndelay 0.5\nreturn id of front window\nend tell']' timed out after 15.0 seconds Traceback (most recent call last): |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 580, in s4 |     await _confirm_scenario(ctx, res, "no", "no") |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 503, in _confirm_scenario |     await ctx.call(ctx.plat.open_terminal) |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | subprocess.TimeoutExpired: Command '['osascript', '-e', 'tell application "Terminal"\nactivate\nset t to do script ""\ndelay 0.5\nreturn id of front window\nend tell']' timed out after 15.0 seconds | 

Evidence: [video.mp4#t=45](video.mp4#t=45)

## S5: confirmation, no answer (error)

Notes: harness error: TimeoutExpired: Command '['osascript', '-e', 'tell application "Terminal"\nactivate\nset t to do script ""\ndelay 0.5\nreturn id of front window\nend tell']' timed out after 15.0 seconds Traceback (most recent call last): |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 584, in s5 |     await _confirm_scenario(ctx, res, "silent", None) |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 503, in _confirm_scenario |     await ctx.call(ctx.plat.open_terminal) |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | subprocess.TimeoutExpired: Command '['osascript', '-e', 'tell application "Terminal"\nactivate\nset t to do script ""\ndelay 0.5\nreturn id of front window\nend tell']' timed out after 15.0 seconds | 

Evidence: [video.mp4#t=60](video.mp4#t=60)

## S6: kill hotkey stops typing (error)

Notes: harness error: TimeoutExpired: Command '['osascript', '-e', 'tell application "TextEdit"\nactivate\nclose every document saving no\nmake new document with properties {text:""}\nend tell']' timed out after 15.0 seconds Traceback (most recent call last): |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 593, in s6 |     await ctx.call(ctx.plat.open_editor, "") |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ |   File "/Library/Frameworks/Python.framework/Versions/3.12/lib/python3.12/asyncio/threads.py", line 25, in to_thread |     return await loop.run_in_executor(None, func_call) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | subprocess.TimeoutExpired: Command '['osascript', '-e', 'tell application "TextEdit"\nactivate\nclose every document saving no\nmake new document with properties {text:""}\nend tell']' timed out after 15.0 seconds | 

Evidence: [video.mp4#t=75](video.mp4#t=75)

## S7: focus pin (error)

Notes: harness error: TimeoutExpired: Command '['osascript', '-e', 'tell application "TextEdit"\nactivate\nclose every document saving no\nmake new document with properties {text:""}\nend tell']' timed out after 15.0 seconds Traceback (most recent call last): |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 630, in s7 |     await ctx.call(ctx.plat.open_editor, "") |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ |   File "/Library/Frameworks/Python.framework/Versions/3.12/lib/python3.12/asyncio/threads.py", line 25, in to_thread |     return await loop.run_in_executor(None, func_call) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | subprocess.TimeoutExpired: Command '['osascript', '-e', 'tell application "TextEdit"\nactivate\nclose every document saving no\nmake new document with properties {text:""}\nend tell']' timed out after 15.0 seconds | 

Evidence: [video.mp4#t=90](video.mp4#t=90)

## S8: speech to text accuracy (fail)

Heard: “”; “”; “”; “”; “”

| check | expected | actual | ok |
|---|---|---|---|
| phrase 1 | “type hello world in the editor” (WER <= 0.2) | “” WER 1.00 | **NO** |
| phrase 2 | “what does the document say” (WER <= 0.2) | “” WER 1.00 | **NO** |
| phrase 3 | “create the file proof yes” (WER <= 0.2) | “” WER 1.00 | **NO** |
| phrase 4 | “say hello” (WER <= 0.2) | “” WER 1.00 | **NO** |
| phrase 5 | “what buttons can you see” (WER <= 0.2) | “” WER 1.00 | **NO** |

Notes: STT backend: mlx_whisper; worst WER 1.00.

Evidence: [video.mp4#t=105](video.mp4#t=105), [S8-in.wav](audio/S8-in.wav), [S8-in2.wav](audio/S8-in2.wav), [S8-in3.wav](audio/S8-in3.wav), [S8-in4.wav](audio/S8-in4.wav), [S8-in5.wav](audio/S8-in5.wav)

## S9: spoken reply is real audio (fail)

| check | expected | actual | ok |
|---|---|---|---|
| speech to text | “say hello” | “” (WER 1.00) | info |
| the transcript carries the request's key words | hello | missing ['hello'] | **NO** |
| say event | contains “hello” | [] | **NO** |
| speaker monitor | available | no speaker monitor on this machine | **NO** |

Notes: No turn started (transcripts: none).

Evidence: [video.mp4#t=161](video.mp4#t=161), [S9-in.wav](audio/S9-in.wav)

## S10: the overlay is real and invisible to the agent (error)

| check | expected | actual | ok |
|---|---|---|---|
| probe: the overlay window exists | a window titled voice-agent overlay | (640, 48, 360, 480) | yes |

Notes: harness error: TimeoutExpired: Command '['osascript', '-e', 'tell application "TextEdit"\nactivate\nclose every document saving no\nmake new document with properties {text:"the overlay floats over this document"}\nend tell']' timed out after 15.0 seconds Traceback (most recent call last): |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 722, in s10 |     await ctx.call(ctx.plat.open_editor, "the overlay floats over this document") |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ |   File "/Library/Frameworks/Python.framework/Versions/3.12/lib/python3.12/asyncio/threads.py", line 25, in to_thread |     return await loop.run_in_executor(None, func_call) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | subprocess.TimeoutExpired: Command '['osascript', '-e', 'tell application "TextEdit"\nactivate\nclose every document saving no\nmake new document with properties {text:"the overlay floats over this document"}\nend tell']' timed out after 15.0 seconds | 

Evidence: [video.mp4#t=192](video.mp4#t=192)

## S11: no answer leaves no side effects across a stop (error)

Notes: harness error: TimeoutExpired: Command '['osascript', '-e', 'tell application "Terminal"\nactivate\nset t to do script ""\ndelay 0.5\nreturn id of front window\nend tell']' timed out after 15.0 seconds Traceback (most recent call last): |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 832, in run_one |     await sc.run(ctx, res) |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 588, in s11 |     await _confirm_scenario(ctx, res, "stop", None, stop=True) |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 503, in _confirm_scenario |     await ctx.call(ctx.plat.open_terminal) |   File "/Users/runner/work/voice-project/voice-project/voice_agent/prove/scenarios.py", line 239, in call |     return await asyncio.to_thread(fn, *args) |            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ | subprocess.TimeoutExpired: Command '['osascript', '-e', 'tell application "Terminal"\nactivate\nset t to do script ""\ndelay 0.5\nreturn id of front window\nend tell']' timed out after 15.0 seconds | 

Evidence: [video.mp4#t=207](video.mp4#t=207)

## Run notes

- Planner: scripted (no vision model can run in this environment). Perception, grounding, gating, confirmation, speech and execution are the real agent's.
- Push-to-talk was pressed programmatically: the real hotkey did not reach pynput.

Files: [env.json](env.json), [events.jsonl](events.jsonl), [agent.log](agent.log)

Reproduce: `voice-agent prove --model scripted --audio device --scenarios all --out /Users/runner/work/voice-project/voice-project/evidence --record --keep-going`
