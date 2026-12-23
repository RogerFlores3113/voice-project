"""Round-2 doctor: --fix-permissions walks one pane at a time and waits for the mic answer;
the permission holder inside tmux/screen."""
from types import SimpleNamespace

from voice_agent import doctor


def fake_mods(state):
    """Fake pyobjc modules whose grants live in `state` (pane -> bool)."""
    def av_status(_):
        return 3 if state["Microphone"] else state.get("mic_status", 0)

    def request_mic(_, handler):
        state["asked"].append("mic")
        state["Microphone"] = state.get("mic_answer", False)
        handler(state["Microphone"])

    return {
        "ApplicationServices": SimpleNamespace(
            kAXTrustedCheckOptionPrompt="p",
            AXIsProcessTrustedWithOptions=lambda o: state["asked"].append(("ax", o["p"])) or state["Accessibility"]),
        "Quartz": SimpleNamespace(
            CGPreflightScreenCaptureAccess=lambda: state["Screen Recording"],
            CGRequestScreenCaptureAccess=lambda: state["asked"].append("screen") or state["Screen Recording"],
            CGPreflightListenEventAccess=lambda: state["Input Monitoring"],
            CGRequestListenEventAccess=lambda: state["asked"].append("listen") or state["Input Monitoring"]),
        "AVFoundation": SimpleNamespace(AVMediaTypeAudio="soun", AVCaptureDevice=SimpleNamespace(
            authorizationStatusForMediaType_=av_status,
            requestAccessForMediaType_completionHandler_=request_mic)),
    }


def base_state(**kw):
    state = {"Accessibility": True, "Screen Recording": False, "Input Monitoring": True,
             "Microphone": False, "asked": []}
    state.update(kw)
    return state


def test_walks_one_pane_at_a_time_and_rechecks_after_enter():
    state, opened, out = base_state(), [], []

    def ask(prompt):  # the user flips the switch for the pane that is open, then presses Enter
        state[opened[-1]] = True
        return ""

    panes = {v: k for k, v in doctor.SETTINGS_PANES.items()}
    rc = doctor.fix_permissions(platform="darwin", importer=lambda n: fake_mods(state)[n],
                                opener=lambda url: opened.append(panes[url]), env={"TERM_PROGRAM": "iTerm.app"},
                                out=out.append, ask=ask, interactive=True, mic_wait_s=0.1)
    assert rc == 0
    assert opened == ["Screen Recording", "Microphone"]  # never two panes at once
    assert "mic" in state["asked"] and "iTerm2" in out[0]


def test_non_interactive_opens_only_the_first_missing_pane():
    state, opened, out = base_state(), [], []
    rc = doctor.fix_permissions(platform="darwin", importer=lambda n: fake_mods(state)[n], opener=opened.append,
                                env={}, out=out.append, interactive=False, mic_wait_s=0.1)
    assert rc == 1 and opened == [doctor.SETTINGS_PANES["Screen Recording"]]
    assert "Still missing: Screen Recording, Microphone" in out[-1]


def test_mic_prompt_answer_is_awaited():
    state = base_state(**{"Screen Recording": True, "mic_answer": True})
    rc = doctor.fix_permissions(platform="darwin", importer=lambda n: fake_mods(state)[n], opener=lambda u: None,
                                env={}, out=lambda m: None, interactive=False, mic_wait_s=1.0)
    assert rc == 0


def test_granted_permissions_are_not_requested_again():
    state = base_state(**{"Screen Recording": True, "Microphone": True})
    assert doctor.fix_permissions(platform="darwin", importer=lambda n: fake_mods(state)[n], opener=lambda u: None,
                                  env={}, out=lambda m: None, interactive=False) == 0
    assert state["asked"] == [("ax", False)]  # only checked, never prompted
    assert doctor.fix_permissions(platform="linux", out=lambda m: None) == 3


def test_terminal_app_inside_tmux_and_screen():
    assert doctor.terminal_app({"TERM_PROGRAM": "tmux", "LC_TERMINAL": "iTerm2"}) == "iTerm2"
    assert "tmux" in doctor.terminal_app({"TERM_PROGRAM": "tmux"})
    assert "terminal app" in doctor.terminal_app({"TERM_PROGRAM": "tmux"})
    assert "terminal app" in doctor.terminal_app({"STY": "123.pts-0"})
