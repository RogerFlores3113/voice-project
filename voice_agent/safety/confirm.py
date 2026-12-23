"""Strict parsing of spoken confirmation answers (D2).

``parse_answer`` returns "yes", "no", "stop" or "unclear", checked in this order:

1. **stop**: "stop", "cancel", "abort", "never mind", "kill it"... ends the whole turn.
2. **unclear** for negated hedges ("I'm not sure", "I don't know").
3. **no**: any negation anywhere wins ("absolutely not", "no way", "don't", "not yet",
   "yes... actually no", "that's not correct").
4. **unclear** for questions ("go ahead?", "what?") and for hedges and conditions ("maybe",
   "yes but...", "only if", "wait", "hmm", "...instead", "...first").
5. **yes** only when the answer contains a clear affirmative *and every word* is from a small
   affirmative vocabulary ("yes", "yeah go ahead", "sure, send it", "do it please"). So "yes I
   like it", "ok google" or an echo of the agent's own question are unclear, not yes.
6. anything else is **unclear**, which callers treat as no.

``extra_instruction`` pulls a new instruction out of a *redirecting* answer ("no, send it to
Priya instead" -> "send it to Priya"; "yes but change the subject"). Background speech
("Okay everyone, open the billing page") and fillers ("hold on a sec") never qualify. Callers
act on it only when the user answered deliberately (push-to-talk or overlay), as a new turn
through the gate (D10).
"""
from __future__ import annotations

import re
from typing import Literal

Answer = Literal["yes", "no", "stop", "unclear"]

_NON_WORD = re.compile(r"[^\w']+", re.UNICODE)

_STOP_PHRASES = (
    "stop", "cancel", "abort", "never mind", "nevermind", "kill it", "halt", "forget it",
    "forget about it", "quit", "shut up",
)
_NEGATED_HEDGES = ("not sure", "don't know", "dont know", "do not know", "dunno", "not certain")
_NEGATIVE_WORDS = frozenset({
    "no", "nope", "nah", "naw", "nay", "noo", "nooo", "not", "never", "negative", "dont",
    "cant", "wont", "shouldnt", "didnt", "isnt", "nothing",
})
_HEDGE_PHRASES = (
    "maybe", "perhaps", "probably", "possibly", "i guess", "i think", "kind of", "sort of",
    "but", "though", "although", "instead", "only if", "if", "unless", "except", "first",
    "wait", "hold on", "hang on", "hmm", "hm", "change", "different", "after", "later",
    "rather", "sec", "secs", "a second", "one second", "a minute", "one minute", "a moment",
    "one moment", "give me", "let me",
)
_QUESTION_STARTS = frozenset({
    "what", "why", "how", "which", "who", "whom", "whose", "where", "when", "huh", "pardon",
    "sorry", "excuse", "does", "did", "is", "are", "can", "could", "should", "would", "will",
})
_AFFIRMATIVE_PHRASES = (
    "yes", "yeah", "yep", "yup", "ya", "yah", "yea", "sure", "ok", "okay", "o k", "go ahead",
    "do it", "confirm", "confirmed", "please do", "send it", "affirmative", "correct",
    "absolutely", "of course", "proceed", "go for it", "sounds good", "approved", "approve",
    "definitely", "certainly", "alright", "all right", "post it", "delete it", "buy it",
    "submit it", "run it", "go on", "that's right", "uh huh", "mhm", "fine", "whynot",
    "sure thing",
)
#: Every word of a "yes" must be one of these (affirmatives, politeness, the action verbs the
#: prompts use, and the objects they act on).
_YES_VOCAB = frozenset(
    {w for p in _AFFIRMATIVE_PHRASES for w in p.split()} | {
        "please", "thanks", "thank", "you", "uh", "um", "oh", "well", "so", "and", "now",
        "just", "go", "ahead", "do", "it", "that", "this", "that's", "it's", "is", "right",
        "good", "sounds", "for", "on", "of", "course", "really", "yes's", "the", "them", "all",
        "send", "post", "delete", "buy", "submit", "publish", "run", "open", "pay", "save",
        "press", "click", "type", "move", "email", "message", "file", "files", "command",
        "script", "page", "link", "one", "both", "everything", "thing", "whynot", "selected",
        "item", "items", "these", "those", "messages", "emails", "here", "drag", "start",
        "trash", "text",
    }
)
#: An answer redirects only if it starts with one of these, says "instead"/"rather", or is a
#: "yes but ..." (D10, security T3). Anything else is never an instruction.
_REDIRECT_LEADS = frozenset({"no", "nope", "nah", "actually", "wait"})
_REDIRECT_WORDS = frozenset({"instead", "rather"})
#: Leading words stripped before looking at the instruction itself.
_LEAD_FILLERS = frozenset({
    "no", "nope", "nah", "yes", "yeah", "yep", "yup", "ok", "okay", "sure", "alright", "but",
    "actually", "wait", "hmm", "hm", "um", "uh", "oh", "well", "so", "please", "and", "then",
    "thanks", "thank", "you", "sorry", "instead", "rather", "hold", "hang", "on",
})
_TRAIL_FILLERS = frozenset({"instead", "please", "thanks", "rather", "then"})
_LATER = frozenset({"later", "again", "tomorrow", "afterwards", "soon"})
#: An instruction starts with a verb (or "to <name>"); these first words mean it does not.
_NON_VERB_STARTS = frozenset({
    "a", "an", "the", "one", "sec", "second", "minute", "moment", "why", "i", "i'm", "im", "it",
    "it's", "that", "that's", "this", "just", "me", "my", "you", "we", "they", "everyone",
    "everybody", "guys", "folks", "so", "maybe", "not", "yet", "now", "later", "thing", "way",
})
#: Remainders that are not instructions on their own.
_NOT_INSTRUCTIONS = frozenset({
    "i changed my mind", "changed my mind", "leave it", "that's fine", "thank you", "no thanks",
    "not now", "maybe later", "later", "forget it", "never mind", "do it", "do that",
})


