"""Prompts and checks for one article: plan -> write -> sanitize -> fit length.

House rules for Spacesmith:
  * ~1500 words per article (TARGET_WORDS), accepted between MIN_WORDS and MAX_WORDS
  * NO pricing: no AED / $ amounts, no price per sq ft, no rents, no yield or
    ROI percentages, no fee amounts. Prices change and the AI invents them.
  * UAE market only (no India-specific content).
"""
import html as htmllib
import re
from concurrent.futures import ThreadPoolExecutor

import nh3

from .keywords import BANNED          # one shared list of India-specific terms
from .llm import chat as _chat, chat_json

FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


def chat(prompt, **kw):
    """LLM text with any ```html fences removed (they would show up as text)."""
    return FENCE.sub("", _chat(prompt, **kw).strip())


# ---------------------------------------------------------------- length
TARGET_WORDS = 1500
MIN_WORDS = 1400
MAX_WORDS = 1650
INTRO_WORDS = 150
CONCLUSION_WORDS = 130
FAQ_ANSWER_WORDS = 55

# ---------------------------------------------------------------- pricing
# Figures that count as pricing in the article body.
PRICE = re.compile(
    r"""
      \b(?:aed|dhs?|dirhams?|usd|us\$)\s?\d                  # AED 1.2m, Dhs 900
    | \d[\d,.]*\s?(?:k|m|mn|million|billion|bn)?\s?
        (?:aed|dhs?|dirhams?)\b                               # 1.2 million AED
    | [$€£₹]\s?\d                                             # $500,000
    | \bper\s+(?:sq\.?\s?(?:ft|m)|square\s+(?:foot|feet|met(?:re|er)s?))\b
    | \d+(?:\.\d+)?\s?(?:%|per\s?cent)\s*(?:[a-z-]+\s+){0,2}?
        (?:yields?|roi|returns?|appreciation|price|discount|commission|fees?)
    | \b(?:yields?|roi|returns?|appreciation|discount|commission|fees?|down\s?payment)
        \b[^.<]{0,25}?\d+(?:\.\d+)?\s?(?:%|per\s?cent)
    """,
    re.I | re.X)

# Words that make a heading, FAQ or topic *about* pricing.
PRICE_TOPIC = re.compile(
    r"\b(?:prices?|pricing|priced|costs?|costing|cheap(?:est)?|expensive|"
    r"budget|how\s+much|aed|dirhams?|price\s+per|per\s+sq)\b", re.I)


# ---------------------------------------------------------------- rules
MARKET = ("Target market: UAE only (Dubai, Abu Dhabi, Sharjah and the other "
          "emirates). Publisher: Spacesmith Real Estate, a Dubai property "
          "advisory for buyers, tenants and investors.")

RULES = (
    "Output clean HTML only (p, ul, ol, li, strong, em, h3, table, blockquote "
    "allowed). No <h1>, no markdown, no keyword stuffing, no inline styles. "
    "Practical, human, advisory tone with concrete examples. "
    "Audience: property buyers, tenants and investors in the UAE. "
    "Use UAE laws, authorities and processes where relevant (DLD, RERA, "
    "Ejari, title deeds, Oqood, escrow, Golden Visa) and UAE locations. "
    "STRICT NO-PRICING RULE: never write any price, rent, sale value, price "
    "per square foot, service charge amount, fee amount, commission amount, "
    "rental yield percentage, ROI percentage or any AED/USD figure. Do not "
    "write price ranges either. If money matters to the point, say it in "
    "words only (for example 'service charges vary by building, so ask for "
    "the latest statement') and suggest checking current figures with a "
    "Spacesmith advisor. "
    "Do not invent statistics, dates, quotes, project names or launch details. "
    "If you are unsure of a UAE rule, describe it in general terms instead of "
    "guessing. Never mention India, Indian cities or states, rupees, "
    "lakhs/crores, GST or Indian regulations.")

ALLOWED_TAGS = {"h2", "h3", "p", "ul", "ol", "li", "strong", "em", "a", "table",
                "thead", "tbody", "tr", "th", "td", "blockquote", "br"}

TRIES = 3


def sanitize(html):
    return nh3.clean(html, tags=ALLOWED_TAGS, attributes={"a": {"href"}},
                     strip_comments=True).strip()


def count_words(html):
    text = htmllib.unescape(re.sub(r"<[^>]+>", " ", html))
    return len(re.findall(r"[\w'’-]+", text))


