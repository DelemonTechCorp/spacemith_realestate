"""Company-standard blog writer (the senior's writer.py), used as is, with four
Spacesmith additions marked "SPACESMITH":
  1. Dubai facts and the correct buying process in the rules
  2. no invented project / tower names in the rules
  3. the title must contain the main keyword (otherwise the keyword is the title)
  4. the duplicate title/URL check lives in daily_generate and duplicates.py
HTML cleaning uses nh3 (already used by the blogs app) instead of bleach: same
effect, strips any tag that is not allowed.
"""
import html as htmllib
import re
from concurrent.futures import ThreadPoolExecutor

import nh3

from .keywords import BANNED          # one shared list of India-specific terms
from django.conf import settings

from .llm import chat as _chat, chat_json

FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


def chat(prompt, **kw):
    """LLM text with any ```html fences removed (they would show up as text)."""
    return FENCE.sub("", _chat(prompt, **kw).strip())


ALLOWED = {"h2", "h3", "p", "ul", "ol", "li", "strong", "em", "a", "table",
           "thead", "tbody", "tr", "th", "td", "blockquote"}

RULES = ("Output clean HTML only (p, ul, li, strong, h3, table allowed). "
         "No <h1>, no markdown, no keyword stuffing. Do not invent statistics, "
         "dates or quotes. "
         "Tone: professional, authoritative and clear, like an industry expert "
         "advising clients. Use well-structured paragraphs, concrete examples and "
         "actionable guidance. No slang, no hype, no exclamation marks, no filler. "
         "Audience: readers in the UAE. Match them to the topic (business owners "
         "and managers for software topics; buyers, renters and investors for "
         "property topics). Do not add a real estate angle to other topics. "
         "NO PRICING: never state prices, costs, fees, rents, salaries, budgets, "
         "price ranges or any money amounts (no AED, dirhams, $ or other currency "
         "figures). Discuss value, factors and quality instead of numbers. "
         "Never mention India, Indian cities or states, rupees, "
         "lakhs/crores, GST or Indian regulations. If you are unsure of a UAE "
         "rule or figure, describe it in general terms instead of guessing.")

# SPACESMITH additions 1 and 2 (facts the model got wrong in testing)
SPACESMITH_RULES = (
    " NO INVENTED NAMES: never name a specific project, tower, building or "
    "launch (no 'Top 5 projects' lists); name only established communities such "
    "as Dubai Marina, Palm Jumeirah, Downtown Dubai, Business Bay, Dubai Hills "
    "Estate, Dubai Creek Harbour, Emaar Beachfront, Dubai Harbour, JBR. "
    "DUBAI FACTS: Downtown Dubai is built around Burj Lake, the Dubai Fountain "
    "and Burj Park, next to Business Bay, and is NOT on Dubai Creek; Dubai Creek "
    "Harbour is a separate community; Business Bay lies on the Dubai Water "
    "Canal; Dubai Marina, JBR, Palm Jumeirah, Dubai Harbour and Bluewaters are "
    "on the coast. Main communities are freehold for foreign buyers. "
    "Always write 'Arabian Gulf', never 'Persian Gulf'. Mention the Dubai Water "
    "Canal only for Business Bay or Downtown Dubai, and green building ratings "
    "(Dubai's system is Al Sa'fat) only when the topic is about sustainability. "
    "NEVER INVENT ORGANISATIONS: no residents' associations, clubs, councils, "
    "programmes or events unless they are well known and real. ""NO SPECIFIC FACILITY NAMES OR NUMBERS: do not name individual schools, "
    "hospitals, clinics, metro stations, roads or buildings, and do not give "
    "sizes, areas, counts or distances (hectares, golf holes, minutes), unless "
    "you are certain they are correct; otherwise describe them in general terms "
    "(for example 'several international schools nearby'). Never contradict "
    "yourself. "
    "Never claim a community has schools, "
    "hospitals, metro stations or views unless certain, and never give floor "
    "numbers or compass directions for views. "
    "BUYING PROCESS (describe it only in a section about buying): ready/resale: "
    "agree terms, sign the MOU (RERA Form F) and pay the security deposit, the "
    "developer issues a No Objection Certificate, the transfer is completed at a "
    "DLD Trustee office and the DLD issues the new title deed. Off-plan: reserve "
    "the unit, sign the Sale and Purchase Agreement with the developer, the sale "
    "is registered in Oqood, payments go into the escrow account, and the title "
    "deed is issued after handover. A tenancy contract and Ejari are only for "
    "renting, never for buying.")

