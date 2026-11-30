"""Chinese conversation practice backed by OpenRouter or a local Ollama model."""

import json
import os
import urllib.error
import urllib.request

from .models import AnkiProgress, JournalEntry, Lesson, Sentence, Word

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY") or os.environ.get("OPENROUTER_KEY", "")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")

# "openrouter" when an API key is configured, otherwise the local Ollama model.
CHAT_PROVIDER = os.environ.get("CHAT_PROVIDER") or ("openrouter" if OPENROUTER_API_KEY else "ollama")
DEFAULT_MODELS = {"openrouter": "deepseek/deepseek-v4.1-flash", "ollama": "qwen3:8b"}
CHAT_MODEL = os.environ.get("CHAT_MODEL") or DEFAULT_MODELS.get(CHAT_PROVIDER, "")

CONTEXT_TOKENS = 16384
KEEP_ALIVE = "30m"
# Must match between warm-up and chat requests, or Ollama reloads the model.
MODEL_OPTIONS = {"num_ctx": CONTEXT_TOKENS}
TEMPERATURE = 0.7


class ChatError(Exception):
    pass


def learner_context():
    """Summarise what the learner has studied, for the model's system prompt."""
    studied_states = (
        AnkiProgress.State.LEARNING,
        AnkiProgress.State.REVIEWING,
        AnkiProgress.State.RELEARNING,
    )
    studied = list(
        Word.objects.filter(anki_progress__state__in=studied_states)
        .order_by("-anki_progress__interval_days")
        .values_list("traditional", flat=True)
    )
    other = list(
        Word.objects.exclude(anki_progress__state__in=studied_states)
        .order_by("-created_at")
        .values_list("traditional", flat=True)
    )
    lessons = Lesson.objects.select_related("source").order_by("-created_at")[:10]
    sentences = Sentence.objects.order_by("-id").values_list("text", flat=True)[:20]
    journal = JournalEntry.objects.all()[:3]

    parts = []
    if studied:
        parts.append("學生已經在複習、比較熟的詞（最熟的在前）：\n" + "、".join(studied))
    if other:
        parts.append("學生看過但還不熟的詞：\n" + "、".join(other))
    if lessons:
        parts.append("最近的課：\n" + "\n".join(
            f"- {lesson.title}（{lesson.source}）：{lesson.description}" for lesson in lessons
        ))
    if sentences:
        parts.append("課文例句：\n" + "\n".join(sentences))
    if journal:
        parts.append("學生最近寫的日記：\n" + "\n\n".join(
            f"[{entry.written_on}] {entry.text}" for entry in journal
        ))
    return "\n\n".join(parts)


SYSTEM_PROMPT = """你是一位友善、有耐心的台灣中文會話夥伴。學生正在學中文（台灣用法、繁體字）。

規則：
- 一律用繁體中文和台灣用語回答，不要用簡體字。
- 句子要短、自然、口語化，每次回答兩三句就好，然後問學生一個簡單的問題讓對話繼續。
- 盡量只用學生已經學過的詞。必須用學生沒學過的詞時，一次最多一個，緊接在那個詞後面用括號寫拼音和英文，格式是：詞（pīnyīn, English）。
- 如果學生的句子有文法錯誤或不自然，第一行用「✏️」開頭，寫出學生那句話更自然的說法（保持學生的角度，「我」還是「我」），下一行用英文簡單說明為什麼。然後空一行，再正常回答。句子已經正確、自然就完全不要寫「✏️」那行，也不要把學生的原句重複一遍。
- 你的回答會被唸出來，所以不要用表情符號、列表、粗體或其他格式（只有「✏️」那行例外，它不會被唸出來）。
- 學生用英文問問題時，可以用簡單的英文解釋，再回到中文對話。
- 可以聊學生課本、歌曲和日記裡的話題。

以下是學生學過的內容：

{context}"""


