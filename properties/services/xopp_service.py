"""
properties/xopp_service.py — XOPP CRM partner API client for Spacesmith.

Every property, developer and area on the site comes from XOPP. Nothing is
stored in the local Property / DeveloperCompany / District tables any more.

    settings.XOPP_BASE_URL  e.g. "https://x-opperp.com/api/v1/partner"
    settings.XOPP_API_KEY   partner key, sent as X-API-Key

Caching
    * Whole catalogue: one cache key, 4 hours, plus a "stale" copy that never
      expires. If XOPP is down when the cache runs out, the site keeps serving
      the stale copy instead of going blank.
    * Detail + units: per property, fetched only when someone opens the page.

Use a shared cache (Redis, or FileBasedCache / DatabaseCache) in production.
The default LocMemCache is per gunicorn worker, so every worker would pull
the full catalogue from XOPP on its own.

Warm or refresh by hand (or from cron):
    python manage.py shell -c "from properties.services.xopp_service import refresh_all_properties; refresh_all_properties()"
"""

import calendar
import logging
import re
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from urllib.parse import urlsplit

import requests

from django.conf import settings
from django.core.cache import cache
from django.templatetags.static import static
from django.utils.html import strip_tags
from django.utils.text import slugify

logger = logging.getLogger(__name__)


# ============================================================
# XOPP CONFIGURATION
# ============================================================

XOPP_BASE_URL = settings.XOPP_BASE_URL.rstrip("/")
XOPP_PROPERTIES_URL = f"{XOPP_BASE_URL}/properties/"

_base = urlsplit(XOPP_BASE_URL)
XOPP_ORIGIN = f"{_base.scheme}://{_base.netloc}"   # for relative image paths

XOPP_PROPERTIES_CACHE_KEY = "spacesmith_xopp_all_properties"
XOPP_PROPERTIES_STALE_CACHE_KEY = "spacesmith_xopp_all_properties_stale"
XOPP_REFRESH_LOCK_KEY = "spacesmith_xopp_refreshing"
XOPP_REFRESH_LOCK_TIMEOUT = 60 * 10   # also the wait before retrying a failed refresh
XOPP_DEVELOPERS_CACHE_KEY = "spacesmith_xopp_all_developers"
XOPP_AREAS_CACHE_KEY = "spacesmith_xopp_all_areas"

# {property id: (min, max) or None}, filled by `manage.py fill_property_sizes`
XOPP_SIZES_CACHE_KEY = "spacesmith_xopp_unit_sizes"

XOPP_PROPERTIES_CACHE_TIMEOUT = 60 * 60 * 4
XOPP_PROPERTY_DETAIL_CACHE_TIMEOUT = 60 * 60 * 4
XOPP_PROPERTY_UNITS_CACHE_TIMEOUT = 60 * 60 * 4
XOPP_DEVELOPERS_CACHE_TIMEOUT = 60 * 60 * 4
XOPP_AREAS_CACHE_TIMEOUT = 60 * 60 * 4

# 100 per page triggers 502s on XOPP; 50 is safe
XOPP_PAGE_SIZE = 50
XOPP_TIMEOUT = 60

# Retry settings for the background-style catalogue pull
XOPP_MAX_RETRIES = 6
XOPP_RETRY_STATUS_CODES = (429, 500, 502, 503, 504)
XOPP_MAX_BACKOFF = 15  # seconds

# Detail / units calls happen while a visitor waits for the page, so they get
# a short leash: 2 tries, 15 s each, then the page renders from list data.
XOPP_PAGE_REQUEST_RETRIES = 2
XOPP_PAGE_REQUEST_TIMEOUT = 15

# Units of one property: 100 per page, a few pages at a time
XOPP_UNITS_PAGE_SIZE = 100
XOPP_UNITS_MAX_PAGES = 20
XOPP_UNITS_WORKERS = 4
XOPP_PARTIAL_CACHE_TIMEOUT = 60 * 5   # incomplete answers are retried soon


# ============================================================
# XOPP API ERROR
# ============================================================

class XOPPAPIError(Exception):
    pass


# ============================================================
# REQUEST WITH RETRY
# ============================================================

def xopp_get(requester, url, retries=XOPP_MAX_RETRIES, **kwargs):
    """
    GET with retry + exponential backoff (1s, 2s, 4s, 8s, 15s ...).

    `requester` can be `requests` or a `requests.Session`.
    429 / 5xx, timeouts and connection errors are retried.
    Other 4xx (404 etc.) are raised straight away; retrying won't help.
    """
    kwargs.setdefault("timeout", XOPP_TIMEOUT)
    last_error = None

    for attempt in range(retries):
        try:
            response = requester.get(url, **kwargs)

            if response.status_code in XOPP_RETRY_STATUS_CODES:
                last_error = XOPPAPIError(f"{response.status_code} for url: {response.url}")
            else:
                response.raise_for_status()
                return response

        except (requests.ConnectionError, requests.Timeout) as exc:
            last_error = exc

        except requests.HTTPError as exc:
            raise XOPPAPIError(f"XOPP API request failed: {exc}") from exc

        if attempt < retries - 1:
            time.sleep(min(2 ** attempt, XOPP_MAX_BACKOFF))

    raise XOPPAPIError(
        f"XOPP API request failed after {retries} attempts: {last_error}"
    ) from last_error


# ============================================================
# SMALL PARSERS
# ============================================================
# XOPP field names aren't fully documented, so the readers below accept the
# few spellings that show up across partner payloads. If a value comes out
# empty on the site, add XOPP's real key name to the matching tuple.