MARKET = "Target market: UAE only (Dubai, Abu Dhabi, Sharjah, etc.). No pricing."

TRIES = 3
# SPACESMITH (marketing): the whole article, FAQs included, is 1,200-1,500 words
MIN_WORDS = 1200
MAX_WORDS = 1500
TARGET_WORDS = 1320                    # aim low in the range: the model overshoots
SECTIONS = 6                           # H2 sections (besides conclusion and FAQ)
INTRO_W, CONCL_W, FAQ_W = 120, 110, 50
EXCERPT_MAX = 250

# money amounts the article must not contain ("AED 5,000", "50k dirhams", "$200")
PRICING = re.compile(
    r"\b(?:AED|Dhs?|USD)\s?\d[\d,.]*\s?[kKmM]?\b"
    r"|\b\d[\d,.]*\s?[kKmM]?\s?(?:AED|dirhams?|Dhs?)\b"
    r"|\$\s?\d", re.I)


def _words(html):
    return len(re.sub(r"<[^>]+>", " ", html).split())


def _check(text, where):
    m = BANNED.search(text)
    if m:
        raise ValueError(f"India-specific content in {where}: '{m.group(0)}'")


# ---------------------------------------------------------------- helpers used
# by the admin and the command (not part of the company prompt)
_HYPHENS = str.maketrans({"\u2010": "-", "\u2011": "-", "\u00ad": ""})


def count_words(html):
    return _words(html)


def find_pricing(text):
    m = PRICING.search(text or "")
    return m.group(0).strip() if m else None


def parse_supporting(text):
    """'kw1, kw2; kw3' -> ['kw1', 'kw2', 'kw3'] (order kept, no repeats)."""
    out = []
    for k in re.split(r"[,;\n]", text or ""):
        k = re.sub(r"\s+", " ", k).strip()
        if k and k.lower() not in [x.lower() for x in out]:
            out.append(k)
    return out


def _norm(text):
    t = htmllib.unescape(re.sub(r"<[^>]+>", " ", text or "")).translate(_HYPHENS)
    return re.sub(r"\s+", " ", t).strip().lower()


def contains(text, phrase):
    return bool(_norm(phrase)) and _norm(phrase) in _norm(text)


def _cap(text):
    return text[:1].upper() + text[1:] if text else text


# ---------------------------------------------------------------- plan
def _plan_once(topic, data):
    p = chat_json(f"""
Main keyword: {topic}
{MARKET}
Google autocomplete suggestions, most to least popular: {data['candidates']}
Google Trends top related queries: {data['trends_top']}
Google Trends rising queries: {data['trends_rising']}

Plan a professional blog article of {MIN_WORDS}-{MAX_WORDS} words in total (FAQs included) built
around the main keyword "{topic}". The main keyword is fixed: use it exactly as
written as the primary_keyword, and include it naturally in the title, the
meta_title, the meta_description and at least two of the H2 headings.
Choose secondary keywords from the suggestions and queries above that people most
likely search (prefer higher-ranked suggestions, rising queries and clear intent).
If the lists are empty, choose closely related keywords yourself.
Do NOT plan any section, heading or FAQ about prices, costs, fees or budgets.
Return JSON with exactly these keys:
{{"title": "professional SEO title under 60 chars containing the main keyword",
  "meta_title": "max 60 chars, contains the main keyword",
  "meta_description": "max 155 chars, includes the main keyword",
  "primary_keyword": "{topic}",
  "secondary_keywords": ["5-8 related keywords"],
  "intent": "informational or commercial",
  "excerpt": "1-2 sentence summary for the blog list, 140-250 characters, contains the main keyword",
  "outline": ["exactly {SECTIONS} H2 headings in a logical order, without Introduction/Conclusion/FAQ"],
  "faqs": ["4 questions people ask about this topic, none about price or cost"]}}
""")
    # the model sometimes drops a key; fall back instead of failing the topic
    p["title"] = str(p.get("title") or topic).strip()
    p["primary_keyword"] = topic.strip()        # the topic IS the main keyword
    p["outline"] = [str(h) for h in (p.get("outline") or [])][:SECTIONS]
    p["secondary_keywords"] = [str(k) for k in (p.get("secondary_keywords") or [])][:8]
    p["faqs"] = [str(q) for q in (p.get("faqs") or [])][:4]
    p["meta_title"] = str(p.get("meta_title") or p["title"])[:68]
    p["meta_description"] = str(p.get("meta_description") or "")[:168]
    if not p["outline"]:
        raise ValueError("LLM returned no outline")

    p["excerpt"] = re.sub(r"\s+", " ", str(p.get("excerpt") or "")).strip()

    # SPACESMITH addition 3: the title must contain the exact main keyword
    if not contains(p["title"], topic):
        p["title"] = _cap(topic.strip())
    return p