def find_pricing(text):
    m = PRICE.search(text)
    return m.group(0).strip() if m else None


def _problems(text):
    """Reasons a draft must be rewritten, as an instruction for the LLM."""
    out = []
    m = BANNED.search(text)
    if m:
        out.append(f"It referred to a market outside the UAE ('{m.group(0)}'). "
                   "Write about UAE buyers, places and laws only.")
    p = find_pricing(text)
    if p:
        out.append(f"It contained a pricing figure ('{p}'). Remove EVERY price, "
                   "AED/USD amount, price per sq ft, rent, fee amount and yield or "
                   "ROI percentage; describe money matters in words only.")
    return out


def _check(text, where):
    m = BANNED.search(text)
    if m:
        raise ValueError(f"India-specific content in {where}: '{m.group(0)}'")
    p = find_pricing(text)
    if p:
        raise ValueError(f"Pricing in {where}: '{p}'")


# ---------------------------------------------------------------- plan
def check_topic(topic):
    """Raise if a topic title can't be written under the house rules."""
    m = BANNED.search(topic)
    if m:
        raise ValueError(f"India-specific topic ('{m.group(0)}'). Edit it in Topics.")
    m = PRICE_TOPIC.search(topic) or PRICE.search(topic)
    if m:
        raise ValueError(f"Pricing topic ('{m.group(0)}'). Blog automation does not "
                         "write about prices: reword the topic or delete it.")


def _plan_once(topic, data, avoid_titles):
    avoid = ""
    if avoid_titles:
        avoid = ("These titles are already used on the site; the new title must be "
                 f"clearly different from all of them: {avoid_titles}\n")
    p = chat_json(f"""
Topic: {topic}
{MARKET}
Google autocomplete suggestions, most to least popular: {data['candidates']}
Google Trends top related queries: {data['trends_top']}
Google Trends rising queries: {data['trends_rising']}
{avoid}
Pick the keywords people most likely search. Prefer higher-ranked suggestions,
rising queries and clear intent. If the lists are empty, choose sensible
keywords for the topic yourself.
No pricing angle anywhere: no headings or FAQs about prices, costs, rents,
fees, yields, ROI or budgets, and no AED/USD figures.
Return JSON with exactly these keys:
{{"title": "SEO title under 60 chars",
  "meta_title": "max 60 chars",
  "meta_description": "max 155 chars, includes the primary keyword",
  "subtitle": "one sentence under 180 chars shown under the title",
  "primary_keyword": "...",
  "secondary_keywords": ["5-8 items"],
  "intent": "informational or commercial",
  "outline": ["exactly 7 H2 headings in order, without Introduction/Conclusion/FAQ"],
  "faqs": ["5 questions people ask about this topic"]}}
""")
    # the model sometimes drops a key; fall back instead of failing the topic
    p["title"] = str(p.get("title") or topic).strip()
    p["primary_keyword"] = str(p.get("primary_keyword") or topic).strip()
    p["subtitle"] = str(p.get("subtitle") or "").strip()[:200]
    p["outline"] = [str(h) for h in (p.get("outline") or [])][:8]
    p["secondary_keywords"] = [str(k) for k in (p.get("secondary_keywords") or [])][:8]
    p["faqs"] = [str(q) for q in (p.get("faqs") or [])][:5]
    p["meta_title"] = str(p.get("meta_title") or p["title"])[:70]
    p["meta_description"] = str(p.get("meta_description") or "")[:160]

    # drop any heading / FAQ / keyword that is about pricing
    p["outline"] = [h for h in p["outline"] if not PRICE_TOPIC.search(h)]
    p["faqs"] = [q for q in p["faqs"] if not PRICE_TOPIC.search(q)]
    p["secondary_keywords"] = [k for k in p["secondary_keywords"]
                               if not PRICE_TOPIC.search(k)]
    if len(p["outline"]) < 5:
        raise ValueError("LLM returned too few usable headings")
    return p


def _plan_fields(p):
    return "\n".join([p["title"], p["meta_title"], p["meta_description"],
                      p["subtitle"], p["primary_keyword"], *p["secondary_keywords"],
                      *p["outline"], *p["faqs"]])


def plan(topic, data, avoid_titles=()):
    check_topic(topic)
    last = None
    for _ in range(TRIES):
        try:
            p = _plan_once(topic, data, list(avoid_titles))
        except ValueError as e:
            last = e
            continue
        if not _problems(_plan_fields(p)):
            return p
        last = ValueError("plan kept including India-specific or pricing content")
    raise last