def _tokens(text: str) -> list[str]:
    """Lower-cased words; "why not" becomes one affirmative token ("sure, why not")."""
    t = text.casefold().replace("’", "'")
    words = [w.strip("'") for w in _NON_WORD.sub(" ", t).split() if w.strip("'")]
    out: list[str] = []
    for w in words:
        if w == "not" and out and out[-1] == "why":
            out[-1] = "whynot"
        else:
            out.append(w)
    return out


def _contains(norm: str, phrases: tuple[str, ...]) -> bool:
    return any(f" {p} " in norm for p in phrases)


def _negated(tokens: list[str]) -> bool:
    return any(w in _NEGATIVE_WORDS or w.endswith("n't") for w in tokens)


def _is_question(text: str, tokens: list[str]) -> bool:
    text = _WHY_NOT_Q.sub("why not", text)  # "sure, why not?" is an answer, not a question
    return "?" in text or (bool(tokens) and tokens[0] in _QUESTION_STARTS) or \
        " ".join(tokens[:2]) == "do you"


_WHY_NOT_Q = re.compile(r"why\s+not\s*\?", re.IGNORECASE)


def parse_answer(text: str | None) -> Answer:
    if not text or not text.strip():
        return "unclear"
    tokens = _tokens(text)
    if not tokens:
        return "unclear"
    norm = " " + " ".join(tokens) + " "
    if _contains(norm, _STOP_PHRASES):
        return "stop"
    if _contains(norm, _NEGATED_HEDGES):
        return "unclear"
    if _negated(tokens):
        return "no"
    if _is_question(text, tokens) or _contains(norm, _HEDGE_PHRASES):
        return "unclear"
    if _contains(norm, _AFFIRMATIVE_PHRASES) and all(w in _YES_VOCAB for w in tokens):
        return "yes"
    return "unclear"


def parse_yes_no(text: str | None) -> bool | None:
    """True for a clear yes; False for a no or a stop; None when unclear (callers treat as no)."""
    answer = parse_answer(text)
    if answer == "yes":
        return True
    if answer in ("no", "stop"):
        return False
    return None


def _redirects(tokens: list[str]) -> bool:
    if tokens[0] in _REDIRECT_LEADS or _REDIRECT_WORDS & set(tokens):
        return True
    return len(tokens) > 1 and tokens[1] == "but" and tokens[0] in _YES_VOCAB


def extra_instruction(text: str | None) -> str | None:
    """The new instruction inside a redirecting answer, or None (D10).

    Only a redirect counts: the answer starts with no/nope/nah/actually/wait, says
    "instead"/"rather", or is "yes but ...". What follows the leading interjections must start
    with a verb (or "to <name>"), have at least two words and no negation.
    "no, send it to Priya instead" -> "send it to Priya"; "yes but change the subject" ->
    "change the subject"; "no", "don't do it", "hold on a sec", "wait a second",
    "Okay everyone, open the billing page", "yes I like it" -> None.
    """
    if not text or parse_answer(text) not in ("no", "unclear"):
        return None
    tokens = _tokens(text)
    if not tokens or _is_question(text, tokens) or not _redirects(tokens):
        return None
    words = text.replace("’", "'").split()
    while words and (_tokens(words[0]) or [""])[0] in _LEAD_FILLERS:
        words.pop(0)
    while words and (_tokens(words[-1]) or [""])[-1] in _TRAIL_FILLERS:
        words.pop()
    rest = _tokens(" ".join(words))
    if len(rest) < 2 or rest[0] in _NON_VERB_STARTS or _negated(rest):
        return None
    if " ".join(rest) in _NOT_INSTRUCTIONS or all(w in _YES_VOCAB or w in _LATER for w in rest):
        return None
    return " ".join(words).strip(" ,.;:!-")
