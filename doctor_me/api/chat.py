"""/chat and /chat/stream – the health assistant."""
import json
import logging
from concurrent.futures import ThreadPoolExecutor

from flask import Blueprint, Response, g, jsonify, request, stream_with_context

from doctor_me import config
from doctor_me.core.auth import require_auth
from doctor_me.core.rate_limiter import enforce as enforce_rate_limit
from doctor_me.integrations.llm_client import LLMError
from doctor_me.services import chat_service

logger = logging.getLogger(__name__)
chat_bp = Blueprint("chat", __name__)

AI_UNAVAILABLE = "AI service unavailable"


def _start_chat():
    """Validate the body, then build the health context while the rate limit is
    checked. Returns (error_response, data, context); error_response is None when valid."""
    data = request.get_json(silent=True)
    user_message = data.get("message") if isinstance(data, dict) else None
    if not isinstance(user_message, str) or not user_message.strip():
        return (jsonify({"error": "message is required"}), 400), None, None

    # The health context (several Firestore reads) is built while the rate limit
    # (a Firestore transaction) is checked, instead of after it. The rate limit
    # stays in this thread: it reads the app config. No AI call happens until it passes.
    pool = ThreadPoolExecutor(max_workers=1)
    context = pool.submit(chat_service.health_context, g.uid, data.get("personalize") is not False)
    pool.shutdown(wait=False)
    enforce_rate_limit(g.uid, "chat", config.AI_RATE_LIMIT_CHAT,
                       config.AI_RATE_LIMIT_WINDOW_SECONDS)
    return None, data, context.result()


# Body: {"message": str, "history"?: [{"role","content"}], "language"?: "en"|"hi",
#        "personalize"?: bool (default true)}
# Reply: {"reply": str, "personalized": bool}; personalized = the user's health log was used.
@chat_bp.route("/chat", methods=["POST"])
@require_auth
def chat():
    error, data, context = _start_chat()
    if error:
        return error
    try:
        reply, personalized = chat_service.reply(
            g.uid, data["message"], history=data.get("history"), language=data.get("language"),
            context=context)
        return jsonify({"reply": reply, "personalized": personalized})
    except LLMError as e:
        # Reason code only (e.g. http_429, timeout, empty_reply); never the message.
        logger.warning("chat: AI unavailable (%s)", e)
        return jsonify({"error": AI_UNAVAILABLE}), 503
    except Exception:
        logger.exception("chat failed")
        return jsonify({"error": "Internal server error"}), 500


def _event(name, payload):
    return f"event: {name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


# Same body as /chat. The reply arrives as it is written (text/event-stream):
#   event: delta  data: {"text": str}             pieces of the reply, in order
#   event: done   data: {"personalized": bool}    the reply is complete
#   event: error  data: {"error": str}            the reply failed part-way: discard it
# Problems found before the reply starts (auth, body, rate limit, AI refused the
# request) are ordinary JSON error responses with the same status codes as /chat.
@chat_bp.route("/chat/stream", methods=["POST"])
@require_auth
def chat_stream():
    error, data, context = _start_chat()
    if error:
        return error
    try:
        pieces, personalized = chat_service.stream_reply(
            g.uid, data["message"], history=data.get("history"), language=data.get("language"),
            context=context)
    except LLMError as e:
        logger.warning("chat stream: AI unavailable (%s)", e)
        return jsonify({"error": AI_UNAVAILABLE}), 503
    except Exception:
        logger.exception("chat stream failed")
        return jsonify({"error": "Internal server error"}), 500

    def events():
        try:
            for piece in pieces:
                yield _event("delta", {"text": piece})
            yield _event("done", {"personalized": personalized})
        except LLMError as e:
            logger.warning("chat stream: AI failed part-way (%s)", e)
            yield _event("error", {"error": AI_UNAVAILABLE})
        except Exception:
            logger.exception("chat stream failed part-way")
            yield _event("error", {"error": "Internal server error"})

    return Response(stream_with_context(events()), mimetype="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",   # proxies must pass each piece on at once
    })
