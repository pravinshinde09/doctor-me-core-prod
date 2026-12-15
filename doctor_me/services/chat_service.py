"""Health-assistant chat: trims the conversation, adds the user's health log
(when they consented and asked for it) and gets the AI reply."""
import logging

from doctor_me import config
from doctor_me.integrations.llm_client import chat_with_llm, stream_chat_with_llm
from doctor_me.services import chat_context

logger = logging.getLogger(__name__)

CHAT_MAX_MESSAGE_CHARS = 2000
CHAT_MAX_HISTORY = 10  # earlier turns sent as context, newest kept
CHAT_MAX_HISTORY_CHARS = 6000
LANGUAGES = ("en", "hi")


def chat_history(raw):
    """Valid earlier turns from the request ({"role", "content"}), newest last."""
    if not isinstance(raw, list):
        return []
    turns = []
    for item in raw:
        if (isinstance(item, dict) and item.get("role") in ("user", "assistant")
                and isinstance(item.get("content"), str) and item["content"].strip()):
            turns.append({"role": item["role"],
                          "content": item["content"].strip()[:CHAT_MAX_MESSAGE_CHARS]})
    recent = turns[-CHAT_MAX_HISTORY:]
    selected = []
    total_chars = 0
    for turn in reversed(recent):
        size = len(turn["content"])
        if total_chars + size > CHAT_MAX_HISTORY_CHARS:
            break
        selected.append(turn)
        total_chars += size
    return list(reversed(selected))


def health_context(uid, wanted):
    """The user's minimised health log (AI consent required), or None.
    Never fails the chat: without it the assistant gives general answers."""
    if not wanted:
        return None
    try:
        return chat_context.build_for_user(uid)
    except Exception:
        logger.warning("chat: health context unavailable", exc_info=config.DEBUG)
        return None


_BUILD = object()


def reply(uid, message, history=None, language="en", personalize=True, context=_BUILD):
    """Returns (reply_text, personalized). Raises LLMError when the AI is unavailable.
    `context`: a health context already built with health_context() (e.g. while the
    rate limit was checked); by default it is built here, honouring `personalize`."""
    language, messages, context = _prepare(uid, message, history, language, personalize, context)
    text = chat_with_llm(messages, language=language, health_context=context)
    return text, context is not None


def stream_reply(uid, message, history=None, language="en", personalize=True, context=_BUILD):
    """Like reply(), but returns (pieces, personalized): an iterator of the reply's
    text pieces as the AI writes them. Raises LLMError when the AI refuses the
    request; the iterator raises LLMError when the reply fails part-way."""
    language, messages, context = _prepare(uid, message, history, language, personalize, context)
    pieces = stream_chat_with_llm(messages, language=language, health_context=context)
    return pieces, context is not None


def _prepare(uid, message, history, language, personalize, context):
    language = language if language in LANGUAGES else "en"
    messages = chat_history(history) + [
        {"role": "user", "content": message.strip()[:CHAT_MAX_MESSAGE_CHARS]}]
    if context is _BUILD:
        context = health_context(uid, personalize)
    return language, messages, context
