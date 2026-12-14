import json
import time
from datetime import date
from django.conf import settings
from openai import OpenAI, RateLimitError, NotFoundError

client = OpenAI(api_key=settings.GROQ_API_KEY,
                base_url="https://api.groq.com/openai/v1")


_exhausted = {}      # model -> date its daily quota ran out


def _retry_after(err, default):
    try:
        return min(float(err.response.headers.get("retry-after")) + 1, 65)
    except (AttributeError, TypeError, ValueError):
        return default


def chat(prompt, system="You are an expert SEO content writer.",
         model=None, json_mode=False, temperature=0.7, max_tokens=1500):
    models = [model or settings.GROQ_WRITER_MODEL,
              settings.GROQ_WRITER_MODEL, settings.GROQ_FAST_MODEL]
    today = date.today()
    models = [m for m in dict.fromkeys(models) if _exhausted.get(m) != today]
    if not models:
        raise RuntimeError("Groq daily token limit reached for all models; "
                           "try again tomorrow or upgrade the Groq plan.")
    last = None
    for m in models:
        for attempt in range(6):
            try:
                kw = {"response_format": {"type": "json_object"}} if json_mode else {}
                r = client.chat.completions.create(
                    model=m, temperature=temperature,
                    max_tokens=max_tokens + 1500,          # room for reasoning
                    extra_body={"reasoning_effort": "low"},
                    messages=[{"role": "system", "content": system},
                              {"role": "user", "content": prompt}],
                    **kw)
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
                    last = RuntimeError(f"Groq daily limit reached for '{m}'.")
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
    text = chat(prompt, json_mode=True, **kw)
    text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
    return json.loads(text)