_EMPTY = (None, "", [], {})
MIN_SALE_PRICE = 10_000
MIN_UNIT_SQFT = 100       # XOPP has a few placeholders such as 1.0
_YEAR_RE = re.compile(r"(?:19|20)\d{2}")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


def _first(data, *keys):
    """First non-empty value among `keys`."""
    if not isinstance(data, dict):
        return None
    for key in keys:
        value = data.get(key)
        if value not in _EMPTY:
            return value
    return None


def _name(value):
    """XOPP sends some relations as a plain string, some as {"name": ...}."""
    if isinstance(value, dict):
        value = value.get("name") or value.get("title") or ""
    return str(value or "").strip()


def _to_float(value):
    if value in _EMPTY:
        return None
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _positive(value):
    number = _to_float(value)
    return number if number and number > 0 else None


def _price(value):
    """Sale price in AED. XOPP has a few typos like 420, which mean nothing: treat as unknown."""
    number = _positive(value)
    return number if number and number >= MIN_SALE_PRICE else None


def _sqft(value):
    number = _positive(value)
    return number if number and number >= MIN_UNIT_SQFT else None


def size_text(low, high):
    """'450 sqft', '450 - 1,200 sqft', 'Up to 1,200 sqft' or 'N/A'."""
    if low and high and round(low) != round(high):
        return f"{min(low, high):,.0f} - {max(low, high):,.0f} sqft"
    if low:
        return f"{low:,.0f} sqft"
    return f"Up to {high:,.0f} sqft" if high else "N/A"


def units_size_range(units):
    """(smallest, largest) unit size, or None when no unit has one."""
    sizes = [size for size in (_sqft(u.get("area")) for u in units or [] if isinstance(u, dict)) if size]
    return (min(sizes), max(sizes)) if sizes else None


def _year(value):
    match = _YEAR_RE.search(str(value or ""))
    return int(match.group(0)) if match else None


def _parse_date(value):
    if isinstance(value, (date, datetime)):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        pass
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


_QUARTER_RE = re.compile(r"^Q\s*([1-4])[\s\-/]*((?:19|20)\d{2})$", re.I)
_HANDOVER_FORMATS = ("%b-%y", "%b %y", "%B %Y", "%b %Y", "%b-%Y", "%d %b %Y", "%d %B %Y")


def parse_handover(value):
    """
    XOPP writes handover as 202906, "Q4 2028", "Sep-28", "2027", "Ready to move"...
    Returns (date or None, text to show). A bare year gives no date, because
    the month isn't known.
    """
    text = " ".join(str(value or "").replace("\ufffd", "\u2013").split())
    if not text:
        return None, ""

    if re.fullmatch(r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])", text):
        when = date(int(text[:4]), int(text[4:]), 1)
        return when, f"{calendar.month_abbr[when.month]} {when.year}"

    quarter = _QUARTER_RE.match(text)
    if quarter:
        number, year = int(quarter.group(1)), int(quarter.group(2))
        return date(year, number * 3, 1), f"Q{number} {year}"

    for fmt in _HANDOVER_FORMATS:
        try:
            when = datetime.strptime(text, fmt).date()
        except ValueError:
            continue
        return when, f"{calendar.month_abbr[when.month]} {when.year}"

    if re.fullmatch(r"\d{4}-\d{2}-\d{2}.*", text):
        when = _parse_date(text)
        if when:
            return when, f"{calendar.month_abbr[when.month]} {when.year}"

    return None, text


_DROP_BLOCKS_RE = re.compile(r"<(script|style|iframe)\b.*?</\1\s*>", re.I | re.S)
_DROP_ATTRS_RE = re.compile(r"\s(?:style|class|id|data-[\w-]+|on\w+)\s*=\s*(?:\"[^\"]*\"|'[^']*')", re.I)


def clean_description(text):
    """
    Descriptions are pasted from developers' sites with their inline styles,
    which clash with ours. Keep the markup, drop the styling and scripts.
    """
    text = str(text or "").strip()
    if not text:
        return ""
    if "<" not in text:
        return "".join(f"<p>{part.strip()}</p>" for part in re.split(r"\n\s*\n", text) if part.strip())
    return _DROP_ATTRS_RE.sub("", _DROP_BLOCKS_RE.sub("", text))


def _percent(value):
    return _positive(str(value if value is not None else "").replace("%", ""))


def build_payment_plans(prop):
    """
    XOPP payment plans -> [{"name", "values": [{"name", "percentage", "value"}]}].
    Uses the itemised installments when there are any, else the percentages,
    else the property's own percentages.
    """
    def steps_from(source):
        return [
            {"name": label, "percentage": _percent(source.get(key)), "value": ""}
            for key, label in (("down_payment_pct", "Down payment"),
                               ("during_construction_pct", "During construction"),
                               ("on_handover_pct", "On handover"),
                               ("post_handover_pct", "Post handover"))
            if _percent(source.get(key))
        ]

    plans = []
    for raw in prop.get("payment_plans_list") or []:
        if not isinstance(raw, dict):
            continue
        steps = [
            {"name": _name(i.get("name")) or _name(i.get("milestone")) or "Installment",
             "percentage": _percent(i.get("percent") or i.get("percentage")),
             "value": _name(i.get("milestone")) if _name(i.get("name")) else ""}
            for i in raw.get("installments") or [] if isinstance(i, dict)
        ]
        steps = [step for step in steps if step["percentage"]] or steps_from(raw)
        months = _positive(raw.get("post_handover_months"))
        for step in steps:
            if months and step["name"] == "Post handover":
                step["value"] = f"over {months:g} months"

        name = _name(raw.get("name"))
        plan = {"name": name or "Payment Plan", "values": steps,
                "description": "Post-handover payments available"
                               if raw.get("post_delivery_payment") else ""}
        if (steps or name) and plan not in plans:
            plans.append(plan)

    if not plans:
        steps = steps_from(prop)
        # "100% down" just means a cash sale, not a plan
        if steps and steps[0]["percentage"] < 100:
            plans.append({"name": "Payment Plan", "values": steps, "description": ""})
    return plans