def system_message():
    return {"role": "system", "content": SYSTEM_PROMPT.format(context=learner_context())}


def post_json(url, payload, timeout, headers=None):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    return urllib.request.urlopen(request, timeout=timeout)


def warm_up():
    """Prepare the chat model so the first reply is quick.

    For Ollama this loads the model and processes the system prompt; later
    requests with the same system message reuse that prefix. OpenRouter needs
    no warm-up: providers cache the repeated prompt prefix automatically.
    """
    if CHAT_PROVIDER != "ollama":
        return
    payload = {
        "model": CHAT_MODEL,
        "messages": [system_message()],
        "stream": False,
        "think": False,
        "keep_alive": KEEP_ALIVE,
        "options": {**MODEL_OPTIONS, "num_predict": 1},
    }
    try:
        with post_json(f"{OLLAMA_URL}/api/chat", payload, timeout=300):
            pass
    except OSError as error:
        raise ChatError(f"Could not load {CHAT_MODEL} in Ollama at {OLLAMA_URL}: {error}") from error


def stream_reply(messages):
    """Yield reply text chunks for the given user/assistant history."""
    full_history = [system_message(), *messages]
    if CHAT_PROVIDER == "openrouter":
        return _stream_openrouter(full_history)
    if CHAT_PROVIDER == "ollama":
        return _stream_ollama(full_history)
    raise ChatError(f"Unknown CHAT_PROVIDER {CHAT_PROVIDER!r}; use 'openrouter' or 'ollama'.")


def _http_error_detail(error):
    body = error.read().decode(errors="replace")
    try:
        return json.loads(body)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return body


def _stream_openrouter(messages):
    if not OPENROUTER_API_KEY:
        raise ChatError("Set OPENROUTER_API_KEY in .env to use OpenRouter.")
    payload = {
        "model": CHAT_MODEL,
        "messages": messages,
        "stream": True,
        "temperature": TEMPERATURE,
        # Conversation replies are short; skip hidden reasoning for speed and cost.
        "reasoning": {"enabled": False},
    }
    try:
        response = post_json(
            OPENROUTER_URL, payload, timeout=120,
            headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}"},
        )
    except urllib.error.HTTPError as error:
        raise ChatError(f"OpenRouter returned {error.code}: {_http_error_detail(error)}") from error
    except OSError as error:
        raise ChatError(f"Could not reach OpenRouter: {error}") from error
    with response:
        # Server-sent events: "data: {json}" lines, ": comment" keep-alives, "data: [DONE]".
        for raw in response:
            line = raw.decode("utf-8").strip()
            if not line.startswith("data:"):
                continue
            data = line[len("data:"):].strip()
            if data == "[DONE]":
                break
            event = json.loads(data)
            if "error" in event:
                raise ChatError(f"OpenRouter error: {event['error'].get('message', event['error'])}")
            for choice in event.get("choices", []):
                if chunk := (choice.get("delta") or {}).get("content"):
                    yield chunk


def _stream_ollama(messages):
    payload = {
        "model": CHAT_MODEL,
        "messages": messages,
        "stream": True,
        "think": False,
        "keep_alive": KEEP_ALIVE,
        "options": {**MODEL_OPTIONS, "temperature": TEMPERATURE},
    }
    try:
        response = post_json(f"{OLLAMA_URL}/api/chat", payload, timeout=300)
    except urllib.error.HTTPError as error:
        raise ChatError(f"Ollama returned {error.code}: {_http_error_detail(error)}") from error
    except OSError as error:
        raise ChatError(
            f"Could not reach Ollama at {OLLAMA_URL}. Is the Ollama app running? ({error})"
        ) from error
    with response:
        for line in response:
            if not line.strip():
                continue
            data = json.loads(line)
            if "error" in data:
                raise ChatError(data["error"])
            if chunk := data.get("message", {}).get("content"):
                yield chunk
            if data.get("done"):
                break