def _all_fields(p):
    return "\n".join([p["title"], p["meta_title"], p["meta_description"],
                      p["primary_keyword"], *p["secondary_keywords"],
                      *p["outline"], *p["faqs"]])


def plan(topic, data):
    _check(topic, "the topic title (edit it in Topics)")
    for _ in range(TRIES):
        p = _plan_once(topic, data)
        if not BANNED.search(_all_fields(p)):
            return p
    _check(_all_fields(p), "the article plan")


# ---------------------------------------------------------------- write
def _big(prompt, **kw):
    """Same as the company script: written by GROQ_WRITER_MODEL (big); if its
    daily limit is used up, llm.chat switches to GROQ_FAST_MODEL (small). If
    both are used up, the topic is postponed to the next run."""
    return chat(prompt, **kw)


def _part(base, headings, section_words, target, intro=False, ending=None):
    """One LLM call that writes several consecutive sections of the article."""
    lo, hi = int(target * 0.88), int(target * 1.12)
    steps = []
    if intro:
        steps.append(f"A {INTRO_W}-word introduction (2 short <p> paragraphs, no "
                     "heading) that uses the primary keyword in its first sentence "
                     "and states what the reader will learn.")
    if not ending:                      # SPACESMITH: no summary in the first half
        steps.append("Do NOT write any conclusion, summary or 'In conclusion' "
                     "paragraph in this part; the article continues after it.")
    for h in headings:
        # SPACESMITH (marketing): every section uses H3 subheadings
        steps.append(f"<h2>{h}</h2> followed by about {section_words} words, "
                     "organised under 1-2 <h3> subheadings, each followed by short "
                     "<p> paragraphs or a short <ul> list.")
    if ending:
        steps += ending
    numbered = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
    prompt = (base + f"Write ONLY these parts of the article, in this order, "
                     f"using each <h2> heading exactly as given. This part must be "
                     f"between {lo} and {hi} words in total (aim for {target}); "
                     f"keep to the word count for every step:\n" + numbered)
    best, length_retried = None, False
    for _ in range(TRIES):
        text = _big(prompt, max_tokens=3000)
        n = _words(text)
        bad_market, bad_price = BANNED.search(text), PRICING.search(text)
        if not bad_market and not bad_price:
            if lo <= n <= hi:
                return text
            if best is None or abs(n - target) < abs(_words(best) - target):
                best = text
            if length_retried:              # one length retry only (saves tokens)
                return best
            length_retried = True
            how = "shorter" if n > hi else "longer"
            prompt += (f"\nYour last draft was {n} words. Make it {how}: between "
                       f"{lo} and {hi} words, keeping every heading.")
        if bad_market:
            prompt += ("\nYour last draft referred to a market outside the UAE. "
                       "Write about UAE readers, places and laws only.")
        if bad_price:
            prompt += ("\nYour last draft contained a price or money amount "
                       f"('{bad_price.group(0)}'). Remove all pricing and costs.")
    if best is not None:
        return best                     # clean; write() fits the total length
    _check(text, "the article body")
    raise ValueError(f"Pricing in the article body: '{bad_price.group(0)}'")


# ---------------------------------------------------------------- SPACESMITH:
# bring the total into MIN_WORDS..MAX_WORDS by resizing whole sections
_SPLIT = re.compile(r"(<h2>.*?</h2>)", re.S)


def _headings(html):
    return re.findall(r"<h[23]>.*?</h[23]>", html, re.S)


def _fit_length(html, keyword):
    for _ in range(2):
        n = _words(html)
        if MIN_WORDS <= n <= MAX_WORDS:
            return html
        parts = _SPLIT.split(html)               # [intro, h2, body, h2, body, ...]
        # only the main H2 sections: never the intro, the conclusion or the
        # FAQs (resizing those made the intro and conclusion long and repetitive)
        bodies = [i for i in range(2, len(parts), 2)
                  if not re.search(r"Frequently Asked|Conclusion", parts[i - 1])]
        if not bodies:
            return html
        sizes = {i: _words(parts[i]) for i in bodies}
        diff = TARGET_WORDS - n                  # >0 expand, <0 shorten
        chosen = sorted(bodies, key=sizes.get, reverse=diff < 0)[:4]
        for i in chosen:
            goal = max(60, int(sizes[i] + diff / len(chosen)))
            body = parts[i]
            new = chat(
                f"{RULES}{SPACESMITH_RULES}\nRewrite the HTML section below to about "
                f"{goal} words (it has {sizes[i]}). Keep its facts, its tags, every "
                f"<h3> subheading and the phrase \"{keyword}\" if it appears. Do not "
                f"add headings or new topics, and end with a complete sentence. "
                f"Return HTML only.\n\n{body}",
                model=settings.GROQ_FAST_MODEL, max_tokens=1200)   # small model
            new = nh3.clean(new.translate(_HYPHENS), tags=ALLOWED,
                            attributes={"a": {"href"}})
            if (new and _headings(new) == _headings(body) and _words(new) > 30
                    and not PRICING.search(new) and not BANNED.search(new)):
                parts[i] = new
        html = "".join(parts)
    return html