# ---------------------------------------------------------------- write
def _section_words(p):
    n = max(len(p["outline"]), 1)
    rest = (TARGET_WORDS - INTRO_WORDS - CONCLUSION_WORDS
            - len(p["faqs"]) * (FAQ_ANSWER_WORDS + 10))
    return max(120, rest // n)


def _part(base, headings, per_h2, intro=False, ending=None):
    """One LLM call that writes several consecutive sections of the article."""
    steps = []
    if intro:
        steps.append(f"A {INTRO_WORDS}-word introduction (2 <p> paragraphs, no "
                     "heading) that uses the primary keyword in its first sentence.")
    for h in headings:
        steps.append(f"<h2>{h}</h2> followed by about {per_h2} words (paragraphs, "
                     "and a list or <h3> sub-points where useful).")
    if ending:
        steps += ending
    numbered = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
    target = sum(int(n) for n in re.findall(r"(\d+)[- ]word", numbered)) \
        + per_h2 * len(headings)
    prompt = (base + "Write ONLY these parts of the article, in this order, "
                     "using each <h2> heading exactly as given:\n" + numbered +
              f"\nThis part should total roughly {target} words. Do not stop early.")
    text = ""
    for _ in range(TRIES):
        text = chat(prompt, max_tokens=2600)
        issues = _problems(text)
        if not issues:
            return text
        prompt += "\nYour last draft broke the rules. " + " ".join(issues)
    _check(text, "the article body")
    return text


def _fit_length(html, p):
    """Bring the article into MIN_WORDS..MAX_WORDS with a full rewrite if needed."""
    for _ in range(TRIES):
        n = count_words(html)
        if MIN_WORDS <= n <= MAX_WORDS:
            return html
        if n < MIN_WORDS:
            how = (f"It has {n} words: EXPAND it to about {TARGET_WORDS} words by "
                   "adding practical detail, examples and steps to the existing "
                   "sections (not filler, not new pricing).")
        else:
            how = (f"It has {n} words: SHORTEN it to about {TARGET_WORDS} words, "
                   "cutting repetition first.")
        candidate = sanitize(chat(
            f"{RULES}\nPrimary keyword: {p['primary_keyword']}\n"
            f"Rewrite the following HTML article. {how} Keep every <h2> and <h3> "
            "heading, the order of sections and the FAQ section. "
            f"Return HTML only.\n\n{html}",
            max_tokens=3400))
        if not _problems(candidate) and count_words(candidate) > 300:
            html = candidate
    n = count_words(html)
    # close enough is fine; far off means something went wrong
    if not (MIN_WORDS - 150 <= n <= MAX_WORDS + 200):
        raise ValueError(f"Article length {n} words is too far from {TARGET_WORDS}.")
    return html


def write(topic, p):
    kws = ", ".join(p["secondary_keywords"])
    base = (f'Article title: {p["title"]}\nPrimary keyword: {p["primary_keyword"]}\n'
            f'Secondary keywords: {kws}\n{MARKET}\n{RULES} You may use <h2> for the '
            f'given headings.\n')
    per_h2 = _section_words(p)

    half = (len(p["outline"]) + 1) // 2
    faq_steps = "".join(f" <h3>{q}</h3> with a {FAQ_ANSWER_WORDS}-word <p> answer;"
                        for q in p["faqs"])
    ending = [f"<h2>Conclusion</h2> followed by a {CONCLUSION_WORDS}-word conclusion "
              "that mentions the primary keyword once and invites readers to speak "
              "to a Spacesmith advisor for current figures."]
    if p["faqs"]:
        ending.append("<h2>Frequently Asked Questions</h2> then, for each question:"
                      + faq_steps)

    # two independent halves, written at the same time (Groq limits are per minute,
    # so two ~2.5k-token calls fit together; llm.chat waits out any 429)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(_part, base, p["outline"][:half], per_h2, intro=True)
        second = pool.submit(_part, base, p["outline"][half:], per_h2, ending=ending)
        parts = [first.result(), second.result()]

    html = sanitize("\n".join(parts))
    html = _fit_length(html, p)
    _check(html, "the article body")          # final safety net
    _check(_plan_fields(p), "the title, meta or keywords")
    meta = {"meta_title": p["meta_title"], "meta_description": p["meta_description"],
            "subtitle": p["subtitle"]}
    return html, meta
