"""Brain: asks the local model(s) for the next action. See DESIGN 3.3.

Per step the brain: notes whether the previous action changed the screen (fingerprints),
builds a prompt that fits the context window, sends the screenshot at the size the model really
sees (pixels mode), asks for one JSON action with thinking off and an output cap, and parses it
(one corrective retry). It never parses hidden reasoning as an answer.
"""
from __future__ import annotations

import io
import logging
import sys
import time
from collections.abc import Sequence

from voice_agent.brain.budget import fit, image_tokens, text_budget
from voice_agent.brain.grounding import (
    GroundingError,
    describe_target,
    ground,
    model_image_size,
    normalize_app_name,
)
from voice_agent.brain.ollama import (
    ChatReply,
    ModelMissing,
    OllamaClient,
    OllamaError,
    OllamaUnavailable,
    _same_model,
)
from voice_agent.brain.parse import ParseError, parse_decision
from voice_agent.brain.prompts import (
    ACTION_SCHEMA,
    CORRECTION_PROMPT,
    NO_PROGRESS_TEXT,
    RETYPE_TEXT,
    STUCK_TEXT,
    SYSTEM_PROMPT,
    StepNote,
    action_compact,
    action_schema,
    build_describe_messages,
    build_messages,
)
from voice_agent.config import Config, CoordMode, installed_presets
from voice_agent.models import (
    TERMINAL_KINDS,
    Action,
    Decision,
    Observation,
    StepRecord,
    Turn,
)

log = logging.getLogger("voice_agent.brain")

__all__ = [
    "ACTION_SCHEMA", "NO_PROGRESS_STOP_AT", "NO_PROGRESS_WARN_AT", "RETYPE_STOP_AT", "RETYPE_WARN_AT",
    "STUCK_STOP_AT", "STUCK_WARN_AT",
    "SYSTEM_PROMPT", "Brain", "GroundingError",
    "ModelMissing", "OllamaClient", "OllamaError", "OllamaUnavailable", "ParseError", "StepNote",
    "build_messages", "describe_target", "ground", "make_brain", "normalize_app_name", "parse_decision",
]

#: Same action on the same target with no screen change this many times: warn the model.
STUCK_WARN_AT = 3
#: ...and this many times: the agent should end the turn (see Brain.repeat_streak).
STUCK_STOP_AT = 5
#: Consecutive steps of any kind with no screen change (catches A/B/A/B loops): warn, then stop.
NO_PROGRESS_WARN_AT = 4
NO_PROGRESS_STOP_AT = 6
#: The same text typed this many times in a row (each time changes the screen, so the guards above
#: miss it; small models retype a finished request): warn, then stop.
RETYPE_WARN_AT = 2
RETYPE_STOP_AT = 4
#: Warn in the log when Ollama's prompt count gets this close to num_ctx.
CTX_WARN_MARGIN = 512
DESCRIBE_NUM_PREDICT = 320
#: Output cap for a model that reasons although `think` is off (a "thinking" build such as Ollama's
#: plain qwen3-vl:2b tag): its hidden reasoning must fit before the JSON answer.
THINKING_NUM_PREDICT = 2048


class StepTracker:
    """Remembers what each decided action targeted and whether the screen changed after it.

    The brain sees every observation, so it compares the fingerprint of the screen an action was
    chosen on with the next one (empty fingerprints mean "unknown"). Notes are matched to
    StepRecords by identity of the Action object, which the agent stores as is. (Matching equal
    actions instead would hand a repeated click the note of the earlier one.)
    """

    def __init__(self) -> None:
        self._notes: list[tuple[Action, StepNote]] = []
        self._pending: tuple[Action, str, str] | None = None

    def observe(self, obs: Observation) -> None:
        """Close the previous decision's note with the screen as it is now."""
        if self._pending is None:
            return
        action, before, target = self._pending
        changed = (before != obs.fingerprint) if before and obs.fingerprint else None
        self._notes.append((action, StepNote(target=target, screen_changed=changed)))
        self._pending = None

    def decided(self, action: Action, obs: Observation, target: str) -> None:
        self._pending = (action, obs.fingerprint, target)

    def note_for(self, step: StepRecord) -> StepNote | None:
        for action, note in reversed(self._notes):
            if action is step.action:
                return note
        return None

    def prune(self, turns: Sequence[Turn]) -> None:
        """Forget notes for actions that are no longer in any of `turns`."""
        live = {id(s.action) for t in turns for s in t.steps}
        self._notes = [(a, n) for a, n in self._notes if id(a) in live]