def _make_excerpt(p, html):
    """The plan's excerpt, or the first sentences of the introduction."""
    ex = p.get("excerpt", "")
    if not (80 <= len(ex) <= 300):
        intro = re.sub(r"<[^>]+>", " ", _SPLIT.split(html)[0])
        intro = htmllib.unescape(re.sub(r"\s+", " ", intro)).strip()
        ex = ""
        for sentence in re.split(r"(?<=[.!?])\s+", intro):
            if len(ex) + len(sentence) > EXCERPT_MAX:
                break
            ex = f"{ex} {sentence}".strip()
        ex = ex or intro[:EXCERPT_MAX].rsplit(" ", 1)[0]
    return ex[:300]


def write(topic, p):
    kws = ", ".join(p["secondary_keywords"])
    base = (f'Article title: {p["title"]}\n'
            f'Main keyword (primary): {p["primary_keyword"]}\n'
            f'Secondary keywords: {kws}\n{RULES}{SPACESMITH_RULES} '
            f'Use the main keyword naturally (about once every 150-200 words) and '
            f'work the secondary keywords in where they fit. '
            f'You may use <h2> for the given headings.\n')

    # SPACESMITH: size every part so the whole article, FAQs included, lands
    # near TARGET_WORDS. Headings count as words too: each section has an H2
    # (~6 words) and ~2 H3 (~5 words each); the end has 2 H2 and the questions.
    n_faq = len(p["faqs"])
    n_sec = max(len(p["outline"]), 1)
    sec_heads = 6 + 2 * 5
    end_heads = 2 * 3 + 10 * n_faq
    section_w = max(90, (TARGET_WORDS - INTRO_W - CONCL_W - FAQ_W * n_faq
                         - end_heads - sec_heads * n_sec) // n_sec)

    half = (len(p["outline"]) + 1) // 2
    first_h, second_h = p["outline"][:half], p["outline"][half:]
    faq_steps = "".join(f' <h3>{q}</h3> with a {FAQ_W}-word <p> answer;'
                        for q in p["faqs"])
    ending = [f"<h2>Conclusion</h2> followed by a {CONCL_W}-word professional "
              "conclusion that mentions the main keyword once and ends with a "
              "clear next step for the reader."]
    if p["faqs"]:
        ending.append("<h2>Frequently Asked Questions</h2> then, for each question:"
                      + faq_steps)

    target1 = INTRO_W + (section_w + sec_heads) * len(first_h)
    target2 = ((section_w + sec_heads) * len(second_h) + CONCL_W
               + FAQ_W * n_faq + end_heads)

    # two independent halves, written at the same time (Groq limits are per minute;
    # llm.chat waits out any 429)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(_part, base, first_h, section_w, target1, intro=True)
        second = pool.submit(_part, base, second_h, section_w, target2, ending=ending)
        parts = [first.result(), second.result()]

    html = nh3.clean("\n".join(parts).translate(_HYPHENS), tags=ALLOWED,
                     attributes={"a": {"href"}})
    html = _fit_length(html, p["primary_keyword"])
    _check(html, "the article body")          # final safety net
    _check(_all_fields(p), "the title, meta or keywords")
    m = PRICING.search(html)
    if m:
        raise ValueError(f"Pricing in the article body: '{m.group(0)}'")
    n = _words(html)
    length_note = ("" if MIN_WORDS <= n <= MAX_WORDS else
                   f"Word count {n} is outside {MIN_WORDS}-{MAX_WORDS}; trim or "
                   "extend a section while reviewing.")
    h3 = len(re.findall(r"<h3>", html.split("Frequently Asked Questions")[0]))
    meta = {"meta_title": p["meta_title"], "meta_description": p["meta_description"],
            "excerpt": _make_excerpt(p, html), "words": n, "subheadings": h3,
            "length_note": length_note}
    return html, meta