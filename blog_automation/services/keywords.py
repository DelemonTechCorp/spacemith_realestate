import logging
import re
from concurrent.futures import ThreadPoolExecutor

import requests

log = logging.getLogger(__name__)

STOP = set("""a an the and or of for to in on at by with from your you how what why
when which is are be do does can should best top guide tips ways things complete
ultimate step steps beginners beginner checklist explained 2024 2025 2026 2027""".split())

# India-specific searches must never reach the article planner
BANNED = re.compile(
    r"\b(kerala|keralites?|malayalis?|kochi|cochin|calicut|kozhikode|trivandrum|"
    r"thiruvananthapuram|thrissur|malappuram|kannur|mumbai|delhi|bangalore|"
    r"bengaluru|chennai|hyderabad|pune|india|indians?|nris?|inr|rupees?|"
    r"lakhs?|crores?|gst)\b|₹", re.I)


# Price-type searches are dropped too: Spacesmith blogs never quote prices
PRICEY = re.compile(r"\b(price|prices|pricing|cost|costs|cheap|cheapest|"
                    r"aed|dirhams?|per sq|sqft|how much|budget)\b", re.I)


def _uae_only(queries):
    return [q for q in queries
            if not BANNED.search(str(q)) and not PRICEY.search(str(q))]


def seeds(title):
    """Google returns no suggestions for a long sentence, so search short
    keyword phrases taken from the topic title (plus the title itself)."""
    core = [w for w in re.findall(r"[a-z0-9]+", title.lower()) if w not in STOP]
    out = [" ".join(core[:3]), " ".join(core[:2]), " ".join(core[-3:]),
           " ".join(core[:4]), title.lower()]
    return [s for s in dict.fromkeys(out) if s]


def _suggest(q):
    try:
        r = requests.get("https://suggestqueries.google.com/complete/search",
                         params={"client": "firefox", "q": q, "hl": "en", "gl": "ae"},
                         timeout=8)
        r.raise_for_status()
        return r.json()[1]
    except Exception as e:
        log.warning("Autocomplete failed for %r: %s", q, e)
        return []


def google_autocomplete(title):
    base = seeds(title)
    queries = base + [base[0] + s for s in (" how to", " best", " vs", " guide", " dubai", " uae")]
    scores = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for results in pool.map(_suggest, queries):
            for i, s in enumerate(_uae_only(results)):
                scores[s] = scores.get(s, 0) + (10 - i)
    return scores


def google_trends(seed):
    try:
        from pytrends.request import TrendReq
        q = (seeds(seed) or [seed])[0][:100]   # Trends needs a short phrase
        py = TrendReq(hl="en-AE", tz=-240, timeout=(5, 10))   # UAE is UTC+4
        py.build_payload([q], geo="AE", timeframe="today 3-m")
        rel = py.related_queries()[q]
        top = rel["top"]["query"].tolist() if rel["top"] is not None else []
        rising = rel["rising"]["query"].tolist() if rel["rising"] is not None else []
        return _uae_only(top)[:10], _uae_only(rising)[:10]
    except Exception as e:
        log.warning("Google Trends failed for %r: %s", seed, e)
        return [], []


def research(topic_title):
    auto = google_autocomplete(topic_title)
    top, rising = google_trends(topic_title)
    ranked = sorted(auto, key=auto.get, reverse=True)[:40]
    return {"candidates": ranked, "trends_top": top, "trends_rising": rising}