def _resize_png(png: bytes, size: tuple[int, int]) -> bytes:
    from PIL import Image

    img = Image.open(io.BytesIO(png))
    img.load()
    if img.size == size:
        return png
    img = img.convert("RGB").resize(size, Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=3)
    return buf.getvalue()


class Brain:
    def __init__(self, cfg: Config, client: OllamaClient, platform: str | None = None) -> None:
        self.cfg = cfg
        self.client = client
        self.platform = platform or sys.platform
        self.last_raw: str = ""            # last raw model output (debug / overlay)
        self.last_description: str = ""    # two-model mode: last screen description
        #: Metrics of the last decide(): model, model_ms, prompt_tokens, output_tokens,
        #: done_reason, describe_ms (two-model mode), total_ms.
        self.last_stats: dict = {}
        self.tracker = StepTracker()
        self._no_think: set[str] = set()   # models that rejected the `think` field
        self._thinks_anyway: set[str] = set()  # models that reasoned although think was off
        self._describe_key: tuple[str, str] | None = None

    @property
    def two_model(self) -> bool:
        return bool(self.cfg.ollama.planner_model)

    # ---- model calls ----------------------------------------------------------------
    def _limits(self, planner: bool) -> tuple[bool | str | None, int]:
        """(think, num_predict) for a planner call or a vision-model call."""
        o = self.cfg.ollama
        return (o.planner_think, o.planner_num_predict) if planner else (o.think, o.num_predict)

    async def _send(self, model: str, messages: list[dict], schema: dict | None, options: dict,
                    think: bool | str | None) -> ChatReply:
        kw = {"format_schema": schema, "options": options, "keep_alive": self.cfg.ollama.keep_alive,
              "think": think}
        full = getattr(self.client, "chat_full", None)
        if full is not None:
            return await full(model, messages, **kw)
        return ChatReply(content=await self.client.chat(model, messages, **kw))  # duck-typed clients

    async def _chat(self, model: str, messages: list[dict], schema: dict | None, *,
                    think: bool | str | None, num_predict: int) -> ChatReply:
        started = time.monotonic()
        o = self.cfg.ollama
        if model in self._thinks_anyway:
            num_predict = max(num_predict, THINKING_NUM_PREDICT)
        options = {"temperature": o.temperature, "num_ctx": o.num_ctx, "num_predict": num_predict}
        if o.num_gpu is not None:
            options["num_gpu"] = o.num_gpu
        if model in self._no_think:
            think = None
        try:
            reply = await self._send(model, messages, schema, options, think)
        except (ModelMissing, OllamaUnavailable):
            raise
        except OllamaError as e:
            if think is None or "think" not in str(e).lower():
                raise
            log.info("%s does not accept think=%r; sending it without from now on", model, think)
            self._no_think.add(model)
            reply = await self._send(model, messages, schema, options, None)
        self.last_raw = reply.content
        self._note_stats(model, reply, (time.monotonic() - started) * 1000)
        if think is False and reply.thinking.strip() and model not in self._thinks_anyway:
            self._thinks_anyway.add(model)
            log.warning("%s reasons even with think=false (a thinking build): its steps are slow and the "
                        "output cap is raised to %d for it. Use an instruct build instead, e.g. %s.",
                        model, THINKING_NUM_PREDICT, instruct_tag(model))
        return reply

    def _note_stats(self, model: str, reply: ChatReply, wall_ms: float) -> None:
        self.last_stats.update(model=model, model_ms=round(wall_ms), prompt_tokens=reply.prompt_tokens,
                               output_tokens=reply.output_tokens, done_reason=reply.done_reason)
        limit = self.cfg.ollama.num_ctx
        if reply.prompt_tokens is not None and reply.prompt_tokens >= limit - CTX_WARN_MARGIN:
            log.warning("prompt used %d of %d context tokens; the start of the prompt may be cut. "
                        "Raise ollama.num_ctx or lower screen.prompt_max_elements.",
                        reply.prompt_tokens, limit)

    @staticmethod
    def _parse(reply: ChatReply) -> Decision:
        if reply.done_reason == "length" and reply.thinking.strip():
            log.warning("the model used up num_predict while thinking; raise ollama.(planner_)num_predict "
                        "or turn thinking off")
            raise ParseError("you used up the output limit while thinking; give the JSON answer directly")
        if reply.done_reason == "length":
            raise ParseError("your reply was cut off at the length limit; keep the thought to one short sentence")
        if not reply.content.strip() and reply.thinking.strip():
            raise ParseError("you only wrote hidden reasoning and no JSON answer")
        return parse_decision(reply.content)

    async def _ask(self, model: str, messages: list[dict], schema: dict, *,
                   think: bool | str | None, num_predict: int) -> Decision:
        """One model step -> Decision. Retries once with a corrective message on ParseError."""
        reply = await self._chat(model, messages, schema, think=think, num_predict=num_predict)
        try:
            return self._parse(reply)
        except ParseError as e:
            log.info("unusable model reply (%s); retrying once", e)
            retry = messages + [
                {"role": "assistant", "content": reply.content[:2000]},
                {"role": "user", "content": CORRECTION_PROMPT.format(error=e)},
            ]
            return self._parse(await self._chat(model, retry, schema, think=think, num_predict=num_predict))

    # ---- prompt inputs ---------------------------------------------------------------
    def _model_png(self, obs: Observation, coord: CoordMode) -> bytes | None:
        """The screenshot as the model should get it: in pixels mode, resized to the grid the
        model's processor would resize it to, so its pixel coordinates match `ground()`."""
        png = obs.screenshot_png
        if not png or coord != "pixels":
            return png
        target = model_image_size(obs.image_size, coord)
        if target == tuple(obs.image_size):
            return png
        try:
            return _resize_png(png, target)
        except Exception as e:  # a broken or fake image: send it as is
            log.debug("could not resize screenshot to %s: %s", target, e)
            return png

    def repeat_streak(self, turn: Turn) -> int:
        """How many of the turn's latest steps did the same thing to the same target with no
        visible effect. A step's effect is known once the next decide() has seen the screen, so
        call this right after decide(): the agent should end the turn at STUCK_STOP_AT (the
        prompt already warned the model from STUCK_WARN_AT)."""
        streak, signature = 0, None
        for step in reversed(turn.steps):
            if step.action.kind in TERMINAL_KINDS or step.action.kind == "run_skill":
                break
            note = self.tracker.note_for(step)
            if note is None or note.screen_changed is not False:
                break
            sig = action_compact(step.action, note.target)
            if signature is not None and sig != signature:
                break
            signature = sig
            streak += 1
        return streak

    def no_progress_streak(self, turn: Turn) -> int:
        """How many of the turn's latest steps, of any kind, left the screen unchanged (catches a
        model alternating between dead ends). Like repeat_streak, call it right after decide()."""
        streak = 0
        for step in reversed(turn.steps):
            if step.action.kind in TERMINAL_KINDS or step.action.kind == "run_skill":
                break
            note = self.tracker.note_for(step)
            if note is None or note.screen_changed is not False:
                break
            streak += 1
        return streak

    def retype_streak(self, turn: Turn) -> int:
        """How many of the turn's latest steps typed the very same text."""
        streak, text = 0, None
        for step in reversed(turn.steps):
            a = step.action
            if a.kind != "type" or not (a.text or "").strip():
                break
            t = a.text.strip().casefold()
            if text is not None and t != text:
                break
            text = t
            streak += 1
        return streak

    def stop_reason(self, turn: Turn) -> str | None:
        """Why the agent should end the turn now (call right after decide()), or None. Covers both
        the identical-repeat guard and the no-progress guard."""
        if (n := self.repeat_streak(turn)) >= STUCK_STOP_AT:
            return f"the same step had no visible effect {n} times"
        if (n := self.no_progress_streak(turn)) >= NO_PROGRESS_STOP_AT:
            return f"the last {n} steps did not change the screen"
        if (n := self.retype_streak(turn)) >= RETYPE_STOP_AT:
            return f"the same text was typed {n} times in a row"
        return None

    def _stuck_warning(self, turn: Turn) -> str | None:
        if (n := self.repeat_streak(turn)) >= STUCK_WARN_AT:
            last = turn.steps[-1]
            note = self.tracker.note_for(last)
            return STUCK_TEXT.format(what=action_compact(last.action, note.target if note else ""), n=n)
        if (n := self.no_progress_streak(turn)) >= NO_PROGRESS_WARN_AT:
            return NO_PROGRESS_TEXT.format(n=n)
        if (n := self.retype_streak(turn)) >= RETYPE_WARN_AT:
            return RETYPE_TEXT.format(n=n)
        return None

    def _messages(self, obs: Observation, conversation: list[Turn], turn: Turn, coord: CoordMode,
                  skill_text: str | None, skill_names: Sequence[str], description: str | None,
                  has_image: bool, num_predict: int) -> list[dict]:
        """Prompt messages trimmed to fit num_ctx minus the image and the output reserve."""
        o, s = self.cfg.ollama, self.cfg.screen
        img = image_tokens(model_image_size(obs.image_size, coord), coord) if has_image else 0
        warning = self._stuck_warning(turn)

        def build(n_elements: int, n_history: int) -> list[dict]:
            return build_messages(
                obs, conversation, turn, coord, skill_text, platform=self.platform,
                max_elements=n_elements, history_turns=n_history, screen_description=description,
                has_image=has_image, skill_names=skill_names, note_for=self.tracker.note_for,
                warning=warning)

        return fit(build, min(s.prompt_max_elements, s.max_elements), self.cfg.agent.history_turns,
                   text_budget(o.num_ctx, num_predict, img))

    # ---- public API ------------------------------------------------------------------
    async def describe(self, obs: Observation, turn: Turn) -> str:
        """Two-model mode, step 1: the vision model writes a text description of the screen.
        Reused while the screen (fingerprint) and request are unchanged."""
        key = (obs.fingerprint, turn.user) if obs.fingerprint else None
        if key is not None and key == self._describe_key:
            return self.last_description
        coord = self.cfg.ollama.coord_mode()
        msgs = build_describe_messages(obs, turn, coord)
        png = self._model_png(obs, coord)
        if png:
            msgs[-1]["images"] = [png]
        started = time.monotonic()
        think, num_predict = self._limits(planner=False)
        reply = await self._chat(self.cfg.ollama.vision_model, msgs, None, think=think,
                                 num_predict=min(num_predict, DESCRIBE_NUM_PREDICT))
        self.last_stats["describe_ms"] = round((time.monotonic() - started) * 1000)
        self.last_description = reply.content.strip()
        self._describe_key = key
        return self.last_description

    async def decide(self, obs: Observation, conversation: list[Turn], turn: Turn,
                     skill_text: str | None = None, skill_names: Sequence[str] = ()) -> Decision:
        """One model step -> Decision. Retries once with a corrective message on ParseError."""
        started = time.monotonic()
        self.last_stats = {}
        coord = self.cfg.ollama.coord_mode()
        self.tracker.observe(obs)
        self.tracker.prune([*conversation, turn])
        description: str | None = None
        if self.two_model:
            description = await self.describe(obs, turn)
            model = self.cfg.ollama.planner_model or self.cfg.ollama.vision_model
            png = None
        else:
            model = self.cfg.ollama.vision_model
            png = self._model_png(obs, coord)
        think, num_predict = self._limits(planner=self.two_model)
        messages = self._messages(obs, conversation, turn, coord, skill_text, skill_names,
                                  description, has_image=png is not None, num_predict=num_predict)
        if png is not None:
            messages[-1]["images"] = [png]  # stays on the request message across a retry
        schema = action_schema([e.id for e in obs.elements], self.platform, has_skills=bool(skill_names))
        decision = await self._ask(model, messages, schema, think=think, num_predict=num_predict)
        self.tracker.decided(decision.action, obs, describe_target(decision.action, obs, coord))
        self.last_stats["total_ms"] = round((time.monotonic() - started) * 1000)
        return decision

    def _models(self) -> list[tuple[str, str]]:
        models = [("vision", self.cfg.ollama.vision_model)]
        if self.cfg.ollama.planner_model:
            models.append(("planner", self.cfg.ollama.planner_model))
        return models

    async def warmup(self, force: bool = False) -> bool:
        """Load the model(s) now so the first request doesn't pay for it (keeps them loaded for
        ollama.keep_alive). Returns False when ollama.warmup is off (unless forced) or the client
        can't preload. Raises OllamaError (OllamaUnavailable, ModelMissing) on failure."""
        load = getattr(self.client, "load", None)
        if not (force or self.cfg.ollama.warmup) or load is None:
            return False
        # Same num_ctx as real requests: a different one would make Ollama reload the model.
        options = {"num_ctx": self.cfg.ollama.num_ctx}
        if self.cfg.ollama.num_gpu is not None:
            options["num_gpu"] = self.cfg.ollama.num_gpu
        for _, model in self._models():
            await load(model, keep_alive=self.cfg.ollama.keep_alive, options=options)
        return True

    async def check_ready(self) -> list[str]:
        """Problems that would stop the first request, as plain sentences ([] = ready):
        Ollama down, a model not pulled (with the exact pull command and an installed alternative),
        or a vision model that can't read images."""
        try:
            installed = await self.client.list_models()
        except OllamaError as e:
            return [str(e)]
        problems: list[str] = []
        for role, name in self._models():
            if not any(_same_model(name, m) for m in installed):
                problems.append(self._missing_message(role, name, installed))
            elif role == "vision" and not await self._can_see(name):
                problems.append(f"{name} can't read images, so it can't be the vision model. "
                                "Pick a vision model such as qwen3-vl:8b.")
        return problems

    async def _can_see(self, model: str) -> bool:
        caps_fn = getattr(self.client, "capabilities", None)
        if caps_fn is None:
            return True
        try:
            caps = await caps_fn(model)
        except OllamaError:
            return True
        return caps is None or "vision" in caps

    @staticmethod
    def _missing_message(role: str, name: str, installed: Sequence[str]) -> str:
        msg = f"The {role} model {name} isn't installed. Run: ollama pull {name}"
        alternatives = [m for m in installed_presets(installed) if not _same_model(m, name)]
        if role == "vision" and alternatives:
            alt = alternatives[0]
            msg += (f" Or use {alt}, which you already have: set vision_model = \"{alt}\" under "
                    f"[ollama] in config.toml, or VA_OLLAMA__VISION_MODEL={alt}.")
        return msg


def instruct_tag(model: str) -> str:
    """The instruct build's tag for a model tag ("qwen3-vl:2b" -> "qwen3-vl:2b-instruct")."""
    name, _, tag = model.partition(":")
    tag = tag or "latest"
    if "instruct" in tag:
        return model
    return f"{name}:{tag.replace('-thinking', '')}-instruct"


def make_brain(cfg: Config, transport=None) -> Brain:
    """Build a Brain from config. Raises ValueError if the Ollama host would leave the machine."""
    cfg.check_privacy()
    client = OllamaClient(cfg.ollama.host, cfg.ollama.request_timeout_s,
                          allow_remote=cfg.privacy.allow_remote_ollama, transport=transport)
    return Brain(cfg, client)
