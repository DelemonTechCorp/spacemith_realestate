import json
import time
from datetime import date
from django.conf import settings
from openai import OpenAI, RateLimitError, NotFoundError

_client = None

def _get_client():
    global _client
    if not settings.GROQ_API_KEY:
        raise RuntimeError(
            "GROQ_API_KEY is missing. Add it to your local .env to generate blogs."
        )
    if _client is None:
        _client = OpenAI(
            api_key=settings.GROQ_API_KEY,
            base_url="https://api.groq.com/openai/v1"
        )
    return _client


_exhausted = {}      # model -> date its daily quota ran out

# tokens used, reset by daily_generate before each blog (shown in the log)
USAGE = {"calls": 0, "tokens": 0, "by_model": {}}


def reset_usage():
    USAGE.update(calls=0, tokens=0, by_model={})


def _count(model, r):
    tokens = getattr(getattr(r, "usage", None), "total_tokens", 0) or 0
    USAGE["calls"] += 1
    USAGE["tokens"] += tokens
    USAGE["by_model"][model] = USAGE["by_model"].get(model, 0) + tokens


def _retry_after(err, default):
    try:
        return min(float(err.response.headers.get("retry-after")) + 1, 65)
    except (AttributeError, TypeError, ValueError):
        return default


class DailyLimitReached(RuntimeError):
    """The model's free daily quota is used up; try again later."""


def chat(prompt, system="You are an expert SEO content writer.",
         model=None, json_mode=False, temperature=0.7, max_tokens=1500,
         fallback=True):
    models = [model or settings.GROQ_WRITER_MODEL,
              settings.GROQ_WRITER_MODEL, settings.GROQ_FAST_MODEL]
    if not fallback:                # only the model asked for, never a smaller one
        models = [model or settings.GROQ_WRITER_MODEL]
    today = date.today()
    models = [m for m in dict.fromkeys(models) if _exhausted.get(m) != today]
    if not models:
        raise DailyLimitReached("Groq daily token limit reached; the topic will "
                                "be written on a later run.")
    api_client = _get_client()
    last = None
    for m in models:
        for attempt in range(6):
            try:
                kw = {"response_format": {"type": "json_object"}} if json_mode else {}
                r = api_client.chat.completions.create(
                    model=m, temperature=temperature,
                    max_tokens=max_tokens + 1500,          # room for reasoning
                    extra_body={"reasoning_effort": "low"},
                    messages=[{"role": "system", "content": system},
                              {"role": "user", "content": prompt}],
                    **kw)
                _count(m, r)
                text = (r.choices[0].message.content or "").strip()
                if not text:
                    raise RuntimeError("empty response")
                return text
            except NotFoundError as e:
                last = RuntimeError(f"Model '{m}' not available: {e}")
                break
            except RateLimitError as e:
                if "per day" in str(e):
                    # daily quota (TPD/RPD) won't come back for hours: switch
                    # model now instead of retrying, and skip it for the rest of today
                    _exhausted[m] = today
                    last = DailyLimitReached(f"Groq daily limit reached for '{m}'.")
                    break
                # per-minute limit (8,000 tokens/min on free tier): wait as told
                last = e
                time.sleep(_retry_after(e, default=10 * (attempt + 1)))
            except Exception as e:
                last = RuntimeError(f"Model '{m}' failed: {e}")
                time.sleep(2 ** attempt)
    raise last


def chat_json(prompt, **kw):
    kw.setdefault("model", settings.GROQ_FAST_MODEL)
    kw.setdefault("temperature", 0.4)
    return parse_json(chat(prompt, json_mode=True, **kw))

def parse_json(text):
    """JSON from a reply that may wrap it in prose or ``` fences."""
    text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
    try:
        return json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise
        return json.loads(text[start:end + 1])


def chat_search(prompt, max_tokens=2500):
    """One call to a GPT-OSS model with Groq's built-in browser search tool,
    so the model reads current Google results before answering."""
    # the small model by default: web search reads many pages (many tokens) and
    # the small model has its own free daily limit, so the big one is kept for writing
    model = getattr(settings, "GROQ_SEARCH_MODEL", settings.GROQ_FAST_MODEL)
    api_client = _get_client()
    last = None
    for attempt in range(4):
        try:
            r = api_client.chat.completions.create(
                model=model, temperature=0.3, max_tokens=max_tokens + 1500,
                messages=[{"role": "system",
                           "content": "You are an SEO research analyst for a Dubai "
                                      "real estate company. Use the browser search "
                                      "tool to look at current results."},
                          {"role": "user", "content": prompt}],
                # passed raw so any openai SDK version accepts Groq's tool type
                extra_body={"tools": [{"type": "browser_search"}],
                            "tool_choice": "required",
                            "reasoning_effort": "medium"})
            _count(model, r)
            text = (r.choices[0].message.content or "").strip()
            if text:
                return text
            last = RuntimeError("empty response")
        except RateLimitError as e:
            if "per day" in str(e):
                raise RuntimeError(f"Groq daily limit reached for '{model}'.")
            last = e
            time.sleep(_retry_after(e, default=15 * (attempt + 1)))
        except Exception as e:
            last = e
            time.sleep(2 ** attempt)
    raise RuntimeError(f"Web research failed: {last}")