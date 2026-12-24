"""Configuration: pydantic models, TOML load/save, VA_* environment overrides, model presets."""
from __future__ import annotations

import difflib
import ipaddress
import json
import logging
import os
import sys
import tomllib
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, TypeAdapter, ValidationError, field_validator

APP_NAME = "voice-agent"

log = logging.getLogger("voice_agent.config")

CoordMode = Literal["norm1000", "pixels", "element"]


class ModelPreset(BaseModel):
    name: str
    coords: CoordMode
    notes: str = ""


#: Known local vision models and how they express coordinates.
PRESETS: dict[str, ModelPreset] = {
    "qwen3-vl:8b": ModelPreset(name="qwen3-vl:8b", coords="norm1000", notes="default; good grounding, ~6 GB"),
    "qwen3-vl:4b": ModelPreset(name="qwen3-vl:4b", coords="norm1000", notes="low memory"),
    "qwen3-vl:30b": ModelPreset(name="qwen3-vl:30b", coords="norm1000", notes="MoE, best quality if it fits"),
    "qwen2.5vl:7b": ModelPreset(name="qwen2.5vl:7b", coords="pixels", notes="Search's default; pixel coords"),
    "qwen2.5vl:3b": ModelPreset(name="qwen2.5vl:3b", coords="pixels", notes="low memory"),
    "gemma3:12b": ModelPreset(name="gemma3:12b", coords="element", notes="element ids only"),
    "llama3.2-vision:11b": ModelPreset(name="llama3.2-vision:11b", coords="element",
                                       notes="element ids only; weak on UI screenshots, not recommended"),
    "mistral-small3.2:24b": ModelPreset(name="mistral-small3.2:24b", coords="element", notes="element ids only"),
}


def preset_for(model: str) -> ModelPreset | None:
    if model in PRESETS:
        return PRESETS[model]
    base = model.split(":")[0]
    for k, p in PRESETS.items():
        if k.split(":")[0] == base:
            return p
    return None


def installed_presets(installed: Iterable[str]) -> list[str]:
    """Installed model names that match a known preset, best first (PRESETS order)."""
    order = {k: i for i, k in enumerate(PRESETS)}
    known = [(order[p.name], m) for m in installed if (p := preset_for(m)) is not None]
    return [m for _, m in sorted(known)]


