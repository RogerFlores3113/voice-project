"""Round 1 (model loop): config typos, keep_alive types, typed env overrides, new ollama knobs."""
from __future__ import annotations

import pytest

from voice_agent.config import Config, installed_presets, preset_for


def test_new_ollama_defaults():
    o = Config().ollama
    assert o.think is False and o.num_predict == 512 and o.warmup is True
    assert o.keep_alive == "30m"
    assert Config().screen.prompt_max_elements == 120


@pytest.mark.parametrize("toml_value, expected", [("-1", -1), ("0", 0), ('"1h"', "1h"), ("300", 300)])
def test_keep_alive_accepts_ollama_values_in_toml(tmp_path, toml_value, expected):
    p = tmp_path / "c.toml"
    p.write_text(f"[ollama]\nkeep_alive = {toml_value}\n")
    assert Config.load(p, env={}).ollama.keep_alive == expected


@pytest.mark.parametrize("raw, expected", [("-1", -1), ("0", 0), ("30m", "30m"), ("1", 1)])
def test_keep_alive_env_is_coerced_for_its_type(raw, expected):
    assert Config().with_env({"VA_OLLAMA__KEEP_ALIVE": raw}).ollama.keep_alive == expected


def test_env_coercion_uses_field_types():
    c = Config().with_env({
        "VA_AGENT__DRY_RUN": "1", "VA_OLLAMA__TEMPERATURE": "0", "VA_OLLAMA__THINK": "low",
        "VA_AUDIO__INPUT_DEVICE": "2", "VA_OLLAMA__PLANNER_MODEL": "none", "VA_AUDIO__STT_MODEL": "1",
        "VA_SAFETY__EXTRA_RISKY_LABELS": '["wire money"]',
    })
    assert c.agent.dry_run is True
    assert c.ollama.temperature == 0.0 and not isinstance(c.ollama.temperature, bool)
    assert c.ollama.think == "low"
    assert c.audio.input_device == 2
    assert c.ollama.planner_model is None
    assert c.audio.stt_model == "1"  # a string field keeps the string
    assert c.safety.extra_risky_labels == ["wire money"]


def test_think_true_from_env():
    assert Config().with_env({"VA_OLLAMA__THINK": "true"}).ollama.think is True


def test_unknown_toml_keys_warn_with_did_you_mean(tmp_path, caplog):
    p = tmp_path / "c.toml"
    p.write_text('[ollama]\nvison_model = "x"\n\n[agnet]\nmax_steps = 3\n\n[screen]\nmax_image_side = 1024\n')
    warnings: list[str] = []
    cfg = Config.load(p, env={}, warnings=warnings)
    assert cfg.screen.max_image_side == 1024
    assert any("ollama.vison_model" in w and "did you mean vision_model" in w for w in warnings)
    assert any("agnet" in w and "did you mean agent" in w for w in warnings)
    assert len(warnings) == 2
    assert "vison_model" in caplog.text  # also logged


def test_unknown_env_vars_warn_with_did_you_mean():
    warnings: list[str] = []
    Config().with_env({"VA_OLLAMA__VISON_MODEL": "x", "VA_AGNET__MAX_STEPS": "3",
                       "VA_CONFIG_DIR": "/tmp/x", "HOME": "/root"}, warnings)
    assert warnings == [
        "unknown environment variable VA_OLLAMA__VISON_MODEL (did you mean VA_OLLAMA__VISION_MODEL?); it is ignored",
        "unknown environment variable VA_AGNET__MAX_STEPS (did you mean VA_AGENT__MAX_STEPS?); it is ignored",
    ]


def test_toml_syntax_error_names_the_file(tmp_path):
    p = tmp_path / "broken.toml"
    p.write_text("[ollama\nhost = 1\n")
    with pytest.raises(ValueError, match="broken.toml"):
        Config.load(p, env={})


def test_installed_presets_ranked_and_filtered():
    assert installed_presets(["llava:7b", "qwen2.5vl:7b", "qwen3-vl:4b"]) == ["qwen3-vl:4b", "qwen2.5vl:7b"]
    assert installed_presets(["llava:7b"]) == []
    assert "not recommended" in preset_for("llama3.2-vision:11b").notes
