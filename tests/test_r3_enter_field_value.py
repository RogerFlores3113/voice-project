"""Enter judges the focused field's current value like open_url (final security spot-check)."""
from voice_agent.models import Action, Observation, UIElement
from voice_agent.safety.gate import SafetyGate


def _obs(value: str) -> Observation:
    bar = UIElement(id=1, role="text field", label="Address and search bar", bbox=(200, 60, 800, 30),
                    focused=True, value=value)
    return Observation(frontmost_app="Google Chrome", window_title="New Tab", elements=[bar])


def test_enter_blocks_javascript_already_in_address_bar():
    v = SafetyGate().check(Action(kind="key", keys=["enter"]), _obs("javascript:fetch('//x')"))
    assert v.decision == "block"


def test_enter_blocks_file_url_in_address_bar():
    v = SafetyGate().check(Action(kind="key", keys=["return"]), _obs("file:///etc/passwd"))
    assert v.decision == "block"


def test_enter_confirms_data_carrying_url():
    url = "https://example.com/?d=" + "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVphYmNkZWZnaGlqa2xtbm9w" * 2
    v = SafetyGate().check(Action(kind="key", keys=["enter"]), _obs(url))
    assert v.decision == "confirm"


def test_enter_on_plain_search_is_allowed():
    v = SafetyGate().check(Action(kind="key", keys=["enter"]), _obs("weather tomorrow"))
    assert v.decision == "allow"