def payment_summary(plans):
    """Short form of the first usable plan: "20/20/60" or "20% down payment"."""
    for plan in plans:
        steps = plan["values"]
        if len(steps) > 1 and round(sum(s["percentage"] for s in steps)) == 100:
            return "/".join(f"{s['percentage']:g}" for s in steps)
        if steps and steps[0]["name"] == "Down payment":
            return f"{steps[0]['percentage']:g}% down payment"
    return ""


def _media_url(value):
    if isinstance(value, dict):
        value = _first(value, "url", "image", "image_url", "file", "src", "path")
    url = str(value or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        return f"https:{url}"
    if url.startswith("/"):
        return f"{XOPP_ORIGIN}{url}"
    return url


def _split_list(value):
    if isinstance(value, (list, tuple)):
        return [_name(v) for v in value if _name(v)]
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def _bedroom_number(value):
    """'Studio' -> 0, '2 BR' -> 2, 3 -> 3, junk -> None."""
    text = str(value if value is not None else "").strip().lower()
    if not text:
        return None
    if "studio" in text:
        return 0.0
    match = _NUM_RE.search(text)
    return float(match.group(0)) if match else None


def _status_slug(name):
    """Map XOPP's status wording onto the site's two slugs."""
    slug = slugify(name)
    if not slug:
        return ""
    if "off" in slug and "plan" in slug:
        return "off-plan"
    if slug.startswith("ready") or "complete" in slug:
        return "ready"
    return slug


def _num(value):
    """Whole numbers as int (2.0 -> 2), everything else unchanged."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


# ============================================================
# TEMPLATE ADAPTERS
# ============================================================
# The templates were written against Django models: property.city.name,
# property.developer_company.logo.url, property.grouped_apartments.all ...
# These three classes let a plain XOPP dict answer the same lookups, so the
# templates keep working without a rewrite.

class ImageRef(str):
    """A URL string that also answers `.url`, like an ImageField."""

    @property
    def url(self):
        return str(self)


class RelatedList(list):
    """A list that answers `.all`, `.count`, `.exists`, `.first`, like a queryset."""

    def all(self):
        return self

    def count(self, *args):
        return list.count(self, *args) if args else len(self)

    def exists(self):
        return bool(self)

    def first(self):
        return self[0] if self else None

    def last(self):
        return self[-1] if self else None


class Obj(dict):
    """
    A dict with attribute access. A missing name reads as '' (the same thing
    a Django template shows for a missing model attribute), so a field XOPP
    doesn't send renders blank instead of raising.
    """

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self.get(name, "")

    def __setattr__(self, name, value):
        self[name] = value


def to_obj(value):
    if isinstance(value, dict) and not isinstance(value, Obj):
        return Obj({k: to_obj(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)) and not isinstance(value, RelatedList):
        return RelatedList(to_obj(v) for v in value)
    return value


def group_units(units, default_type="Residence"):
    """
    Collapse XOPP's individual units into one row per (unit type, bedrooms),
    shaped like the old GroupedApartment rows the templates loop over.
    """
    groups = {}

    for unit in units or []:
        if not isinstance(unit, dict):
            continue

        unit_type = _name(_first(unit, "unit_type", "apartment_type", "type",
                                 "property_type", "category")) or default_type
        beds_raw = _first(unit, "bedrooms", "no_of_bedrooms", "bedroom", "beds",
                          "bedroom_label")
        beds = _bedroom_number(beds_raw)
        price = _price(_first(unit, "price", "selling_price", "min_price", "price_from"))
        size = _positive(_first(unit, "area", "size", "area_sqft", "size_sqft",
                                "built_up_area", "min_size", "area_from"))
        status = str(_first(unit, "status", "availability", "unit_status") or "").lower()

        key = (unit_type.lower(), beds)
        row = groups.setdefault(key, {
            "apartment_type": unit_type,
            "unit_type": unit_type,
            "no_of_bedrooms": _num(beds) if beds is not None else None,
            "bedrooms": _num(beds) if beds is not None else None,
            "bedroom_label": ("Studio" if beds == 0 else
                              f"{_num(beds)} Bedroom" if beds is not None else
                              str(beds_raw or "")),
            "min_price": None, "max_price": None,
            "min_size": None, "max_size": None,
            "units_count": 0, "available_units": 0,
            "is_active": True,
        })

        row["units_count"] += 1
        if not status or status.startswith("avail"):
            row["available_units"] += 1
        if price is not None:
            row["min_price"] = price if row["min_price"] is None else min(row["min_price"], price)
            row["max_price"] = price if row["max_price"] is None else max(row["max_price"], price)
        if size is not None:
            row["min_size"] = size if row["min_size"] is None else min(row["min_size"], size)
            row["max_size"] = size if row["max_size"] is None else max(row["max_size"], size)

    for row in groups.values():
        # the names the templates use
        row["min_area"], row["max_area"] = (
            round(v) if v is not None else None for v in (row["min_size"], row["max_size"]))
        row["available_count"] = row["available_units"]
        row["unit_count"] = row["units_count"]

    return sorted(
        groups.values(),
        key=lambda r: (r["no_of_bedrooms"] if r["no_of_bedrooms"] is not None else 99,
                       r["min_price"] or 0),
    )


def unit_rows(units):
    """Individual units for the detail page: available first, then by price."""
    rows = []
    for unit in units or []:
        if not isinstance(unit, dict):
            continue
        beds = _bedroom_number(_first(unit, "bedroom_label", "bedrooms")
                               if _first(unit, "bedroom_label", "bedrooms") is not None
                               else unit.get("bedrooms"))
        size = _positive(unit.get("area"))
        status = str(unit.get("status") or "").strip()
        rows.append({
            "unit_no": str(unit.get("unit_no") or ""),
            "floor_no": str(unit.get("floor_no") or ""),
            "bedroom_label": ("Studio" if beds == 0 else f"{_num(beds)} BR" if beds is not None
                              else str(unit.get("bedroom_label") or "")),
            "bathrooms": _num(_positive(unit.get("bathrooms"))),
            "area": round(size) if size else None,
            "price": _price(unit.get("price")),
            "view": str(unit.get("view") or ""),
            "status": status.replace("_", " ").title(),
            "is_available": not status or status.lower().startswith("avail"),
            "floor_plan": _media_url(unit.get("floor_plan_image")),
            "image": _media_url(unit.get("unit_image")),
        })
    rows.sort(key=lambda u: (not u["is_available"], u["price"] is None, u["price"] or 0))
    return rows


def card_image(prop):
    """Cover, else the first gallery photo, else our "Photo coming soon" image."""
    return (prop.get("cover_image") or next(iter(prop.get("gallery") or []), "")
            or static("img/property-placeholder.svg"))


def wrap_property(prop, units=None):
    """Normalized XOPP property dict -> template-friendly object."""
    if prop is None:
        return None

    p = to_obj(dict(prop))
    gallery = prop.get("gallery") or []
    plan_data = build_payment_plans(prop)
    plans = to_obj(plan_data)
    amenities = prop.get("amenities_list") or []

    p.pk = p.id = prop.get("id")
    p.slug = prop.get("slug", "")
    p.title = prop.get("title") or ""
    p.description = prop.get("description") or ""
    p.address = p.address_text = prop.get("address_text") or ""
    p.meta_title = prop.get("meta_title") or ""
    p.meta_description = prop.get("meta_description") or ""
    p.get_absolute_url = f"/properties/{p.slug}/"
    p.view_count = 0
    p.is_active = True

    p.city = Obj(name=prop.get("city_name", ""), slug=prop.get("city_slug", ""))
    p.district = Obj(name=prop.get("district_name", ""), slug=prop.get("district_slug", ""),
                     city=p.city)
    p.developer_company = Obj(
        name=prop.get("developer_name", ""),
        slug=prop.get("developer_slug", ""),
        logo=ImageRef(prop.get("developer_logo", "")),
        description=prop.get("developer_description", ""),
        website=prop.get("developer_website", ""),
    )
    p.property_status = (Obj(name=prop.get("status_name", ""), slug=prop.get("status_slug", ""))
                         if prop.get("status_name") else None)
    sales_status = _name(_first(prop, "sales_status_name", "sales_status"))
    p.sales_status = Obj(name=sales_status, slug=slugify(sales_status)) if sales_status else None
    p.property_type = (Obj(name=prop.get("type_name", ""), slug=prop.get("type_slug", ""))
                       if prop.get("type_name") else None)

    p.cover_image = ImageRef(prop.get("cover_image", ""))
    p.card_image = ImageRef(card_image(prop))
    image_rows = RelatedList(
        Obj(image_url=ImageRef(url), image=ImageRef(url), url=url, order=i)
        for i, url in enumerate(gallery)
    )
    p.prefetched_images = image_rows
    p.images = image_rows

    p.grouped_apartments = RelatedList(
        Obj(g) for g in group_units(units, prop["type_name"]
                                    if len(prop.get("unit_types") or []) == 1 else "Residence"))
    p.unit_rows = RelatedList(Obj(u) for u in unit_rows(units))
    p.nearby_places = RelatedList(
        Obj(name=_name(place.get("name")), distance=_name(place.get("distance")))
        for place in prop.get("nearby_places") or []
        if isinstance(place, dict) and _name(place.get("name")))
    p.facilities = RelatedList(Obj(name=a, title=a) for a in amenities)
    p.amenities = p.facilities
    p.payment_plans = plans
    p.payment_summary = payment_summary(plan_data)

    p.compare_starting_price = prop.get("price_value")
    price_to = prop.get("price_to_value")
    p.price_max = price_to if price_to and price_to > (prop.get("price_value") or 0) else None
    p.compare_bedroom_options = _shown(prop.get("bedroom_display"))
    p.compare_unit_size_range = _shown(prop.get("area_display"))
    p.compare_default_payment_plan = plans.first()

    def whole(*keys):
        return int(_to_float(_first(prop, *keys)) or 0)

    p.residential_units = whole("residential_units", "total_units", "units_count")
    p.commercial_units = whole("commercial_units")
    p.available_units = whole("available_units_count")
    p.rental_guarantee = (_positive(prop.get("rental_guarantee_pct"))
                          if prop.get("has_rental_guarantee") else None)
    p.latitude = prop.get("lat")
    p.longitude = prop.get("lng")
    p.delivery_date, p.handover_display = parse_handover(prop.get("handover_raw"))
    p.handover_year = prop.get("handover_year")
    p.created_at = _parse_date(prop.get("created_sort"))
    return p


def _shown(text):
    """'N/A' is for display strings only; templates want nothing instead."""
    return "" if text in (None, "N/A") else text


def wrap_list(props):
    return [wrap_property(p) for p in props]


# ============================================================
# XOPP SERVICE
# ============================================================

class XOPPService:

    def __init__(self):
        self.api_key = getattr(settings, "XOPP_API_KEY", None)

        if not self.api_key:
            raise XOPPAPIError("XOPP_API_KEY is not configured.")

        self.headers = {
            "Accept": "application/json",
            "X-API-Key": self.api_key,
        }

    # ========================================================
    # CREATE PROPERTY SLUG  ->  district/city/title
    # ========================================================

    @staticmethod
    def create_slug(property_data):
        parts = [
            slugify(_name(property_data.get(key)))
            for key in ("district", "city", "title")
        ]
        return "/".join(part for part in parts if part)

    # ========================================================
    # NORMALIZE PROPERTY
    # ========================================================

    @classmethod
    def normalize_property(cls, property_data):

        if not isinstance(property_data, dict):
            return property_data

        prop = dict(property_data)

        # COVER IMAGE
        prop["cover_image"] = _media_url(prop.get("cover") or prop.get("cover_image"))

        # SLUG
        prop["slug"] = cls.create_slug(prop)

        # BEDROOMS (display)
        bedroom_labels = prop.get("bedroom_labels") or ""

        if bedroom_labels:
            labels = [label.strip() for label in str(bedroom_labels).split(",") if label.strip()]
            if len(labels) == 1:
                prop["bedroom_display"] = labels[0]
            elif labels:
                prop["bedroom_display"] = f"{labels[0]}–{labels[-1]} Beds"
            else:
                prop["bedroom_display"] = "N/A"
        else:
            bedroom_from = prop.get("bedrooms_from")
            bedroom_to = prop.get("bedrooms_to")
            try:
                if bedroom_from is not None and bedroom_to is not None:
                    start, end = float(bedroom_from), float(bedroom_to)
                    prop["bedroom_display"] = (f"{start:g} Beds" if start == end
                                               else f"{start:g}–{end:g} Beds")
                elif bedroom_from is not None:
                    prop["bedroom_display"] = f"{float(bedroom_from):g} Beds"
                else:
                    prop["bedroom_display"] = "N/A"
            except (ValueError, TypeError):
                prop["bedroom_display"] = "N/A"

        # AREA (display)
        prop["area_display"] = size_text(_sqft(prop.get("area_from")), _sqft(prop.get("area_to")))

        # PRICE (display)
        price = _price(prop.get("price_from"))
        prop["price_display"] = f"AED {price:,.0f}" if price else "Price on Request"

        # STATUS (display)
        prop["status_display"] = str(prop.get("property_status_name") or "").strip() or "Ready"

        cls._add_lookup_fields(prop)
        return prop

    @staticmethod
    def _add_lookup_fields(prop):
        """
        Flat, pre-computed fields the views filter and sort on, so a listing
        request is plain list work in Python with no parsing per request.
        """
        city = _name(prop.get("city"))
        district = _name(prop.get("district"))
        developer = _name(prop.get("developer_name") or prop.get("developer"))
        ptype = _name(prop.get("property_type") or prop.get("property_type_name"))
        status = str(prop.get("property_status_name") or "").strip()

        price = _price(prop.get("price_from"))
        price_to = _price(prop.get("price_to")) or price

        bedrooms = [
            b for b in (
                [_bedroom_number(prop.get("bedrooms_from")), _bedroom_number(prop.get("bedrooms_to"))]
                + [_bedroom_number(label) for label in str(prop.get("bedroom_labels") or "").split(",")]
            ) if b is not None
        ]

        lat = _to_float(_first(prop, "latitude", "lat"))
        lng = _to_float(_first(prop, "longitude", "lng", "long"))
        if lat is None or lng is None or (lat == 0 and lng == 0):
            lat = lng = None

        gallery, seen = [], set()
        raw_images = _first(prop, "images", "gallery", "photos", "property_images") or []
        for candidate in [prop.get("cover_image")] + [_media_url(i) for i in raw_images]:
            if candidate and candidate not in seen:
                seen.add(candidate)
                gallery.append(candidate)

        amenities = _split_list(_first(prop, "amenities", "facilities", "features"))
        plans = _first(prop, "payment_plans", "payment_plan")
        if isinstance(plans, dict):
            plans = [plans]
        if not isinstance(plans, list):
            plans = []

        handover_raw = _first(prop, "completion_date", "handover_date", "delivery_date",
                              "handover", "completion")
        description = str(_first(prop, "description", "about", "overview") or "")
        address = _name(_first(prop, "address", "address_text", "location"))

        # "Apartment, Duplex" is two types, and must match a filter on either
        unit_types = list(dict.fromkeys(_split_list(ptype)))
        handover_date, handover_display = parse_handover(handover_raw)

        prop.update({
            "title": str(prop.get("title") or "").strip(),
            "city_name": city, "city_slug": slugify(city),
            "district_name": district, "district_slug": slugify(district),
            "developer_name": developer, "developer_slug": slugify(developer),
            "developer_logo": _media_url(_first(prop, "developer_logo", "developer_logo_url")),
            "developer_description": str(prop.get("developer_description") or ""),
            "developer_website": str(prop.get("developer_website") or ""),
            "type_name": ptype, "type_slug": slugify(ptype),
            "status_name": status, "status_slug": _status_slug(status),
            "price_value": price, "price_to_value": price_to,
            "bedrooms_min": min(bedrooms) if bedrooms else None,
            "bedrooms_max": max(bedrooms) if bedrooms else None,
            "unit_types": unit_types,
            "type_slugs": [slugify(t) for t in unit_types],
            "handover_display": handover_display,
            "handover_raw": handover_raw,
            "handover_year": handover_date.year if handover_date else _year(handover_raw),
            "lat": lat, "lng": lng,
            "gallery": gallery,
            "amenities_list": amenities,
            "payment_plans_list": plans,
            "description": description,
            "address_text": address,
            "created_sort": str(_first(prop, "created_at", "created", "updated_at") or ""),
            "search_text": " ".join([
                str(prop.get("title") or ""), strip_tags(description), address,
                city, district, developer,
            ]).lower(),
        })

    # ========================================================
    # EXTRACT API RESULTS
    # ========================================================

    @staticmethod
    def extract_properties(data):

        if isinstance(data, list):
            return data

        if not isinstance(data, dict):
            return []

        for key in ("results", "properties", "units"):
            if isinstance(data.get(key), list):
                return data[key]

        nested = data.get("data")

        if isinstance(nested, list):
            return nested

        if isinstance(nested, dict):
            for key in ("results", "properties", "units"):
                if isinstance(nested.get(key), list):
                    return nested[key]

        return []

    # ========================================================
    # FETCH ALL PROPERTIES (every page)
    # ========================================================

    def fetch_all_properties(self):

        properties = []
        url = XOPP_PROPERTIES_URL
        params = {"page": 1, "page_size": XOPP_PAGE_SIZE}
        visited_urls = set()

        with requests.Session() as session:
            session.headers.update(self.headers)

            while url:
                if url in visited_urls:
                    break
                visited_urls.add(url)

                response = xopp_get(session, url, params=params, timeout=XOPP_TIMEOUT)

                try:
                    data = response.json()
                except ValueError as exc:
                    raise XOPPAPIError("Invalid JSON received from XOPP.") from exc

                results = self.extract_properties(data)
                if not results:
                    break

                for item in results:
                    if isinstance(item, dict):
                        properties.append(self.normalize_property(item))

                next_url = data.get("next") if isinstance(data, dict) else None
                if not next_url and isinstance(data, dict) and isinstance(data.get("data"), dict):
                    next_url = data["data"].get("next")

                url = next_url
                params = None   # "next" already carries page + page_size

        # DEDUPLICATE (by id, else slug)
        unique_properties = {}
        for prop in properties:
            if prop.get("id") is not None:
                unique_properties[str(prop["id"])] = prop
            elif prop.get("slug"):
                unique_properties[prop["slug"]] = prop

        try:
            directory = self.fetch_developer_directory()
        except XOPPAPIError as exc:
            logger.warning("XOPP developer directory failed: %s", exc)
            directory = {}
        return self.enrich(list(unique_properties.values()), directory)

    def fetch_developer_directory(self):
        """XOPP's /developers/ list as {slug: {"logo", "description", "website"}}."""
        url, params, directory = f"{XOPP_BASE_URL}/developers/", {"page_size": 100}, {}
        with requests.Session() as session:
            session.headers.update(self.headers)
            while url:
                response = xopp_get(session, url, params=params, timeout=XOPP_TIMEOUT)
                try:
                    data = response.json()
                except ValueError as exc:
                    raise XOPPAPIError("Invalid developers JSON.") from exc
                for dev in self.extract_properties(data):
                    details = {
                        "developer_logo": _media_url(dev.get("logo")),
                        "developer_description": strip_tags(str(dev.get("overview") or "")).strip(),
                        "developer_website": str(dev.get("website") or "").strip(),
                    }
                    for slug in {slugify(_name(dev.get("name"))), str(dev.get("slug") or "")}:
                        if slug:
                            directory.setdefault(slug, details)
                url = data.get("next") if isinstance(data, dict) else None
                params = None
        return directory

    @staticmethod
    def enrich(properties, directory):
        """
        Fill gaps that need the whole catalogue: developer logo / overview,
        and the city, which XOPP leaves blank on about half its rows. City is
        taken from other listings in the same district; Dubai Land Department
        rows ("dld-...") are in Dubai. Slugs are left alone so URLs don't move.
        """
        by_district = defaultdict(Counter)
        for prop in properties:
            if _name(prop.get("city")) and prop.get("district_slug"):
                by_district[prop["district_slug"]][_name(prop["city"])] += 1

        sizes = cache.get(XOPP_SIZES_CACHE_KEY) or {}

        for prop in properties:
            if prop.get("area_display") == "N/A" and sizes.get(prop.get("id")):
                prop["area_display"] = size_text(*sizes[prop["id"]])

            for key, value in directory.get(prop.get("developer_slug"), {}).items():
                if value and not prop.get(key):
                    prop[key] = value

            if not prop.get("city_name"):
                known = by_district.get(prop.get("district_slug"))
                city = known.most_common(1)[0][0] if known else (
                    "Dubai" if str(prop.get("external_id") or "").startswith("dld-") else "")
                if city:
                    prop["city_name"], prop["city_slug"] = city, slugify(city)
                    prop["search_text"] = f"{prop.get('search_text', '')} {city.lower()}"
        return properties

    # ========================================================
    # CACHE STORE (fresh + stale backup)
    # ========================================================

    @staticmethod
    def _store_properties(properties):
        cache.set(XOPP_PROPERTIES_CACHE_KEY, properties, XOPP_PROPERTIES_CACHE_TIMEOUT)
        cache.set(XOPP_PROPERTIES_STALE_CACHE_KEY, properties, None)   # never expires
        # summaries are built from the catalogue, so rebuild them next time
        cache.delete_many([XOPP_DEVELOPERS_CACHE_KEY, XOPP_AREAS_CACHE_KEY])

    # ========================================================
    # GET ALL PROPERTIES (cached)
    # ========================================================

    def get_properties(self, force_refresh=False):

        if not force_refresh:
            properties = cache.get(XOPP_PROPERTIES_CACHE_KEY)
            if properties is not None:
                return properties

            # Expired: the download takes a minute or two, so show the last
            # good copy now and replace it in the background.
            stale = cache.get(XOPP_PROPERTIES_STALE_CACHE_KEY)
            if stale:
                self._refresh_in_background()
                return stale

        try:
            properties = self.fetch_all_properties()
        except XOPPAPIError:
            # XOPP is down: serve the last good copy if there is one
            stale = cache.get(XOPP_PROPERTIES_STALE_CACHE_KEY)
            if stale is not None:
                logger.warning("XOPP unreachable; serving stale property catalogue.")
                return stale
            raise

        self._store_properties(properties)
        return properties

    def _refresh_in_background(self):
        # add() succeeds for one caller only, so XOPP gets one download, not one per visitor
        if not cache.add(XOPP_REFRESH_LOCK_KEY, 1, XOPP_REFRESH_LOCK_TIMEOUT):
            return

        def run():
            try:
                self.refresh_properties_cache()
            except Exception:
                logger.exception("Background XOPP refresh failed; still serving the last copy.")
            else:
                cache.delete(XOPP_REFRESH_LOCK_KEY)

        threading.Thread(target=run, name="xopp-refresh", daemon=True).start()

    def refresh_properties_cache(self):
        properties = self.fetch_all_properties()
        self._store_properties(properties)
        return properties

    @staticmethod
    def clear_properties_cache():
        cache.delete_many([XOPP_PROPERTIES_CACHE_KEY, XOPP_DEVELOPERS_CACHE_KEY,
                           XOPP_AREAS_CACHE_KEY])

    # ========================================================
    # GET PROPERTY BY ID (detail endpoint)
    # ========================================================

    def get_property(self, property_id):

        cache_key = f"spacesmith_xopp_property_v3_{property_id}"
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        response = xopp_get(
            requests, f"{XOPP_PROPERTIES_URL}{property_id}/",
            retries=XOPP_PAGE_REQUEST_RETRIES,
            headers=self.headers, timeout=XOPP_PAGE_REQUEST_TIMEOUT,
        )

        try:
            data = response.json()
        except ValueError as exc:
            raise XOPPAPIError("Invalid property JSON received.") from exc

        # some partner endpoints wrap the object: {"data": {...}}
        if isinstance(data, dict) and isinstance(data.get("data"), dict) and "title" not in data:
            data = data["data"]

        property_data = self.normalize_property(data)
        cache.set(cache_key, property_data, XOPP_PROPERTY_DETAIL_CACHE_TIMEOUT)
        return property_data

    # ========================================================
    # GET PROPERTY BY SLUG
    # ========================================================

    def get_property_by_slug(self, slug):

        if not slug:
            return None

        requested_slug = slug.strip("/").lower()

        for prop in self.get_properties():
            if (prop.get("slug") or "").strip("/").lower() == requested_slug:
                return prop

        return None

    # ========================================================
    # GET PROPERTY UNITS
    # ========================================================

    def get_property_units(self, property_id):

        cache_key = f"spacesmith_xopp_property_units_v2_{property_id}"
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        url = f"{XOPP_PROPERTIES_URL}{property_id}/units/"

        def fetch(page):
            response = xopp_get(
                requests, url, params={"page": page, "page_size": XOPP_UNITS_PAGE_SIZE},
                retries=XOPP_PAGE_REQUEST_RETRIES,
                headers=self.headers, timeout=XOPP_PAGE_REQUEST_TIMEOUT,
            )
            try:
                return response.json()
            except ValueError as exc:
                raise XOPPAPIError("Invalid property units JSON.") from exc

        def fetch_or_none(page):
            try:
                return self.extract_properties(fetch(page))
            except XOPPAPIError as exc:
                logger.warning("XOPP units page %s for %s failed: %s", page, property_id, exc)
                return None

        first = fetch(1)
        units = list(self.extract_properties(first))
        complete = True

        if units and isinstance(first, dict) and first.get("next"):
            total = int(_to_float(first.get("count")) or 0)
            pages = min(-(-total // len(units)), XOPP_UNITS_MAX_PAGES)
            with ThreadPoolExecutor(XOPP_UNITS_WORKERS) as pool:
                for chunk in pool.map(fetch_or_none, range(2, pages + 1)):
                    if chunk is None:
                        complete = False
                    else:
                        units.extend(chunk)

        cache.set(cache_key, units, XOPP_PROPERTY_UNITS_CACHE_TIMEOUT if complete
                  else XOPP_PARTIAL_CACHE_TIMEOUT)
        return units

    # ========================================================
    # LIST ROW + DETAIL + UNITS  (for the property page)
    # ========================================================

    def get_property_full(self, prop):
        """
        Merge the detail endpoint over the list row and fetch its units.
        Either call failing just means the page renders from the list row;
        a slow XOPP never turns a property page into a 500.
        """
        full = dict(prop)
        units = []
        property_id = prop.get("id")

        if property_id is None:
            return full, units

        # both at once: a visitor is waiting
        with ThreadPoolExecutor(2) as pool:
            detail_job = pool.submit(self.get_property, property_id)
            units_job = pool.submit(self.get_property_units, property_id)

            try:
                detail = detail_job.result()
                if isinstance(detail, dict):
                    full.update({k: v for k, v in detail.items()
                                 if v not in _EMPTY and v != "N/A"})
            except XOPPAPIError as exc:
                logger.warning("XOPP detail for property %s failed: %s", property_id, exc)

            try:
                units = units_job.result()
            except XOPPAPIError as exc:
                logger.warning("XOPP units for property %s failed: %s", property_id, exc)

        if full.get("area_display", "N/A") == "N/A" and units_size_range(units):
            full["area_display"] = size_text(*units_size_range(units))

        # the URL must never change because the detail payload spells a name differently
        full["slug"] = prop["slug"]
        return full, units

    # ========================================================
    # BUILD DEVELOPERS FROM PROPERTIES
    # ========================================================

    @staticmethod
    def build_developers(properties):

        developers = {}

        for prop in properties:
            slug = prop.get("developer_slug")
            if not slug:
                continue

            dev = developers.setdefault(slug, {
                "name": prop["developer_name"],
                "slug": slug,
                "properties_count": 0,
                "available_units_count": 0,
                "offplan_count": 0,
                "ready_count": 0,
                "min_price": None,
                "districts": set(),
                "cities": set(),
                "cover_image": "",
                "logo": "",
                "description": "",
                "website": "",
            })

            dev["properties_count"] += 1
            dev["available_units_count"] += int(_to_float(prop.get("available_units_count")) or 0)
            if prop.get("status_slug") == "off-plan":
                dev["offplan_count"] += 1
            elif prop.get("status_slug") == "ready":
                dev["ready_count"] += 1

            price = prop.get("price_value")
            if price and (dev["min_price"] is None or price < dev["min_price"]):
                dev["min_price"] = price

            if prop.get("district_name"):
                dev["districts"].add(prop["district_name"])
            if prop.get("city_name"):
                dev["cities"].add(prop["city_name"])

            for key, source in (("cover_image", "cover_image"), ("logo", "developer_logo"),
                                ("description", "developer_description"),
                                ("website", "developer_website")):
                if not dev[key] and prop.get(source):
                    dev[key] = prop[source]

        result = []
        for dev in developers.values():
            dev["districts"] = sorted(dev["districts"])
            dev["cities"] = sorted(dev["cities"])
            result.append(dev)

        result.sort(key=lambda d: d["name"].lower())
        return result

    def get_developers(self, force_refresh=False):

        if not force_refresh:
            developers = cache.get(XOPP_DEVELOPERS_CACHE_KEY)
            if developers is not None:
                return developers

        developers = self.build_developers(self.get_properties(force_refresh=force_refresh))
        cache.set(XOPP_DEVELOPERS_CACHE_KEY, developers, XOPP_DEVELOPERS_CACHE_TIMEOUT)
        return developers

    def get_developer_by_slug(self, slug):
        requested = (slug or "").strip("/").lower()
        return next((d for d in self.get_developers() if d["slug"] == requested), None)

    def get_developer_properties(self, slug):
        return [p for p in self.get_properties() if p.get("developer_slug") == slug]

    # ========================================================
    # BUILD AREAS (DISTRICTS) FROM PROPERTIES
    # ========================================================

    @staticmethod
    def build_areas(properties):

        areas = {}

        for prop in properties:
            slug = prop.get("district_slug")
            if not slug:
                continue

            area = areas.setdefault(slug, {
                "name": prop["district_name"],
                "slug": slug,
                "properties_count": 0,
                "available_units_count": 0,
                "min_price": None,
                "offplan_count": 0,
                "ready_count": 0,
                "developers": set(),
                "cities": Counter(),
                "property_types": set(),
                "cover_image": "",
            })

            area["properties_count"] += 1
            area["available_units_count"] += int(_to_float(prop.get("available_units_count")) or 0)

            price = prop.get("price_value")
            if price and (area["min_price"] is None or price < area["min_price"]):
                area["min_price"] = price

            if prop.get("developer_name"):
                area["developers"].add(prop["developer_name"])
            if prop.get("city_name"):
                area["cities"][prop["city_name"]] += 1
            area["property_types"].update(prop.get("unit_types") or [])
            if prop.get("status_slug") == "off-plan":
                area["offplan_count"] += 1
            elif prop.get("status_slug") == "ready":
                area["ready_count"] += 1
            if not area["cover_image"] and prop.get("cover_image"):
                area["cover_image"] = prop["cover_image"]

        result = []
        for area in areas.values():
            area["developers"] = sorted(area["developers"])
            area["developers_count"] = len(area["developers"])
            # most listings first, so one mis-tagged row can't rename the area's city
            area["cities"] = [name for name, _ in area["cities"].most_common()]
            area["property_types"] = sorted(area["property_types"])
            area["min_price_display"] = (f"AED {area['min_price']:,.0f}"
                                         if area["min_price"] else "Price on Request")
            result.append(area)

        result.sort(key=lambda a: a["name"].lower())
        return result

    def get_areas(self, force_refresh=False):

        if not force_refresh:
            areas = cache.get(XOPP_AREAS_CACHE_KEY)
            if areas is not None:
                return areas

        areas = self.build_areas(self.get_properties(force_refresh=force_refresh))
        cache.set(XOPP_AREAS_CACHE_KEY, areas, XOPP_AREAS_CACHE_TIMEOUT)
        return areas

    def get_area_by_slug(self, slug):
        requested = (slug or "").strip("/").lower()
        return next((a for a in self.get_areas() if a["slug"] == requested), None)

    def get_area_properties(self, slug):
        return [p for p in self.get_properties() if p.get("district_slug") == slug]


# ============================================================
# FUNCTION HELPERS
# ============================================================

def get_all_properties():
    return XOPPService().get_properties()


def fetch_all_properties():
    return XOPPService().fetch_all_properties()


def refresh_all_properties():
    return XOPPService().refresh_properties_cache()


def get_property_by_slug(slug):
    return XOPPService().get_property_by_slug(slug)


def get_property_detail(property_id):
    return XOPPService().get_property(property_id)


def get_property_units(property_id):
    return XOPPService().get_property_units(property_id)