def _is_loopback_host(url: str) -> bool:
    host = (urlparse(url).hostname or "").strip("[]").lower()
    if host in ("localhost", "localhost.localdomain"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class OllamaConfig(BaseModel):
    """Ollama connection and model settings.

    `think` and `num_predict` apply to the vision model (single-model mode, and the describe call
    in two-model mode). The planner has its own pair: `planner_think` (None = don't send `think`,
    so the model's default applies; reasoning planners such as gpt-oss always think, and need
    "low"/"medium"/"high" rather than a bool) and `planner_num_predict` (default 1024, room for a
    planner that reasons before answering).
    """

    host: str = "http://127.0.0.1:11434"
    vision_model: str = "qwen3-vl:8b"
    planner_model: str | None = None  # optional text-only planner (two-model mode)
    coords: CoordMode | None = None   # None = from preset (fallback "element")
    temperature: float = 0.1
    num_ctx: int = 8192
    num_predict: int = 512            # output cap per call (a runaway reply stops here)
    #: Ollama's `num_gpu` (layers on the GPU). None = Ollama decides; 0 = run on the CPU, which is
    #: faster on a virtual GPU such as a macOS virtual machine's.
    num_gpu: int | None = None
    #: Ollama's `think`. False skips hidden reasoning (much faster); gpt-oss takes "low"/"medium"/"high".
    think: bool | Literal["low", "medium", "high"] = False
    #: How long Ollama keeps the model loaded: a duration ("30m") or seconds (-1 = forever, 0 = unload).
    keep_alive: str | int = "30m"
    planner_think: bool | Literal["low", "medium", "high"] | None = None  # None = model default
    planner_num_predict: int = 1024   # output cap for planner calls (two-model mode)
    warmup: bool = True               # load the model at startup so the first request isn't slow
    request_timeout_s: float = 120.0

    def coord_mode(self) -> CoordMode:
        if self.coords:
            return self.coords
        p = preset_for(self.vision_model)
        return p.coords if p else "element"


class PrivacyConfig(BaseModel):
    allow_remote_ollama: bool = False


class AudioConfig(BaseModel):
    mode: Literal["push_to_talk", "hands_free", "wake_word", "off"] = "push_to_talk"
    stt: Literal["auto", "faster_whisper", "mlx_whisper", "whispercpp", "pocketsphinx", "fake"] = "auto"
    stt_model: str = "small.en"
    whispercpp_url: str = "http://127.0.0.1:8178"
    #: faster-whisper device: auto = CUDA (float16) when a GPU and its libraries are usable, else CPU (int8)
    stt_device: Literal["auto", "cuda", "cpu"] = "auto"
    tts: Literal["auto", "say", "sapi", "piper", "kokoro", "espeak", "none"] = "auto"
    tts_voice: str | None = None  # say voice name / piper voice path / kokoro voice id
    tts_rate: int | None = None
    input_device: str | int | None = None
    vad_threshold: float = 0.015
    silence_ms: int = 900
    max_utterance_s: float = 30.0
    wake_word: str = "hey_jarvis"
    confirm_listen_s: float = 8.0


class HotkeyConfig(BaseModel):
    push_to_talk: str = "alt_r" if sys.platform == "darwin" else "ctrl_r"
    kill: str = "<ctrl>+<alt>+<cmd>+k" if sys.platform == "darwin" else "<ctrl>+<alt>+k"
    triple_esc_stops: bool = True


class ScreenConfig(BaseModel):
    max_image_side: int = 1280
    draw_marks: bool = True
    max_elements: int = 300           # accessibility walk limit (ids, marks, grounding)
    prompt_max_elements: int = 120    # elements listed in the model prompt (focused/interactive first)
    use_accessibility: bool = True
    #: macOS: when a Chromium/Electron app's accessibility tree comes back empty, set
    #: AXManualAccessibility / AXEnhancedUserInterface on it so its web content is exposed.
    enable_web_accessibility: bool = True


class AgentConfig(BaseModel):
    max_steps: int = 25
    turn_timeout_s: float = 300.0
    settle_ms: int = 600
    max_consecutive_errors: int = 3
    history_turns: int = 6
    dry_run: bool = False


class SafetyConfig(BaseModel):
    confirm_timeout_s: float = 20.0
    extra_risky_labels: list[str] = Field(default_factory=list)
    extra_comms_apps: list[str] = Field(default_factory=list)
    allow_applescript: bool = True   # still always confirmed
    allow_open_url: bool = True      # non-local URLs confirmed


class UIConfig(BaseModel):
    overlay: bool = True
    menubar: bool = True
    host: str = "127.0.0.1"
    port: int = 0  # 0 = pick a free port

    @field_validator("host")
    @classmethod
    def _loopback_only(cls, v: str) -> str:
        if not _is_loopback_host(f"http://{v}"):
            raise ValueError("ui.host must be a loopback address (127.0.0.1 or localhost)")
        return v


class DebugConfig(BaseModel):
    save_captures: bool = False
    log_typed_text: bool = False
    log_level: str = "INFO"


class Config(BaseModel):
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    audio: AudioConfig = Field(default_factory=AudioConfig)
    hotkeys: HotkeyConfig = Field(default_factory=HotkeyConfig)
    screen: ScreenConfig = Field(default_factory=ScreenConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    ui: UIConfig = Field(default_factory=UIConfig)
    debug: DebugConfig = Field(default_factory=DebugConfig)

    def check_privacy(self) -> None:
        """Raise if the config would send data off the machine without opt-in."""
        if not self.privacy.allow_remote_ollama and not _is_loopback_host(self.ollama.host):
            raise ValueError(
                f"ollama.host {self.ollama.host!r} is not on this machine. Screenshots would leave your "
                "computer. Set privacy.allow_remote_ollama = true to allow it."
            )

    # ---- persistence -------------------------------------------------
    @classmethod
    def load(cls, path: Path | None = None, env: Mapping[str, str] | None = None,
             warnings: list[str] | None = None) -> "Config":
        """Load TOML then apply VA_* overrides.

        Unknown keys (typos) are not errors: each produces a "did you mean" warning, logged and
        appended to `warnings` when given. A TOML syntax error is a ValueError naming the file.
        """
        p = path or default_config_path()
        data: dict[str, Any] = {}
        if p.exists():
            try:
                data = tomllib.loads(p.read_text(encoding="utf-8"))
            except tomllib.TOMLDecodeError as e:
                raise ValueError(f"{p}: {e}") from e
            _warn(unknown_keys(data, cls), warnings)
        cfg = cls.model_validate(data)
        return cfg.with_env(env, warnings)

    def save(self, path: Path | None = None) -> Path:
        import tomli_w

        p = path or default_config_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        data = self.model_dump(exclude_none=True)
        p.write_text(tomli_w.dumps(data), encoding="utf-8")
        return p

    def with_env(self, env: Mapping[str, str] | None = None,
                 warnings: list[str] | None = None) -> "Config":
        """Apply VA_SECTION__FIELD=value overrides, e.g. VA_OLLAMA__VISION_MODEL=qwen2.5vl:7b.

        Values are converted for the target field's type ("-1" -> -1 for keep_alive, "1" -> True
        for a bool). Unknown VA_SECTION__FIELD names produce a "did you mean" warning.
        """
        e = os.environ if env is None else env
        data = self.model_dump()
        sections = type(self).model_fields
        changed = False
        problems: list[str] = []
        for k, v in e.items():
            if not k.startswith("VA_") or "__" not in k:
                continue
            section, _, field = k[3:].lower().partition("__")
            sub = _model_type(sections[section].annotation) if section in sections else None
            if sub is None or field not in sub.model_fields:
                problems.append(_env_warning(k, section, field, sub))
                continue
            data[section][field] = _coerce(v, sub.model_fields[field].annotation)
            changed = True
        _warn(problems, warnings)
        return type(self).model_validate(data) if changed else self


# ---- typo warnings and env coercion -------------------------------------------------------
def _model_type(annotation: Any) -> type[BaseModel] | None:
    return annotation if isinstance(annotation, type) and issubclass(annotation, BaseModel) else None


def _did_you_mean(name: str, options: Iterable[str]) -> str:
    close = difflib.get_close_matches(name, list(options), n=1, cutoff=0.6)
    return f" (did you mean {close[0]}?)" if close else ""


def unknown_keys(data: Mapping[str, Any], model: type[BaseModel], prefix: str = "") -> list[str]:
    """Warnings for keys in `data` that `model` (recursively) doesn't define."""
    out: list[str] = []
    fields = model.model_fields
    for key, val in data.items():
        if key not in fields:
            out.append(f"unknown config key {prefix}{key}{_did_you_mean(key, fields)}; it is ignored")
            continue
        sub = _model_type(fields[key].annotation)
        if sub is not None and isinstance(val, Mapping):
            out.extend(unknown_keys(val, sub, f"{prefix}{key}."))
    return out


def _env_warning(var: str, section: str, field: str, sub: type[BaseModel] | None) -> str:
    if sub is None:
        close = difflib.get_close_matches(section, list(Config.model_fields), n=1, cutoff=0.6)
        hint = f" (did you mean VA_{close[0].upper()}__{field.upper()}?)" if close else ""
    else:
        close = difflib.get_close_matches(field, list(sub.model_fields), n=1, cutoff=0.6)
        hint = f" (did you mean VA_{section.upper()}__{close[0].upper()}?)" if close else ""
    return f"unknown environment variable {var}{hint}; it is ignored"


def _warn(problems: list[str], sink: list[str] | None) -> None:
    for msg in problems:
        log.warning(msg)
        if sink is not None:
            sink.append(msg)


def _candidates(raw: str) -> list[Any]:
    """Plausible typed readings of an environment string, most specific first."""
    low = raw.strip().lower()
    out: list[Any] = []
    if low in ("none", "null", ""):
        out.append(None)
    if low in ("true", "yes", "on", "1"):
        out.append(True)
    if low in ("false", "no", "off", "0"):
        out.append(False)
    for t in (int, float):
        try:
            out.append(t(raw))
        except ValueError:
            pass
    if raw.strip()[:1] in ("[", "{"):
        try:
            out.append(json.loads(raw))
        except json.JSONDecodeError:
            pass
    out.append(raw)
    return out


def _coerce(raw: str, annotation: Any) -> Any:
    """First reading of `raw` that the field type accepts strictly; else the raw string."""
    adapter = TypeAdapter(annotation)
    for cand in _candidates(raw):
        try:
            return adapter.validate_python(cand, strict=True)
        except ValidationError:
            continue
    return raw


def config_dir() -> Path:
    from platformdirs import user_config_dir

    return Path(os.environ.get("VA_CONFIG_DIR") or user_config_dir(APP_NAME))


def data_dir() -> Path:
    from platformdirs import user_data_dir

    return Path(os.environ.get("VA_DATA_DIR") or user_data_dir(APP_NAME))


def default_config_path() -> Path:
    return config_dir() / "config.toml"


def skills_dir() -> Path:
    return config_dir() / "skills"
