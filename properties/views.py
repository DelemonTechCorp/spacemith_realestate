<<<<<<< HEAD
"""
properties/views.py — property_list

Self-contained: no extra modules needed. When you add the ready / off-plan
pages, they can call _filtered() and _facets() with a status slug.

Filter params: city, district, type, developer, unit_type,
               bedrooms (minimum), price_min, price_max, sort, q, page
"""

from urllib.parse import urlencode
from django.core.paginator import Paginator
from django.conf import settings
from django.db.models import Prefetch, Q, Count, Case, IntegerField, Value, When
from django.http import Http404
from django.shortcuts import redirect, render
from django.shortcuts import render, get_object_or_404
from django.utils.text import slugify
from django.db.models import Count, Q, Sum
from django.shortcuts import redirect


from properties.models import (
    City,
    DeveloperCompany,
    District,
    GroupedApartment,
    Property,
    PropertyImage,
    PropertyType,
)

SITE_URL = getattr(settings, 'SITE_URL', 'https://spacesmith.ae').rstrip('/')
BRAND = 'Spacesmith Real Estate'
IGNORED_PARAMS = {'page', 'gclid', 'fbclid', 'msclkid'}

PAGE_SIZE = 12
ELLINGTON_PROPERTY_SLUG = 'al-yalayis-1/dubai/ellington-master-community-al-yalayis-1'

SORT_OPTIONS = {
    'priority': ('dev_priority', '-created_at'),
    'newest': ('-created_at',),    # tuple, not '-created_at'
    'oldest': ('created_at',),
    'price_asc': ('price',),
    'price_desc': ('-price',),
}

DEFAULT_SORT = 'priority'

FILTER_KEYS = (
    'city', 'district', 'type', 'developer', 'unit_type',
    'bedrooms', 'price_min', 'price_max', 'sort', 'q',
)

# Facets that make a real landing page. These stay indexable and keep their
# own canonical. Everything else canonicalises back to the clean URL and goes
# index, so filter combinations don't spawn thousands of thin duplicates.
INDEXABLE_FACETS = ('city', 'unit_type')


# ─────────────────────────────────────────
# DEVELOPER PRIORITY — client's builder focus list
# ─────────────────────────────────────────
# Order = priority. Each element is a tuple of developer slugs that share a
# rank (almost always one slug; a couple of the client's names cover more
# than one row in the table — see the "DHRE" group below). Matching is by
# slug, taken directly from the developers table, not by name string, so
# punctuation/typos in `name` (e.g. "Dubai Invesment") can't cause a miss.
#
# Anything not listed here falls through to `default=len(DEVELOPER_PRIORITY)`
# in _priority_annotation(), i.e. sorts after every ranked developer, then by
# -created_at same as before.
#
# NOT CURRENTLY IN THE DEVELOPERS TABLE — from the client's lists but no
# matching row exists, so they can't be ranked yet. Add them as
# DeveloperCompany rows (get their slug) and drop the slug in below once
# they exist, or confirm these are aliases of something already listed:
#   Tier 1:  Al Barari, Dubai Holding, DIFC
#   Tier 2:  Ohana Development
#   Tier 3:  Fakhruddin Properties
#   Tie-ups: Muraba, CG Developers, Time Properties, Grovy Developers,
#            Invespy Properties, Savills/DIFC, Sanzen Development,
#            Jamal Living-Better Homes, SBK Real Estate/Alyakka,
#            Lapis Properties, Deca Properties, Alishaan Development
#
# "Dubai Holding" itself has no row, but three of its subsidiaries named in
# the tie-up list ("DHRE(Nakheel, Meraas, Dubai Properties, Meydan)") do —
# they're grouped at one rank below.

DEVELOPER_PRIORITY = [
    # ── TIER 1 ──────────────────────────────────────────────
    ('binghatti',),
    ('damac',),
    ('danube-properties',),
    ('nshama',),
    ('emaar',),
    ('azizi',),
    ('majid-al-futtaim-group',),
    ('deyaar',),
    ('omniyat',),
    ('arada-properties',),
    ('wasl',),
    ('aldar',),
    ('ellington-properties',),
    ('sobha',),
    ('alef-group',),
    ('imtiaz',),
    ('dubai-south',),

    # ── TIER 2 ──────────────────────────────────────────────
    ('vincitore',),
    ('mag',),
    ('union-properties',),
    ('samana-developers',),
    ('select-group',),
    ('beyond',),
    ('hre-development',),
    ('hh',),
    ('dubai-invesment',),

    # ── TIER 3 ──────────────────────────────────────────────
    ('skyline-builders',),
    ('aqua-properties',),
    ('tiger-properties',),
    ('reportage',),
    ('object-1',),
    ('al-ghurair',),
    ('leos',),
    ('kasco-development',),
    ('bnw-developments',),
    ('reef-luxury-development',),
    ('peace-homes-development',),
    ('dugasta',),
    ('mira-developments',),

    # ── WIDER "BUILDER TIE-UPS" ROSTER (new names only — anything already
    #    ranked in a tier above keeps that tier's rank) ──────
    ('alhabtoor-group',),
    ('stamn-development',),
    ('seven-tides',),
    ('liv-developers',),
    ('pantheon-development',),
    ('prescott',),
    ('ahs-properties',),
    ('nakheel', 'meraas', 'dubai-properties', 'meydan'),  # "DHRE" group
    ('rak-properties',),
    ('avenew-real-estate',),
    ('takmeel-real-estate',),
    ('tarrad-real-estate',),
    ('emirates-properties',),
    ('amber',),
    ('expo-city',),
    ('gulf-land',),
    ('meraki-developers',),
    ('oro24',),
    ('tabeer-developments',),
    ('irth',),
    ('ays-developments',),
    ('empire-development',),
    ('anax-developments',),
    ('major-developments',),
    ('one-development',),
    ('mr-eight-development',),
    ('oksa-developer',),
    ('symbolic',),
    ('palma-holding',),
    ('abou-eid-real-estate',),
    ('nine-development',),
    ('iman-developers',),
]


def _priority_annotation():
    """
    Case/When mapping developer_company__slug -> priority rank (0 = highest),
    for `.annotate(dev_priority=...).order_by('dev_priority', ...)`.

    Pure Python list, no DB round trip — cheap to rebuild every request, and
    there's nothing to cache or invalidate when the developers table changes.
    """
    whens = [
        When(developer_company__slug__in=slugs, then=Value(rank))
        for rank, slugs in enumerate(DEVELOPER_PRIORITY)
    ]
    return Case(*whens, default=Value(len(DEVELOPER_PRIORITY)), output_field=IntegerField())


def _developer_priority_annotation():
    """
    Same DEVELOPER_PRIORITY list as _priority_annotation(), but for querying
    DeveloperCompany directly (slug__in=...) rather than through
    Property.developer_company__slug__in=... — use this one on any queryset
    whose model IS DeveloperCompany (developer_list, developer_detail's
    siblings), not a Property queryset.
    """
    whens = [
        When(slug__in=slugs, then=Value(rank))
        for rank, slugs in enumerate(DEVELOPER_PRIORITY)
    ]
    return Case(*whens, default=Value(len(DEVELOPER_PRIORITY)), output_field=IntegerField())


# ─────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────
def _clean_url(request):
    """Drop empty params and ?page=1 — both create duplicate URLs."""
    cleaned, changed = {}, False

    for key in request.GET.keys():
        values = [v for v in request.GET.getlist(key) if v.strip()]
        if key == 'page' and values and values[0] == '1':
            changed = True
            continue
        if len(values) != len(request.GET.getlist(key)):
            changed = True
        if values:
            cleaned[key] = values

    if not changed:
        return None
    url = request.path
    if cleaned:
        url += '?' + urlencode(cleaned, doseq=True)
    return redirect(url)


def _read(request):
    return {k: request.GET.get(k, '').strip() for k in FILTER_KEYS}


def _base_qs(status_slug=None):
    qs = (
        Property.objects
        .filter(is_active=True)
        .exclude(slug=ELLINGTON_PROPERTY_SLUG)
        .select_related(
            'developer_company', 'city', 'district',
            'property_status', 'sales_status', 'property_type',
        )
        .prefetch_related(
            Prefetch('images', queryset=PropertyImage.objects.order_by('order'),
                     to_attr='prefetched_images'),
            # powers compare_bedroom_options / compare_unit_size_range on the
            # card without an extra query per property
            Prefetch('grouped_apartments',
                     queryset=GroupedApartment.objects.filter(is_active=True)),
        )
    )
    return qs.filter(property_status__slug=status_slug) if status_slug else qs


def _filtered(qs, active):
    """`bedrooms` is a MINIMUM, matching the '2+' labels in the UI."""
    joined = False

    if active['city']:
        qs = qs.filter(city__slug=active['city'])
    if active['district']:
        qs = qs.filter(district__slug=active['district'])
    if active['type']:
        qs = qs.filter(property_type__slug=active['type'])
    if active['developer']:
        qs = qs.filter(developer_company__slug=active['developer'])

    if active['unit_type']:
        qs = qs.filter(grouped_apartments__apartment_type=active['unit_type'])
        joined = True

    if active['bedrooms'].isdigit():
        qs = qs.filter(grouped_apartments__no_of_bedrooms__gte=int(active['bedrooms']))
        joined = True

    # Match the project price OR its cheapest unit, so a project with no
    # headline price but AED 900k studios still shows under "max 1M".
    for key, op in (('price_min', 'gte'), ('price_max', 'lte')):
        if not active[key]:
            continue
        try:
            value = float(active[key])
        except ValueError:
            continue
        qs = qs.filter(
            Q(**{f'price__{op}': value})
            | Q(**{f'grouped_apartments__min_price__{op}': value})
        )
        joined = True

    if active['q']:
        term = active['q']
        qs = qs.filter(
            Q(title__icontains=term)
            | Q(description__icontains=term)
            | Q(address__icontains=term)
            | Q(address_text__icontains=term)
            | Q(city__name__icontains=term)
            | Q(district__name__icontains=term)
            | Q(developer_company__name__icontains=term)
        )
        joined = True

    if joined:
        qs = qs.distinct()

    # Client's tiered builder order is the baseline ranking for every listing
    # and every filtered result. An explicit ?sort= (price, oldest, ...)
    # overrides it; the 'priority' sort itself breaks ties by -created_at.
    qs = qs.annotate(dev_priority=_priority_annotation())
    order_fields = SORT_OPTIONS.get(active['sort'], SORT_OPTIONS[DEFAULT_SORT])
    return qs.order_by(*order_fields)


def _facets(scope, active):
    """
    Dropdowns scoped to real inventory — never offer a choice that leads to
    an empty page.
    """
    ids = scope.values('pk')

    districts = District.objects.none()
    if active['city']:
        districts = (
            District.objects
            .filter(is_active=True, city__slug=active['city'], properties__in=ids)
            .order_by('name').distinct()
        )

    return {
        'cities': City.objects.filter(is_active=True, properties__in=ids)
                              .order_by('name').distinct(),
        'districts': districts,
        'types': PropertyType.objects.filter(is_active=True, properties__in=ids)
                                     .order_by('name').distinct(),
        'developers': DeveloperCompany.objects.filter(is_active=True, properties__in=ids)
                                              .order_by('name').distinct(),
        'unit_types': (
            GroupedApartment.objects
            .filter(is_active=True, property_obj__in=ids)
            .exclude(apartment_type__isnull=True).exclude(apartment_type='')
            .values_list('apartment_type', flat=True)
            .order_by('apartment_type').distinct()
        ),
    }


def _pick(candidates, limit=60):
    """First candidate that fits. Never truncate-then-append — that overshoots."""
    for c in candidates:
        if len(c) <= limit:
            return c
    return min(candidates, key=len)[:limit].rsplit(' ', 1)[0]


def _describe(text, filler=None, low=120, high=160):
    text = ' '.join(text.split())
    if len(text) < low and filler and len(f'{text} {filler}') <= high:
        text = f'{text} {filler}'
    if len(text) > high:
        text = text[:high - 3].rsplit(' ', 1)[0].rstrip('.,;:') + '...'
    return text


# # ─────────────────────────────────────────
# # VIEW
# # ─────────────────────────────────────────
# def _city_path(city_slug, unit_type=''):
#     """Clean, parameter-free URL path for a city (and optional unit type)."""
#     path = f'/properties/city/{city_slug}/'
#     if unit_type:
#         path += f'{slugify(unit_type)}/'
#     return path

# def _type_path(type_slug):
#     """Clean, parameter-free URL path for a property type."""
#     return f'/properties/type/{type_slug}/'


    
# def property_list(request,city=None,ptype=None,unit_type=None, page=None,):


#     # ── LEGACY ?type=... → CLEAN URL ────────────────────────
#     type_param = request.GET.get('type', '').strip()

#     if city is None and ptype is None and type_param:

#         property_type = PropertyType.objects.filter(
#             slug=type_param,
#             is_active=True
#         ).first()

#         if property_type:
#             target = _type_path(property_type.slug)

#             page_param = request.GET.get('page', '').strip()

#             if page_param.isdigit() and int(page_param) > 1:
#                 target += f'page/{page_param}/'

#             return redirect(target, permanent=True)


#                 # ── Legacy ?page=N → CLEAN /page/N/ ─────────────────
#     page_param = request.GET.get('page', '').strip()

#     if (
#         page_param.isdigit()
#         and int(page_param) > 1
#         and not type_param
#         and not request.GET.get('city')
#     ):
#         return redirect(
#             f'/properties/page/{page_param}/',
#             permanent=True
#         )

  

#     # ── Existing legacy URL cleanup ─────────────────────────
#     bounce = _clean_url(request)

#     if bounce:
#         return bounce

#     # ── Read active filters ─────────────────────────────────
#     active = _read(request)

#     # ── Legacy ?status=off-plan / ?status=ready ─────────────
#     status_param = request.GET.get('status', '').strip()

#     if status_param in ('off-plan', 'ready'):
#         target = (
#             '/properties/off-plan/'
#             if status_param == 'off-plan'
#             else '/properties/ready/'
#         )

#         rest = {
#             k: v
#             for k, v in request.GET.items()
#             if k != 'status' and v.strip()
#         }

#         if rest:
#             target += '?' + urlencode(rest)

#         return redirect(target, permanent=True)

#     # ── Legacy ?city=... / ?city=...&unit_type=... ─────────
# # ── Legacy ?city=... / ?city=...&unit_type=... ─────────
#     if city is None and active['city']:

#         used = {
#             k
#             for k in request.GET
#             if request.GET.get(k, '').strip()
#         }

#         if used <= {'city', 'unit_type', 'page', 'sort'}:

#             if City.objects.filter(
#                 slug=active['city'],
#                 is_active=True
#             ).exists():

#                 target = _city_path(
#                     active['city'],
#                     active['unit_type']
#                 )

#                 page_param = request.GET.get('page', '').strip()

#                 if page_param.isdigit() and int(page_param) > 1:
#                     target += f'page/{page_param}/'

#                 return redirect(target, permanent=True)
#     # ── Legacy ?type=apartments ─────────────────────────────
  

#     # ── Clean type route ────────────────────────────────────
#     if ptype is not None:
#         get_object_or_404(
#             PropertyType,
#             slug=ptype,
#             is_active=True
#         )

#         active['type'] = ptype

# # ── Clean city routes ─────────────────────────────────────
    
#   # ── Clean city routes ─────────────────────────────────
#     path_unit_slug = ''

#     if city is not None:
#         get_object_or_404(
#             City,
#             slug=city,
#             is_active=True
#         )

#         active['city'] = city

#         if unit_type:
#             options = {
#                 slugify(u): u
#                 for u in (
#                     GroupedApartment.objects
#                     .filter(
#                         is_active=True,
#                         property_obj__city__slug=city
#                     )
#                     .exclude(apartment_type__isnull=True)
#                     .exclude(apartment_type='')
#                     .values_list(
#                         'apartment_type',
#                         flat=True
#                     )
#                     .distinct()
#                 )
#             }

#             if unit_type not in options:
#                 raise Http404(
#                     'Unknown unit type for this city'
#                 )

#             active['unit_type'] = options[unit_type]
#             path_unit_slug = unit_type


#     # ── BUILD QUERYSET ────────────────────────────────────
#     scope = _base_qs()

#     qs = _filtered(
#         scope,
#         active
#     )


#     # ── PAGINATION ────────────────────────────────────────
#     paginator = Paginator(
#         qs,
#         PAGE_SIZE
#     )

#     page_obj = paginator.get_page(page or 1)

#     page = page_obj.number


#     # ── FACETS ────────────────────────────────────────────
#     facets = _facets(
#         scope,
#         active
#     )



#     # ── SEO ──
#     page_tag = f' | Page {page}' if page > 1 else ''

#     # Read selected values directly from request
#     seo_city = active.get('city', '').strip()
#     seo_district = active.get('district', '').strip()
#     seo_type = active.get('type', '').strip()
#     seo_developer = active.get('developer', '').strip()

#     # IMPORTANT: read unit_type directly from URL
#     seo_unit_type = active.get('unit_type', '').strip()
#     seo_bedrooms = request.GET.get('bedrooms', '').strip()
#     seo_price_min = request.GET.get('price_min', '').strip()
#     seo_price_max = request.GET.get('price_max', '').strip()
#     seo_search = request.GET.get('q', '').strip()

#     # Get readable city name
#     city_name = ''

#     if seo_city:
#         city_name = (
#             facets['cities']
#             .filter(slug=seo_city)
#             .values_list('name', flat=True)
#             .first()
#             or ''
#         )

#     # Get readable district name
#     district_name = ''

#     if seo_district:
#         district_name = (
#             facets['districts']
#             .filter(slug=seo_district)
#             .values_list('name', flat=True)
#             .first()
#             or ''
#         )

#     # Get readable property type
#     type_name = ''

#     if seo_type:
#         type_name = (
#             facets['types']
#             .filter(slug=seo_type)
#             .values_list('name', flat=True)
#             .first()
#             or ''
#         )

#     # Get readable developer
#     developer_name = ''

#     if seo_developer:
#         developer_name = (
#             facets['developers']
#             .filter(slug=seo_developer)
#             .values_list('name', flat=True)
#             .first()
#             or ''
#         )

#     # =========================================================
#     # SEO TITLE + DESCRIPTION
#     # =========================================================

#     # SEARCH
#     if seo_search:

#         meta_title = (
#             f'{seo_search.title()} Properties for Sale'
#             f'{page_tag} | {BRAND}'
#         )

#         meta_description = _describe(
#             f'Browse properties matching {seo_search} for sale '
#             f'in Dubai & the UAE. Explore available properties, '
#             f'prices, locations and project details.',
#             filler=f'Expert guidance from {BRAND}.',
#         )

#     # CITY + DISTRICT + UNIT TYPE
#     elif city_name and district_name and seo_unit_type:

#         meta_title = (
#             f'{seo_unit_type.title()} Properties Sale in '
#             f'{district_name}, {city_name}{page_tag} | {BRAND}'
#         )

#         meta_description = _describe(
#             f'Browse {seo_unit_type.lower()} properties sale in '
#             f'{district_name}, {city_name}. Explore available properties, '
#             f'prices and investment opportunities.',
#             filler=f'Expert guidance from {BRAND}.',
#         )

#     # CITY + UNIT TYPE
#     elif city_name and seo_unit_type:

#         meta_title = (
#             f'{seo_unit_type.title()} Properties  Sale in '
#             f'{city_name}{page_tag} | {BRAND}'
#         )

#         meta_description = _describe(
#             f'Browse {seo_unit_type.lower()} properties for sale '
#             f'in {city_name}. Explore available properties, prices, '
#             f'locations and investment opportunities.',
#             filler=f'Expert guidance from {BRAND}.',
#         )

#     # CITY + DISTRICT + PROPERTY TYPE
#     elif city_name and district_name and type_name:

#         meta_title = (
#             f'{type_name} for Sale in {district_name}, '
#             f'{city_name}{page_tag} | {BRAND}'
#         )

#         meta_description = _describe(
#             f'Browse {type_name.lower()} for sale in {district_name}, '
#             f'{city_name}. Explore ready and off-plan properties with '
#             f'prices and project details.',
#             filler=f'Expert guidance from {BRAND}.',
#         )

#     # CITY + PROPERTY TYPE
#     elif city_name and type_name:

#         meta_title = (
#             f'{type_name} for Sale in {city_name}'
#             f'{page_tag} | {BRAND}'
#         )

#         meta_description = _describe(
#             f'Browse {type_name.lower()} for sale in {city_name}. '
#             f'Explore available properties, prices and project details.',
#             filler=f'Expert guidance from {BRAND}.',
#         )

#     # CITY + DEVELOPER
#     elif city_name and developer_name:

#         meta_title = (
#             f'{developer_name} Properties Sale in '
#             f'{city_name}{page_tag} | {BRAND}'
#         )

#         meta_description = _describe(
#             f'Explore {developer_name} properties for in {city_name}. '
#             f'Browse available projects, prices and property details.',
#             filler=f'Expert guidance from {BRAND}.',
#         )

#     # CITY + BEDROOM
#     elif city_name and seo_bedrooms:

#         meta_title = (
#             f'{seo_bedrooms}+ Bedroom Properties Sale in '
#             f'{city_name}{page_tag} | {BRAND}'
#         )

#         meta_description = _describe(
#             f'Browse {seo_bedrooms}+ bedroom properties sale in '
#             f'{city_name}. Explore apartments, villas and residential '
#             f'properties.',
#             filler=f'Expert guidance from {BRAND}.',
#         )

#     # CITY ONLY
#     elif city_name:

#         meta_title = (
#             f'Properties Sale in {city_name}'
#             f'{page_tag} | {BRAND}'
#         )

#         meta_description = _describe(
#             f'Browse {paginator.count} properties sale in {city_name}. '
#             f'Explore apartments, villas and penthouses, including ready '
#             f'and off-plan properties.',
#             filler=f'Expert guidance from {BRAND}.',
#         )

#     # UNIT TYPE ONLY
#     elif seo_unit_type:

#         meta_title = (
#             f'{seo_unit_type.title()} Properties for Sale'
#             f'{page_tag} | {BRAND}'
#         )

#         meta_description = _describe(
#             f'Browse {seo_unit_type.lower()} properties for sale '
#             f'in Dubai & the UAE. Explore available properties and '
#             f'investment opportunities.',
#             filler=f'Expert guidance from {BRAND}.',
#         )

#     # PROPERTY TYPE ONLY
#     elif type_name:

#         meta_title = (
#             f'{type_name} for Sale in Dubai & the UAE'
#             f'{page_tag} | {BRAND}'
#         )

#         meta_description = _describe(
#             f'Browse {type_name.lower()} for sale in Dubai & the UAE. '
#             f'Explore available properties, prices and project details.',
#             filler=f'Expert guidance from {BRAND}.',
#         )

#     # STATIC
#     else:

#         meta_title = (
#             f'Properties Sale in Dubai & UAE'
#             f'{page_tag}|{BRAND}'
#         )

#         meta_description = _describe(
#             f'Browse {paginator.count} properties in Dubai & the UAE — '
#             f'apartments, villas and penthouses, ready and off-plan.',
#             filler=f'Expert guidance from {BRAND}.',
#         )

#     if page > 1:
#         meta_description = f'Page {page} — {meta_description}'[:160]

#     # ── SEO CANONICAL / ROBOTS ─────────────────────────────

#     # Any URL containing query parameters is a filtered/dynamic URL.
#     # Keep the clean /properties/ page indexable.
#     # Clean paths (/properties/, /properties/city/dubai/) are indexable and
#     # self-canonical; any query string or page > 1 is index and points its
#     # canonical back at the clean path.
#        # ── SEO CANONICAL / ROBOTS ─────────────────────────────
#     # has_query_params = bool(request.GET)
#     # index = (page > 1 or has_query_params)

      
#     # ── SEO CANONICAL / ROBOTS ─────────────────────────────
#     filter_params = {
#         k
#         for k in request.GET
#         if request.GET.get(k, '').strip()
#         and k not in IGNORED_PARAMS
#         and not k.startswith('utm_')
#     }
#     filtered = bool(filter_params)

#     if city is not None:
#         base_path = _city_path(
#             active['city'],
#             active['unit_type'] if path_unit_slug else ''
#         )
#     elif ptype is not None:
#         base_path = _type_path(ptype)
#     else:
#         base_path = '/properties/'

#     def url_for(target_page=None):
#         url = f'{SITE_URL}{base_path}'
#         if target_page and target_page > 1:
#             url += f'page/{target_page}/'
#         return url

#     canonical_url = url_for(None) if filtered else url_for(page)

#     robots = (
#         'noindex, follow' if filtered
#         else 'index, follow, max-image-preview:large, max-snippet:-1'
#     )

#     # Querystring for pagination/filter links
#     querystring = urlencode({
#         k: v for k, v in active.items() if v
#     })

#     return render(request, 'property_list.html', {
#         'page_obj': page_obj,
#         'properties': page_obj.object_list,
#         'total_count': paginator.count,
#         'page_range': paginator.get_elided_page_range(
#             page,
#             on_each_side=1,
#             on_ends=1
#         ),
#         'querystring': querystring,

#         **facets,

#         'active_city': active['city'],
#         'active_district': active['district'],
#         'active_type': active['type'],
#         'active_developer': active['developer'],
#         'active_unit_type': active['unit_type'],
#         'active_bedrooms': active['bedrooms'],
#         'active_price_min': active['price_min'],
#         'active_price_max': active['price_max'],
#         'active_sort': active['sort'] or DEFAULT_SORT,
#         'active_search': active['q'],
#         'has_filters': any(active.values()),

#         'meta_title': meta_title,
#         'meta_description': meta_description,

#         'canonical': canonical_url,
#         'robots': robots,

#         'rel_prev': (
#             url_for(page_obj.previous_page_number())
#             if page_obj.has_previous()
#             else None
#         ),

#         'rel_next': (
#             url_for(page_obj.next_page_number())
#             if page_obj.has_next()
#             else None
#         ),
#     })
    
    
    
    
    
# =====================================================================
# HOW TO USE (one paste, no splicing)
#
# In properties/views.py find `def _city_path(` (just under the "# VIEW"
# comment). Delete EVERYTHING from there down to the end of `property_list`
# (the line right before "# ---- property detail ----"), then paste this
# whole file in its place.
#
# Keep everything above it (_clean_url, _read, _base_qs, _filtered,
# _facets, _pick, _describe ...). No new imports are needed.
# =====================================================================


def _city_path(city_slug, unit_type=''):
    """Clean, parameter-free URL path for a city (and optional unit type)."""
    path = f'/properties/city/{city_slug}/'
    if unit_type:
        path += f'{slugify(unit_type)}/'
    return path


def _type_path(type_slug):
    """Clean, parameter-free URL path for a property type."""
    return f'/properties/type/{type_slug}/'


def _qs_page(request):
    """?page=N as a safe int, 0 if missing/invalid."""
    raw = request.GET.get('page', '').strip()
    return int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 6 else 0


def _legacy_redirect(request, base_path, consumed=()):
    """
    301 an old query-string URL to its clean path WITHOUT losing anything.

    `consumed` = params that the clean path already expresses (city, type...).
    Every other param (q, district, developer, price, non-default sort...) is
    carried over in the querystring. The page number goes into the path
    (/page/N/) only when nothing else is carried; otherwise it stays ?page=N.
    """
    rest = {}
    for key, value in request.GET.items():
        value = value.strip()
        if not value or key in consumed or key == 'page':
            continue
        if key == 'sort' and value == DEFAULT_SORT:
            continue
        rest[key] = value

    page_no = _qs_page(request)
    if page_no > 1:
        if rest:
            rest['page'] = page_no
        else:
            base_path += f'page/{page_no}/'

    if rest:
        base_path += '?' + urlencode(rest)
    return redirect(base_path, permanent=True)


def property_list(request, city=None, ptype=None, unit_type=None, page=None):

    type_param = request.GET.get('type', '').strip()
    city_param = request.GET.get('city', '').strip()
    unit_param = request.GET.get('unit_type', '').strip()
    page_param = request.GET.get('page', '').strip()
    status_param = request.GET.get('status', '').strip()

    # params that actually carry a value (default sort is just noise)
    used = {k for k in request.GET if request.GET.get(k, '').strip()}
    if request.GET.get('sort', '').strip() == DEFAULT_SORT:
        used.discard('sort')

    # the clean path this request lives on
    if city is not None:
        base_path = _city_path(city, unit_type or '')
    elif ptype is not None:
        base_path = _type_path(ptype)
    else:
        base_path = '/properties/'

    # ── 1. legacy ?status=off-plan / ?status=ready ──────────
    if status_param in ('off-plan', 'ready'):
        target = (
            '/properties/off-plan/'
            if status_param == 'off-plan'
            else '/properties/ready/'
        )
        rest = {
            k: v for k, v in request.GET.items()
            if k != 'status' and v.strip()
        }
        if rest:
            target += '?' + urlencode(rest)
        return redirect(target, permanent=True)

    # ── 2. legacy ?type=apartments → /properties/type/apartments/ ──
    # Only when no city/unit_type is involved (type+city can't be one path).
    # Other params (q, price, ...) are carried over, never dropped.
    if (
        city is None and ptype is None and type_param
        and not ({'city', 'unit_type'} & used)
    ):
        if PropertyType.objects.filter(slug=type_param, is_active=True).exists():
            return _legacy_redirect(
                request, _type_path(type_param), consumed={'type'}
            )

    # ── 3. legacy ?city=dubai[&unit_type=...] → /properties/city/dubai/ ──
    if city is None and ptype is None and city_param and not type_param:
        if City.objects.filter(slug=city_param, is_active=True).exists():
            return _legacy_redirect(
                request,
                _city_path(city_param, unit_param),
                consumed={'city', 'unit_type'},
            )

    # ── 4. duplicate params already in the path + bare ?page=N ──
    #   /properties/city/dubai/?city=dubai&page=3  → /properties/city/dubai/page/3/
    #   /properties/?page=3                        → /properties/page/3/
    # If ANY real filter is present (q, developer, district, ...) we do NOT
    # redirect: the page number stays in the query string and is honoured below.
    redundant = set()
    if city is not None and city_param == city:
        redundant.add('city')
    if ptype is not None and type_param == ptype:
        redundant.add('type')

    if (redundant or page_param) and not (used - redundant - {'page'}):
        return _legacy_redirect(request, base_path, consumed=redundant)

    # ── 5. drop empty params / ?page=1 ──────────────────────
    bounce = _clean_url(request)
    if bounce:
        return bounce

    # ── Read active filters ─────────────────────────────────
    active = _read(request)

    # ── Clean type route ────────────────────────────────────
    if ptype is not None:
        get_object_or_404(PropertyType, slug=ptype, is_active=True)
        active['type'] = ptype

    # ── Clean city routes ───────────────────────────────────
    if city is not None:
        get_object_or_404(City, slug=city, is_active=True)
        active['city'] = city

        if unit_type:
            options = {
                slugify(u): u
                for u in (
                    GroupedApartment.objects
                    .filter(is_active=True, property_obj__city__slug=city)
                    .exclude(apartment_type__isnull=True)
                    .exclude(apartment_type='')
                    .values_list('apartment_type', flat=True)
                    .distinct()
                )
            }
            if unit_type not in options:
                raise Http404('Unknown unit type for this city')
            active['unit_type'] = options[unit_type]

    # ── BUILD QUERYSET ──────────────────────────────────────
    scope = _base_qs()
    qs = _filtered(scope, active)

    # ── PAGINATION ──────────────────────────────────────────
    # THE FIX: read the page from ?page=N as well as from /page/N/.
    # Filtered links are ?...&page=N, so the query string must win.
    paginator = Paginator(qs, PAGE_SIZE)
    page_obj = paginator.get_page(_qs_page(request) or page or 1)
    page = page_obj.number

    # ── FACETS ──────────────────────────────────────────────
    facets = _facets(scope, active)

    # ── SEO ──
    page_tag = f' | Page {page}' if page > 1 else ''

    # Read selected values directly from request
    seo_city = active.get('city', '').strip()
    seo_district = active.get('district', '').strip()
    seo_type = active.get('type', '').strip()
    seo_developer = active.get('developer', '').strip()

    # IMPORTANT: read unit_type directly from URL
    seo_unit_type = active.get('unit_type', '').strip()
    seo_bedrooms = request.GET.get('bedrooms', '').strip()
    seo_price_min = request.GET.get('price_min', '').strip()
    seo_price_max = request.GET.get('price_max', '').strip()
    seo_search = request.GET.get('q', '').strip()

    # Get readable city name
    city_name = ''

    if seo_city:
        city_name = (
            facets['cities']
            .filter(slug=seo_city)
            .values_list('name', flat=True)
            .first()
            or ''
        )

    # Get readable district name
    district_name = ''

    if seo_district:
        district_name = (
            facets['districts']
            .filter(slug=seo_district)
            .values_list('name', flat=True)
            .first()
            or ''
        )

    # Get readable property type
    type_name = ''

    if seo_type:
        type_name = (
            facets['types']
            .filter(slug=seo_type)
            .values_list('name', flat=True)
            .first()
            or ''
        )

    # Get readable developer
    developer_name = ''

    if seo_developer:
        developer_name = (
            facets['developers']
            .filter(slug=seo_developer)
            .values_list('name', flat=True)
            .first()
            or ''
        )

    # =========================================================
    # SEO TITLE + DESCRIPTION
    # =========================================================

    # SEARCH
    if seo_search:

        meta_title = (
            f'{seo_search.title()} Properties for Sale'
            f'{page_tag} | {BRAND}'
        )

        meta_description = _describe(
            f'Browse properties matching {seo_search} for sale '
            f'in Dubai & the UAE. Explore available properties, '
            f'prices, locations and project details.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # CITY + DISTRICT + UNIT TYPE
    elif city_name and district_name and seo_unit_type:

        meta_title = (
            f'{seo_unit_type.title()} Properties Sale in '
            f'{district_name}, {city_name}{page_tag} | {BRAND}'
        )

        meta_description = _describe(
            f'Browse {seo_unit_type.lower()} properties sale in '
            f'{district_name}, {city_name}. Explore available properties, '
            f'prices and investment opportunities.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # CITY + UNIT TYPE
    elif city_name and seo_unit_type:

        meta_title = (
            f'{seo_unit_type.title()} Properties  Sale in '
            f'{city_name}{page_tag} | {BRAND}'
        )

        meta_description = _describe(
            f'Browse {seo_unit_type.lower()} properties for sale '
            f'in {city_name}. Explore available properties, prices, '
            f'locations and investment opportunities.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # CITY + DISTRICT + PROPERTY TYPE
    elif city_name and district_name and type_name:

        meta_title = (
            f'{type_name} for Sale in {district_name}, '
            f'{city_name}{page_tag} | {BRAND}'
        )

        meta_description = _describe(
            f'Browse {type_name.lower()} for sale in {district_name}, '
            f'{city_name}. Explore ready and off-plan properties with '
            f'prices and project details.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # CITY + PROPERTY TYPE
    elif city_name and type_name:

        meta_title = (
            f'{type_name} for Sale in {city_name}'
            f'{page_tag} | {BRAND}'
        )

        meta_description = _describe(
            f'Browse {type_name.lower()} for sale in {city_name}. '
            f'Explore available properties, prices and project details.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # CITY + DEVELOPER
    elif city_name and developer_name:

        meta_title = (
            f'{developer_name} Properties Sale in '
            f'{city_name}{page_tag} | {BRAND}'
        )

        meta_description = _describe(
            f'Explore {developer_name} properties for in {city_name}. '
            f'Browse available projects, prices and property details.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # CITY + BEDROOM
    elif city_name and seo_bedrooms:

        meta_title = (
            f'{seo_bedrooms}+ Bedroom Properties Sale in '
            f'{city_name}{page_tag} | {BRAND}'
        )

        meta_description = _describe(
            f'Browse {seo_bedrooms}+ bedroom properties sale in '
            f'{city_name}. Explore apartments, villas and residential '
            f'properties.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # CITY ONLY
    elif city_name:

        meta_title = (
            f'Properties Sale in {city_name}'
            f'{page_tag} | {BRAND}'
        )

        meta_description = _describe(
            f'Browse {paginator.count} properties sale in {city_name}. '
            f'Explore apartments, villas and penthouses, including ready '
            f'and off-plan properties.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # UNIT TYPE ONLY
    elif seo_unit_type:

        meta_title = (
            f'{seo_unit_type.title()} Properties for Sale'
            f'{page_tag} | {BRAND}'
        )

        meta_description = _describe(
            f'Browse {seo_unit_type.lower()} properties for sale '
            f'in Dubai & the UAE. Explore available properties and '
            f'investment opportunities.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # PROPERTY TYPE ONLY
    elif type_name:

        meta_title = (
            f'{type_name} for Sale in Dubai & the UAE'
            f'{page_tag} | {BRAND}'
        )

        meta_description = _describe(
            f'Browse {type_name.lower()} for sale in Dubai & the UAE. '
            f'Explore available properties, prices and project details.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # STATIC
    else:

        meta_title = (
            f'Properties Sale in Dubai & UAE'
            f'{page_tag}|{BRAND}'
        )

        meta_description = _describe(
            f'Browse {paginator.count} properties in Dubai & the UAE — '
            f'apartments, villas and penthouses, ready and off-plan.',
            filler=f'Expert guidance from {BRAND}.',
        )

    if page > 1:
        meta_description = f'Page {page} — {meta_description}'[:160]

    # ── SEO CANONICAL / ROBOTS ─────────────────────────────
    # Clean paths (/properties/, /properties/city/dubai/, page/N/) are
    # indexable and self-canonical. Anything with real filter params is
    # noindex and points its canonical back at the clean path.
    filter_params = {
        k
        for k in request.GET
        if request.GET.get(k, '').strip()
        and k not in IGNORED_PARAMS
        and not k.startswith('utm_')
    }
    filtered = bool(filter_params)

    # real filters to carry on prev/next URLs (not params the path already has)
    carry = {
        k: request.GET[k].strip()
        for k in sorted(filter_params)
        if k not in redundant
    }

    def page_url(n):
        """Absolute URL of page n, keeping filters when there are any."""
        if carry:
            params = dict(carry)
            if n > 1:
                params['page'] = n
            return f'{SITE_URL}{base_path}?{urlencode(params)}'
        return f'{SITE_URL}{base_path}' + (f'page/{n}/' if n > 1 else '')

    canonical_url = f'{SITE_URL}{base_path}' if filtered else page_url(page)

    robots = (
        'noindex, follow' if filtered
        else 'index, follow, max-image-preview:large, max-snippet:-1'
    )

    # Querystring for pagination/filter links (unchanged — your template
    # builds its page links from this)
    querystring = urlencode({
        k: v for k, v in active.items() if v
    })

    return render(request, 'property_list.html', {
        'page_obj': page_obj,
        'properties': page_obj.object_list,
        'total_count': paginator.count,
        'page_range': paginator.get_elided_page_range(
            page,
            on_each_side=1,
            on_ends=1
        ),
        'querystring': querystring,

        **facets,

        'active_city': active['city'],
        'active_district': active['district'],
        'active_type': active['type'],
        'active_developer': active['developer'],
        'active_unit_type': active['unit_type'],
        'active_bedrooms': active['bedrooms'],
        'active_price_min': active['price_min'],
        'active_price_max': active['price_max'],
        'active_sort': active['sort'] or DEFAULT_SORT,
        'active_search': active['q'],
        'has_filters': any(active.values()),

        'meta_title': meta_title,
        'meta_description': meta_description,

        'canonical': canonical_url,
        'robots': robots,

        'rel_prev': (
            page_url(page_obj.previous_page_number())
            if page_obj.has_previous()
            else None
        ),

        'rel_next': (
            page_url(page_obj.next_page_number())
            if page_obj.has_next()
            else None
        ),
    })    
    
    
    
# -----------------------------------------property detail----------------------------------------------------

"""
properties/views.py — property_detail

Append to the file that already holds property_list. It reuses SITE_URL,
BRAND, _pick and _describe from there — don't redefine them.
"""

import json
import logging

from django.conf import settings
from django.contrib import messages
from django.core.mail import EmailMultiAlternatives
from django.db.models import F, Prefetch
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils.html import strip_tags
from django.utils.http import url_has_allowed_host_and_scheme

from properties.forms import PropertyEnquiryForm
from properties.models import (
    GroupedApartment,
    PaymentPlan,
    Property,
    PropertyEnquiry,
    PropertyImage,
)

logger = logging.getLogger(__name__)

# Google's display windows. Titles over 60 get cut with an ellipsis;
# descriptions under 120 look thin and over 160 get truncated mid-sentence.
TITLE_MAX = 60
DESC_MIN = 120
DESC_MAX = 160

ADMIN_EMAIL = getattr(settings, 'ADMIN_EMAIL', 'hello@spacesmithrealestate.com')
FROM_EMAIL = getattr(settings, 'DEFAULT_FROM_EMAIL',
                     'Spacesmith Real Estate <hello@spacesmithrealestate.com>')


# ─────────────────────────────────────────
# EMAIL
# ─────────────────────────────────────────
def _send_property_admin_email(enquiry):
    # subject = f'New enquiry: {enquiry.property.title} — {enquiry.name}'
    subject = f'New enquiry: {enquiry.display_title} — {enquiry.name}'
    html = render_to_string('emails/property_enquiry_admin.html', {'enquiry': enquiry})
    msg = EmailMultiAlternatives(subject, strip_tags(html), FROM_EMAIL, [ADMIN_EMAIL])
    msg.attach_alternative(html, 'text/html')
    if enquiry.email:
        msg.reply_to = [enquiry.email]     # replying goes straight to the lead
    msg.send(fail_silently=False)


def _send_property_client_email(enquiry):
    # subject = f'Thank you for your enquiry — {enquiry.property.title}'
    subject = f'Thank you for your enquiry — {enquiry.display_title}'
    html = render_to_string('emails/property_enquiry_client.html', {'enquiry': enquiry})
    msg = EmailMultiAlternatives(subject, strip_tags(html), FROM_EMAIL, [enquiry.email])
    msg.attach_alternative(html, 'text/html')
    msg.send(fail_silently=True)



from main.crm_integration import send_lead_to_crm


def _notify_property_enquiry(enquiry, label='Property'):
    """
    Send a saved PropertyEnquiry to the CRM, then email admin + client.
    Never raises — the lead is already saved, so the visitor always sees success.
    """
    try:
        if not send_lead_to_crm(enquiry):
            logger.warning('CRM not delivered for %s enquiry %s', label, enquiry.pk)
    except Exception:
        logger.exception('CRM integration error for %s enquiry %s', label, enquiry.pk)

    for sender, kind in (
        (_send_property_admin_email, 'admin'),
        (_send_property_client_email, 'client'),
    ):
        try:
            sender(enquiry)
        except Exception as exc:
            logger.error('%s enquiry %s email failed: %s', label, kind, exc)




def _handle_landing_enquiry(request, *, property_obj, source, page_title, redirect_url):
    """
    Shared POST handling for every project landing page.

    Saves a PropertyEnquiry (linked to the property if one exists, otherwise
    just tagged with the page name and URL), sends it to the CRM and emails.

    Returns (form, response). If response is not None, return it from the view.
    """
    form = PropertyEnquiryForm(request.POST)

    if not form.is_valid():
        messages.error(request, 'Please correct the highlighted fields and try again.')
        return form, None

    enquiry = form.save(commit=False)
    enquiry.property = property_obj          # may be None — that's fine now
    enquiry.source = source
    enquiry.page_title = page_title
    enquiry.page_url = f'{SITE_URL}{request.path}'
    enquiry.save()

    _notify_property_enquiry(enquiry, page_title)

    messages.success(
        request,
        'Thank you. Your enquiry has been received — our team will '
        'be in touch within 24 hours.'
    )
    return form, redirect(redirect_url)


# ─────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────
def _audit_seo(property_obj, title, description):
    """
    Guarantee the final strings sit inside the display windows, and log which
    property is at fault when an admin-entered meta field is out of range —
    otherwise a bad meta_title silently ships and you only find it in GSC
    weeks later.

    Returns (title, description, report).
    """
    report = {}

    if len(title) > TITLE_MAX:
        logger.warning(
            'SEO: meta_title %d chars (max %d) on property #%s "%s" — trimmed',
            len(title), TITLE_MAX, property_obj.pk, property_obj.title,
        )
        title = title[:TITLE_MAX].rsplit(' ', 1)[0].rstrip(' -–—|,')

    if len(description) > DESC_MAX:
        logger.warning(
            'SEO: meta_description %d chars (max %d) on property #%s — trimmed',
            len(description), DESC_MAX, property_obj.pk,
        )
        description = description[:DESC_MAX - 3].rsplit(' ', 1)[0].rstrip('.,;:') + '...'
    elif len(description) < DESC_MIN:
        logger.warning(
            'SEO: meta_description only %d chars (min %d) on property #%s — '
            'add a longer description in the admin',
            len(description), DESC_MIN, property_obj.pk,
        )

    report = {
        'title_len': len(title),
        'title_max': TITLE_MAX,
        'title_ok': len(title) <= TITLE_MAX,
        'description_len': len(description),
        'description_min': DESC_MIN,
        'description_max': DESC_MAX,
        'description_ok': DESC_MIN <= len(description) <= DESC_MAX,
    }
    return title, description, report


def _absolute(url):
    """OG images and JSON-LD must be absolute — relative paths get ignored."""
    if not url:
        return None
    if url.startswith(('http://', 'https://')):
        return url
    return f"{SITE_URL}/{url.lstrip('/')}"


def _gallery(property_obj):
    """Cover first, then gallery images, de-duplicated."""
    urls, seen = [], set()
    for candidate in [property_obj.cover_image] + [
        img.image_url for img in getattr(property_obj, 'prefetched_images', [])
    ]:
        if candidate and candidate not in seen:
            seen.add(candidate)
            urls.append(candidate)
    return urls


def _build_schema(property_obj, canonical, images):
    """
    JSON-LD assembled in Python, not hand-written in the template. A title or
    description containing a quote or an apostrophe silently breaks
    template-built JSON-LD; json.dumps escapes it correctly.
    """
    city = property_obj.city.name
    district = property_obj.district.name

    breadcrumbs = {
        '@context': 'https://schema.org',
        '@type': 'BreadcrumbList',
        'itemListElement': [
            {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': f'{SITE_URL}/'},
            {'@type': 'ListItem', 'position': 2, 'name': 'Properties',
             'item': f'{SITE_URL}/properties/'},
            {'@type': 'ListItem', 'position': 3, 'name': city,
             'item': f'{SITE_URL}{_city_path(property_obj.city.slug)}'},
            {'@type': 'ListItem', 'position': 4, 'name': property_obj.title, 'item': canonical},
        ],
    }

    listing = {
        '@context': 'https://schema.org',
        '@type': 'Product',
        'name': property_obj.title,
        'url': canonical,
        'image': [_absolute(u) for u in images[:6]],
        'description': strip_tags(property_obj.description or '')[:500],
        'brand': {'@type': 'Brand', 'name': property_obj.developer_company.name},
        'category': property_obj.property_type.name if property_obj.property_type else 'Real Estate',
    }

    price = property_obj.compare_starting_price
    if price:
        listing['offers'] = {
            '@type': 'AggregateOffer',
            'priceCurrency': 'AED',
            'lowPrice': float(price),
            'availability': 'https://schema.org/InStock',
            'url': canonical,
            'seller': {'@type': 'RealEstateAgent', 'name': BRAND},
        }

    if property_obj.latitude and property_obj.longitude:
        listing['additionalProperty'] = [{
            '@type': 'PropertyValue', 'name': 'Location',
            'value': f'{district}, {city}',
        }]

    payload = json.dumps([breadcrumbs, listing], ensure_ascii=False)
    # A description containing "</script>" would otherwise close the tag early.
    return payload.replace('</', r'<\/')


# ─────────────────────────────────────────
# VIEW
# ─────────────────────────────────────────
def property_detail(request, slug):
    """
    Slug is `district/city/title` and contains slashes, so the URL routing
    here is the re_path catch-all and MUST stay last in urls.py.
    """

    # Remove accidental trailing slash captured inside slug
    clean_slug = slug.rstrip('/')

    # Force one canonical URL format (trailing slash)
    canonical_path = f'/properties/{clean_slug}/'

    if request.path != canonical_path:
        return redirect(canonical_path, permanent=True)

    property_obj = get_object_or_404(
        Property.objects
        .filter(is_active=True)
        .select_related(
            'developer_company', 'city', 'district',
            'property_status', 'sales_status', 'property_type',
        )
        .prefetch_related(
            Prefetch('images', queryset=PropertyImage.objects.order_by('order'),
                     to_attr='prefetched_images'),
            'facilities',
            Prefetch('grouped_apartments',
                     queryset=GroupedApartment.objects.filter(is_active=True)
                     .order_by('no_of_bedrooms', 'min_price')),
            Prefetch('payment_plans',
                     queryset=PaymentPlan.objects.filter(is_active=True)
                     .prefetch_related('values')),
        ),
        slug=clean_slug,
    )

    # "Back to results" link. startswith('/') is NOT enough — "//evil.com" is a
    # protocol-relative URL that passes that check and redirects off-site.
    return_url = request.GET.get('return', '')
    if not url_has_allowed_host_and_scheme(
        url=return_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return_url = None

    # F() — read-then-write loses counts when two people load the page at once.
    Property.objects.filter(pk=property_obj.pk).update(view_count=F('view_count') + 1)

    # ── Enquiry ──
    enquiry_form = PropertyEnquiryForm()

    if request.method == 'POST':
        enquiry_form = PropertyEnquiryForm(request.POST)
        if enquiry_form.is_valid():
            enquiry = enquiry_form.save(commit=False)
            enquiry.property = property_obj
            enquiry.source = 'Property Detail'
            enquiry.save()

            # for sender, label in (
            #     (_send_property_admin_email, 'admin'),
            #     (_send_property_client_email, 'client'),
            # ):
            #     try:
            #         sender(enquiry)
            #     except Exception as exc:
            #         logger.error('Property enquiry %s email failed: %s', label, exc)

            _notify_property_enquiry(enquiry, 'Property Detail')

            messages.success(
                request,
                'Thank you. Your enquiry has been received — our team will '
                'be in touch within 24 hours.'
            )
            return redirect('properties:property_detail', slug=slug)

        messages.error(request, 'Please correct the highlighted fields and try again.')

    related_properties = (
        Property.objects
        .filter(is_active=True, district=property_obj.district)
        .exclude(pk=property_obj.pk)
        .exclude(slug=ELLINGTON_PROPERTY_SLUG)
        .select_related('developer_company', 'city', 'district', 'property_status')
        .prefetch_related(
            Prefetch('images', queryset=PropertyImage.objects.order_by('order'),
                     to_attr='prefetched_images'),
            'grouped_apartments',
        )
        .order_by('-created_at')[:4]
    )
    if len(related_properties) < 4:      # widen to the city if the area is thin
        related_properties = (
            Property.objects
            .filter(is_active=True, city=property_obj.city)
            .exclude(pk=property_obj.pk)
            .exclude(slug=ELLINGTON_PROPERTY_SLUG)
            .select_related('developer_company', 'city', 'district', 'property_status')
            .prefetch_related(
                Prefetch('images', queryset=PropertyImage.objects.order_by('order'),
                         to_attr='prefetched_images'),
                'grouped_apartments',
            )
            .order_by('-created_at')[:4]
        )

    images = _gallery(property_obj)
    canonical = f'{SITE_URL}/properties/{property_obj.slug}/'

    # ── SEO ──
    district = property_obj.district.name
    city = property_obj.city.name
    developer = property_obj.developer_company.name

    if property_obj.meta_title:
        meta_title = _pick([property_obj.meta_title, property_obj.title])
    else:
        meta_title = _pick([
            f'{property_obj.title} {city} | {BRAND}',
            f'{property_obj.title} | {district}, {city}',
            f'{property_obj.title} | {district}',
            f'{property_obj.title} | {BRAND}',
            property_obj.title,
        ])

    price = property_obj.compare_starting_price
    price_str = f'AED {int(price):,}' if price else 'price on request'
    status = property_obj.property_status.name.lower() if property_obj.property_status else 'residential'

    meta_description = _describe(
        property_obj.meta_description or (
            f'{property_obj.title} is a {status} development by {developer} '
            f'in {district}, {city}. Discover luxury residences, modern amenities, '
            f'investment opportunities and flexible payment plans. Starting from {price_str}.'
        ),
        filler=f'Contact {BRAND} for latest availability.'
    )

    # Final guarantee — nothing leaves this view outside the display windows.
    meta_title, meta_description, seo_report = _audit_seo(
        property_obj, meta_title, meta_description
    )

    return render(request, 'property_detail.html', {
        'property': property_obj,
        'images': images,
        'enquiry_form': enquiry_form,
        'related_properties': related_properties,
        'return_url': return_url,
        'default_plan': property_obj.compare_default_payment_plan,

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': canonical,
        'robots': ('index, follow' if property_obj.slug == ELLINGTON_PROPERTY_SLUG
                   else 'index, follow, max-image-preview:large, max-snippet:-1'),
        'og_type': 'article',
        'og_image': _absolute(images[0] if images else None),
        'schema_json': _build_schema(property_obj, canonical, images),
        # Visible only when DEBUG is on — see the badge in property_detail.html
        'seo_report': seo_report if settings.DEBUG else None,
    })









# -----------------------------------------property detail----------------------------------------------------


from django.core.paginator import Paginator
from django.db.models.functions import ExtractYear

STATUS_READY = 'ready'
STATUS_OFFPLAN = 'off-plan'


# =========================================================================
#  READY PROPERTIES
# =========================================================================


def ready_properties(request, page=None):
    """Completed, move-in-ready properties."""

    # ?page=N  ->  /properties/ready/page/N/  (301)
    query_page = request.GET.get('page', '').strip()
    if page is None and query_page:
        rest = request.GET.copy()
        rest.pop('page', None)
        if query_page.isdigit() and int(query_page) > 1:
            target = f'/properties/ready/page/{int(query_page)}/'
        else:
            target = '/properties/ready/'
        rest = {k: v for k, v in rest.items() if v.strip()}
        if rest:
            target += f'?{urlencode(rest)}'
        return redirect(f'{SITE_URL}{target}', permanent=True)

    # /page/1/ -> /properties/ready/
    if page is not None and page <= 1:
        rest = {k: v for k, v in request.GET.items() if v.strip()}
        target = '/properties/ready/' + (f'?{urlencode(rest)}' if rest else '')
        return redirect(f'{SITE_URL}{target}', permanent=True)

    bounce = _clean_url(request)
    if bounce:
        return bounce

    scope = _base_qs(STATUS_READY)
    active = _read(request)
    qs = _filtered(scope, active)

    paginator = Paginator(qs, PAGE_SIZE)
    page_obj = paginator.get_page(page or 1)
    current_page = page_obj.number

    # page beyond last -> redirect to the real last page
    if page and page != current_page:
        target = (f'/properties/ready/page/{current_page}/'
                  if current_page > 1 else '/properties/ready/')
        return redirect(f'{SITE_URL}{target}', permanent=True)

    facets = _facets(scope, active)

    location = ' in Dubai & the UAE'
    if active['city']:
        name = facets['cities'].filter(slug=active['city']).values_list('name', flat=True).first()
        if name:
            location = f' in {name}'

    page_tag = f' | Page {current_page}' if current_page > 1 else ''

    meta_title = _pick([
        f'Ready Properties for Sale{location}{page_tag} | {BRAND}',
        f'Ready Properties for Sale{location}{page_tag} | Spacesmith',
        f'Ready Properties{location}{page_tag} | Spacesmith',
        f'Ready Properties{location}{page_tag}',
    ])

    meta_description = _describe(
        f'Browse {paginator.count} ready, completed properties{location} '
        f'available for immediate handover — apartments, villas and penthouses.',
        filler='Book a viewing this week.',
    )
    if current_page > 1:
        meta_description = f'Page {current_page} — {meta_description}'[:160]

    canonical_params = {k: active[k] for k in INDEXABLE_FACETS if active[k]}
    index = any(active[k] for k in FILTER_KEYS if k not in INDEXABLE_FACETS)

    def url_for(target_page=None):
        base = (f'{SITE_URL}/properties/ready/page/{target_page}/'
                if target_page and target_page > 1
                else f'{SITE_URL}/properties/ready/')
        return base + (f'?{urlencode(canonical_params)}' if canonical_params else '')

    return render(request, 'ready_properties.html', {
        'page_obj': page_obj,
        'properties': page_obj.object_list,
        'total_count': paginator.count,
        'page_range': paginator.get_elided_page_range(current_page, on_each_side=1, on_ends=1),
        'querystring': urlencode({k: v for k, v in active.items() if v}),

        **facets,

        'active_city': active['city'],
        'active_district': active['district'],
        'active_type': active['type'],
        'active_developer': active['developer'],
        'active_unit_type': active['unit_type'],
        'active_bedrooms': active['bedrooms'],
        'active_price_min': active['price_min'],
        'active_price_max': active['price_max'],
        'active_sort': active['sort'] or DEFAULT_SORT,
        'active_search': active['q'],
        'has_filters': any(active.values()),

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': url_for(current_page),
        'robots': 'noindex, follow' if index else
                  'index, follow, max-image-preview:large, max-snippet:-1',
        'rel_prev': url_for(page_obj.previous_page_number()) if page_obj.has_previous() else None,
        'rel_next': url_for(page_obj.next_page_number()) if page_obj.has_next() else None,
    })

# =========================================================================
#  OFF-PLAN PROPERTIES
# =========================================================================

# =========================================================================
# OFF-PLAN PROPERTIES
# =========================================================================


def offplan_properties(request, city=None, page=None):
    """Pre-launch and under-construction developments."""

    # ---------------------------------------------------------
    # OLD QUERY URL → CLEAN SEO URL
    # ---------------------------------------------------------
    query_city = request.GET.get('city', '').strip()
    query_page = request.GET.get('page', '').strip()

    if not city and query_city:
        redirect_params = request.GET.copy()

        # city and page are moved into the URL path
        redirect_params.pop('city', None)
        redirect_params.pop('page', None)

        if query_page.isdigit() and int(query_page) > 1:
            target = f'/properties/off-plan/{query_city}/page/{int(query_page)}/'
        else:
            target = f'/properties/off-plan/{query_city}/'

        if redirect_params:
            target += f'?{urlencode(redirect_params)}'

        return redirect(
            f'{SITE_URL}{target}',
            permanent=True,
        )

    # ---------------------------------------------------------
    # EXISTING CLEAN URL
    # ---------------------------------------------------------
    bounce = _clean_url(request)
    if bounce:
        return bounce

    scope = _base_qs(STATUS_OFFPLAN)

    # ---------------------------------------------------------
    # URL PARAMS
    # ---------------------------------------------------------
    params = request.GET.copy()

    if city:
        params['city'] = city

    if page:
        params['page'] = page

    request.GET = params
    # ---------------------------------------------------------
    # READ FILTERS
    # ---------------------------------------------------------
    active = _read(request)
    qs = _filtered(scope, active)

    # ---------------------------------------------------------
    # HANDOVER YEAR
    # ---------------------------------------------------------
    handover = request.GET.get('handover', '').strip()

    if handover.isdigit():
        qs = qs.filter(
            delivery_date__year=int(handover)
        )

    # ---------------------------------------------------------
    # PAGINATION
    # ---------------------------------------------------------
    paginator = Paginator(qs, PAGE_SIZE)

    current_page = request.GET.get('page', 1)

    try:
        current_page = int(current_page)
    except (TypeError, ValueError):
        current_page = 1

    # page=1 -> clean URL
    if current_page <= 1 and request.GET.get('page'):
        clean_params = request.GET.copy()
        clean_params.pop('page', None)

        clean_url = f'{SITE_URL}/properties/off-plan/'

        if clean_params:
            clean_url += f'?{urlencode(clean_params)}'

        return redirect(clean_url)

    page_obj = paginator.get_page(current_page)
    current_page = page_obj.number

    # ---------------------------------------------------------
    # FACETS
    # ---------------------------------------------------------
    facets = _facets(scope, active)

    handover_options = (
        scope
        .annotate(_y=ExtractYear('delivery_date'))
        .values_list('_y', flat=True)
        .order_by('_y')
        .distinct()
    )

    # ---------------------------------------------------------
    # LOCATION
    # ---------------------------------------------------------
    location = ' in Dubai & the UAE'

    if active['city']:
        name = (
            facets['cities']
            .filter(slug=active['city'])
            .values_list('name', flat=True)
            .first()
        )

        if name:
            location = f' in {name}'

    page_tag = (
        f' | Page {current_page}'
        if current_page > 1
        else ''
    )

    # ---------------------------------------------------------
    # TITLE
    # ---------------------------------------------------------
    meta_title = _pick([
        f'Off-Plan Properties for Sale{location}{page_tag} | {BRAND}',
        f'Off-Plan Properties{location}{page_tag} | {BRAND}',
        f'Off-Plan Properties{location}{page_tag} | Spacesmith',
        f'Off-Plan Properties{location}{page_tag}',
    ])

    # ---------------------------------------------------------
    # DESCRIPTION
    # ---------------------------------------------------------
    meta_description = _describe(
        f'Discover {paginator.count} off-plan projects{location} with flexible '
        f'payment plans and pre-launch pricing from leading UAE developers.',
        filler='Register for priority allocation.',
    )

    if current_page > 1:
        meta_description = (
            f'Page {current_page} — {meta_description}'
        )[:160]

    # ---------------------------------------------------------
    # CANONICAL
    # ---------------------------------------------------------
    canonical_params = {
        k: active[k]
        for k in INDEXABLE_FACETS
        if active[k]
    }

    if handover:
        canonical_params['handover'] = handover

    def url_for(target_page=None):
        params = dict(canonical_params)

        # Clean city URL
        target_city = active.get('city') or city

        if target_city:
            base_url = f'{SITE_URL}/properties/off-plan/{target_city}/'
        else:
            base_url = f'{SITE_URL}/properties/off-plan/'

        # Clean pagination URL
        if target_page and target_page > 1 and target_city:
            base_url = (
                f'{SITE_URL}/properties/off-plan/'
                f'{target_city}/page/{target_page}/'
            )

        if params:
            # city is already in the path
            params.pop('city', None)

            if params:
                return f'{base_url}?{urlencode(params)}'

        return base_url

    # ---------------------------------------------------------
    # QUERY STRING
    # ---------------------------------------------------------
    querystring_parts = {
        k: v
        for k, v in active.items()
        if v
    }

    if handover:
        querystring_parts['handover'] = handover

    # ---------------------------------------------------------
    # ROBOTS
    # ---------------------------------------------------------
    index = (
        bool(handover)
        or any(
            active[k]
            for k in FILTER_KEYS
            if k not in INDEXABLE_FACETS
        )
    )

    robots = (
        'index, follow'
        if index
        else 'index, follow, max-image-preview:large, max-snippet:-1'
    )

    # ---------------------------------------------------------
    # RESPONSE
    # ---------------------------------------------------------
    return render(
        request,
        'offplan_properties.html',
        {
            'page_obj': page_obj,
            'properties': page_obj.object_list,
            'total_count': paginator.count,

            'page_range': paginator.get_elided_page_range(
                current_page,
                on_each_side=1,
                on_ends=1,
            ),

            'querystring': urlencode(querystring_parts),

            **facets,

            'handover_options': handover_options,

            'active_city': active['city'],
            'active_district': active['district'],
            'active_type': active['type'],
            'active_developer': active['developer'],
            'active_unit_type': active['unit_type'],
            'active_bedrooms': active['bedrooms'],
            'active_handover': handover,
            'active_price_min': active['price_min'],
            'active_price_max': active['price_max'],
            'active_sort': active['sort'] or DEFAULT_SORT,
            'active_search': active['q'],

            'has_filters': (
                bool(handover)
                or any(active.values())
            ),

            'meta_title': meta_title,
            'meta_description': meta_description,

            'canonical': url_for(current_page),

            'robots': robots,

            'rel_prev': (
                url_for(page_obj.previous_page_number())
                if page_obj.has_previous()
                else None
            ),

            'rel_next': (
                url_for(page_obj.next_page_number())
                if page_obj.has_next()
                else None
            ),
        }
    )


#-------------------------------------------------- developer list and detail----------------------------------------------------------

"""
properties/views.py — DEVELOPERS

Drop-in replacement for the existing developer_list / developer_detail /
developer_detail_redirect block. Reuses SITE_URL, BRAND, PAGE_SIZE, _pick and
_describe from the top of views.py — don't redefine them.

Needs at the top of views.py (the areas section already adds most of these):

    import json
    from django.db.models import Min
    from django.db.models.functions import ExtractYear
    from django.utils.html import strip_tags
"""

import json

from django.core.paginator import Paginator
from django.db.models import Count, Min, Prefetch, Q
from django.db.models.functions import ExtractYear
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.html import strip_tags
import re

from properties.models import (
    DeveloperCompany,
    District,
    GroupedApartment,
    Property,
    PropertyImage,
)

DEVELOPERS_URL = f'{SITE_URL}/properties/developers/'


# ─────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────
def _dev_json_ld(payload):
    """Serialise in Python. A developer name with an apostrophe silently
    breaks template-written JSON-LD; json.dumps escapes it correctly."""
    return json.dumps(payload, ensure_ascii=False).replace('</', r'<\/')


def _logo_url(developer):
    """The logo field holds either an upload or a full URL, depending on how
    the record was created — handle both rather than assuming."""
    if not developer.logo:
        return None
    raw = str(developer.logo)
    return raw if raw.startswith('http') else developer.logo.url


def _developer_copy(developer, count, area_names, low_price, offplan, ready):
    """
    Fallback body copy when a developer has no admin-written description.

    A developer page with a logo, a grid and two sentences is the classic thin
    page — nothing for Google to rank on and nothing for a buyer to read. These
    paragraphs are assembled from this developer's real inventory, so two
    developer pages never read identically; boilerplate repeated across forty
    profiles is its own duplicate-content problem.
    """
    name = developer.name

    mix = []
    if offplan:
        mix.append(f'{offplan} off-plan project{"" if offplan == 1 else "s"}')
    if ready:
        mix.append(f'{ready} ready propert{"y" if ready == 1 else "ies"}')
    mix_line = ' and '.join(mix) if mix else f'{count} active listings'

    if area_names:
        shown = ', '.join(area_names[:4])
        area_line = (
            f'Their current portfolio with us spans {shown}'
            + (f' and {len(area_names) - 4} other communities' if len(area_names) > 4 else '')
        )
    else:
        area_line = 'Their current portfolio with us spans several Dubai communities'

    price_line = (
        f'Entry pricing across their live projects starts from '
        f'AED {int(low_price):,}'
        if low_price else
        'Pricing is quoted per project and moves with launch phase and unit availability'
    )

    return [
        f'{name} is one of the developers {BRAND} works with across Dubai and the '
        f'wider UAE. We currently list {count} propert'
        f'{"y" if count == 1 else "ies"} from this developer, covering {mix_line}.',

        f'{area_line}. {price_line}, though the figure that matters is the one on '
        f'the specific unit — floor, view, layout and payment structure move the '
        f'final number more than the headline does.',

        f'Off-plan releases from {name} are sold on construction-linked payment '
        f'plans, with buyer funds held in a RERA-supervised escrow account and '
        f'released against verified build milestones. Ready units can be viewed, '
        f'valued and transferred at the Dubai Land Department without waiting for '
        f'a completion date. Speak to a {BRAND} advisor for the live price list, '
        f'floor plans and payment plan on any project below.',
    ]


def _developer_faqs(developer, count, area_names, low_price, years):
    name = developer.name

    faqs = [{
        'q': f'How many {name} properties are available right now?',
        'a': (f'We currently list {count} active {name} propert'
              f'{"y" if count == 1 else "ies"}. The grid below updates as new '
              f'phases release and units sell, so it always reflects live '
              f'availability rather than a fixed brochure.'),
    }]

    faqs.append({
        'q': f'What do {name} properties cost?',
        'a': (f'{name} listings start from AED {int(low_price):,} with us. Final '
              f'pricing depends on unit size, floor, view and the payment plan you '
              f'take, so ask an advisor for the current price list on a specific '
              f'project.'
              if low_price else
              f'{name} prices are quoted per project and per release phase. Contact '
              f'a {BRAND} advisor for the current price list on any of their '
              f'developments.'),
    })

    if area_names:
        faqs.append({
            'q': f'Where in Dubai does {name} build?',
            'a': (f'The {name} projects we list sit in {", ".join(area_names[:5])}. '
                  f'Each community carries its own price band, service charge and '
                  f'rental profile, so the area matters as much as the developer '
                  f'when you compare options.'),
        })

    if years:
        span = f'{years[0]}' if len(years) == 1 else f'{years[0]} and {years[-1]}'
        faqs.append({
            'q': f'When do {name} projects hand over?',
            'a': (f'Handovers on the {name} projects we list are scheduled between '
                  f'{span}. Dates are set by the developer and registered with the '
                  f'Dubai Land Department; we confirm the current schedule before '
                  f'you reserve.'),
        })

    faqs.append({
        'q': f'Is buying off-plan from {name} safe?',
        'a': (f'Off-plan sales in Dubai are regulated by RERA. Payments go into a '
              f'project escrow account rather than to the developer directly, and '
              f'are released against construction milestones verified by an '
              f'appointed consultant. We check a project\u2019s escrow registration '
              f'and current build progress before recommending it.'),
    })

    return faqs


# ─────────────────────────────────────────
# DEVELOPERS — directory
# ─────────────────────────────────────────
def developer_list(request):
    """
    Directory of partner developers with a live, active-property count.
    Paginated — 20 developers per page.
    """

    search = request.GET.get('q', '').strip()

    developers = (
        DeveloperCompany.objects
        .filter(is_active=True)
        .annotate(
            prop_count=Count(
                'properties',
                filter=Q(properties__is_active=True)
            ),
            dev_priority=_developer_priority_annotation(),
        )
        .order_by(
            'dev_priority',
            '-prop_count',
            'name'
        )
    )

    # Search
    if search:
        developers = developers.filter(
            name__icontains=search
        )

    # Convert to list so your existing logo/image behaviour stays exactly the same
    developers = list(developers)

    # ── TOTAL COUNTS ──
    total_count = len(developers)

    total_properties = sum(
        d.prop_count for d in developers
    )

    with_stock = sum(
        1 for d in developers
        if d.prop_count
    )

    # ─────────────────────────────────────────
    # PAGINATION
    # ─────────────────────────────────────────

    paginator = Paginator(
        developers,
        15
    )

    page_number = request.GET.get('page', 1)

    developers_page = paginator.get_page(page_number)

    # ── SEO ──
    if search:
        meta_title = _pick([
            f'“{search}” Developers in Dubai | {BRAND}',
            f'“{search}” Developers in Dubai | Spacesmith',
            f'“{search}” Developers | Spacesmith',
        ])

        meta_description = _describe(
            f'{total_count} developer'
            f'{"" if total_count == 1 else "s"} matching '
            f'“{search}” in Dubai and the UAE, with '
            f'{total_properties} live project'
            f'{"" if total_properties == 1 else "s"} listed.',
            filler=f'Compare payment plans and handover dates with {BRAND}.',
        )

    else:
        meta_title = _pick([
            f'Property Developers in Dubai & the UAE | {BRAND}',
            f'Property Developers in Dubai | {BRAND}',
            f'Dubai Property Developers | {BRAND}',
            f'Property Developers in Dubai | Spacesmith',
        ])

        meta_description = _describe(
            f'Browse {total_count} property developers building across Dubai '
            f'and the UAE, with {total_properties} live projects listed.',
            filler='Compare delivery records, payment plans and handover dates.',
        )

    # ── SCHEMA ──
    schema = [
        {
            '@context': 'https://schema.org',
            '@type': 'BreadcrumbList',
            'itemListElement': [
                {
                    '@type': 'ListItem',
                    'position': 1,
                    'name': 'Home',
                    'item': f'{SITE_URL}/',
                },
                {
                    '@type': 'ListItem',
                    'position': 2,
                    'name': 'Properties',
                    'item': f'{SITE_URL}/properties/',
                },
                {
                    '@type': 'ListItem',
                    'position': 3,
                    'name': 'Developers',
                    'item': DEVELOPERS_URL,
                },
            ],
        },
        {
            '@context': 'https://schema.org',
            '@type': 'ItemList',
            'name': 'Property developers in Dubai and the UAE',
            'numberOfItems': total_count,
            'itemListElement': [
                {
                    '@type': 'ListItem',
                    'position': i,
                    'name': d.name,
                    'url': f'{DEVELOPERS_URL}{d.slug}/',
                }
                for i, d in enumerate(
                    developers_page,
                    start=((developers_page.number - 1) * paginator.per_page) + 1
                )
            ],
        },
    ]

    return render(
        request,
        'developer_list.html',
        {
            # Developers for current page
            'developers': developers_page,

            # Overall statistics
            'total_count': total_count,
            'total_properties': total_properties,
            'with_stock': with_stock,

            # Search
            'active_search': search,

            # Pagination
            'page_obj': developers_page,
            'paginator': paginator,

            # SEO
            'meta_title': meta_title,
            'meta_description': meta_description,
            'canonical': DEVELOPERS_URL,

            'robots': (
                'index, follow'
                if search or developers_page.number > 1
                else 'index, follow, max-image-preview:large, max-snippet:-1'
            ),

            'schema_json': _dev_json_ld(schema),
        }
    )


# ─────────────────────────────────────────
# DEVELOPERS — profile + their properties
# ─────────────────────────────────────────


def developer_detail(request, slug, page=1):
    """
    A developer's profile plus a paginated grid of their active properties.

    Page 1 stays indexable; page 2+ goes index and the canonical points at
    the un-paginated profile. Pagination is a navigation aid, not a set of
    distinct landing pages.
    """
    developer = get_object_or_404(DeveloperCompany, slug=slug, is_active=True)

    base_url = f'{DEVELOPERS_URL}{developer.slug}/'

    # ── LEGACY ?page=N → CLEAN /page/N/ ─────────────────────
        
    page_param = request.GET.get('page', '').strip()

    if page_param.isdigit() and int(page_param) > 1:
        return redirect(
            f'{base_url}page/{page_param}/',
            permanent=True
        )
    # ── LEGACY ?page=N → CLEAN /page/N/ ─────────────────────

        # /page/1/ -> clean profile URL
    if page <= 1 and request.path.endswith('/page/1/'):
        return redirect(base_url, permanent=True)

    # Legacy ?page=N -> /page/N/
    page_param = request.GET.get('page', '').strip()
    if page_param.isdigit() and int(page_param) > 1:
        return redirect(f'{base_url}page/{page_param}/', permanent=True)



    qs = (
        Property.objects
        .filter(
            is_active=True,
            developer_company=developer
        )
        .exclude(slug=ELLINGTON_PROPERTY_SLUG)
        .select_related(
            'city',
            'district',
            'property_status',
            'sales_status',
            'property_type',
        )
        .prefetch_related(
            Prefetch(
                'images',
                queryset=PropertyImage.objects.order_by('order'),
                to_attr='prefetched_images',
            ),
            Prefetch(
                'grouped_apartments',
                queryset=GroupedApartment.objects.filter(is_active=True),
            ),
        )
        .order_by('-created_at')
    )

    paginator = Paginator(qs, PAGE_SIZE)
    page_obj = paginator.get_page(page)
    current_page = page_obj.number

    # Beyond last page -> real last page
    if page > 1 and page != current_page:
        target = base_url + (f'page/{current_page}/' if current_page > 1 else '')
        return redirect(target, permanent=True)

    page = current_page

    # ── Portfolio stats — these drive the copy, the FAQs and the schema ──
    total = paginator.count
    low_price = qs.aggregate(low=Min('price'))['low']
    offplan_count = qs.filter(property_status__slug='off-plan').count()
    ready_count = qs.filter(property_status__slug='ready').count()

    areas = list(
        District.objects
        .filter(is_active=True, properties__in=qs.values('pk'))
        .annotate(prop_count=Count('properties',
                                   filter=Q(properties__developer_company=developer,
                                            properties__is_active=True)))
        .order_by('-prop_count', 'name').distinct()[:8]
    )
    area_names = [a.name for a in areas]

    years = list(
        qs.exclude(delivery_date__isnull=True)
        .annotate(_y=ExtractYear('delivery_date'))
        .values_list('_y', flat=True).order_by('_y').distinct()
    )

    # admin_copy = (developer.description or '').strip()
    # dev_paragraphs = (
    #     [p.strip() for p in strip_tags(admin_copy).split('\n') if p.strip()]
    #     if admin_copy else
    #     _developer_copy(developer, total, area_names, low_price,
    #                     offplan_count, ready_count)
    # )
    # faqs = _developer_faqs(developer, total, area_names, low_price, years)

    admin_copy = strip_tags(developer.description or '').strip()
    # Guard against junk data (stray dots, empty tags, whitespace-only fields) —
    # content with no real words isn't usable copy, so fall back to the
    # generated paragraphs/description instead of shipping "." as a meta tag.
    has_real_copy = bool(re.search(r'[A-Za-z]{3,}', admin_copy))

    dev_paragraphs = (
        [p.strip() for p in admin_copy.split('\n') if p.strip()]
        if has_real_copy else
        _developer_copy(developer, total, area_names, low_price, offplan_count, ready_count)
    )
    faqs = _developer_faqs(developer, total, area_names, low_price, years)

    # Other developers — internal links so the page passes authority on
    # instead of dead-ending at the pagination.
    siblings = (
        DeveloperCompany.objects
        .filter(is_active=True)
        .exclude(pk=developer.pk)
        .annotate(prop_count=Count('properties', filter=Q(properties__is_active=True)),
                  dev_priority=_developer_priority_annotation(),
                  )
        .filter(prop_count__gt=0)
        .order_by('dev_priority', '-prop_count', 'name')[:8]
    )

    base_url = f'{DEVELOPERS_URL}{developer.slug}/'
    page_tag = f' | Page {page}' if page > 1 else ''

    # ── SEO ──
    meta_title = _pick([
        f'{developer.name} Properties Sale in Dubai{page_tag}|{BRAND}',
        f'{developer.name} Properties in Dubai{page_tag}|{BRAND}',
        f'{developer.name} Properties in Dubai{page_tag}|Spacesmith',
        f'{developer.name} Properties{page_tag}|Spacesmith',
        f'{developer.name} Properties for Sale{page_tag}',
    ])

    price_bit = f' from AED {int(low_price):,}' if low_price else ''
    meta_description = _describe(
        admin_copy if has_real_copy else (
            f'Browse {total} propert{"y" if total == 1 else "ies"} by '
            f'{developer.name} in Dubai{price_bit} — off-plan and ready homes '
            f'with payment plans.'
        ),
        filler=f'Floor plans, pricing and availability from {BRAND}.',
    )
    if page > 1:
        meta_description = _describe(f'Page {page} \u2014 {meta_description}')

    canonical = base_url + (f'page/{page}/' if page > 1 else '')

    def url_for(target_page):
        return base_url + (f'page/{target_page}/' if target_page > 1 else '')

    schema = [
        {
            '@context': 'https://schema.org',
            '@type': 'BreadcrumbList',
            'itemListElement': [
                {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': f'{SITE_URL}/'},
                {'@type': 'ListItem', 'position': 2, 'name': 'Properties',
                 'item': f'{SITE_URL}/properties/'},
                {'@type': 'ListItem', 'position': 3, 'name': 'Developers',
                 'item': DEVELOPERS_URL},
                {'@type': 'ListItem', 'position': 4, 'name': developer.name,
                 'item': base_url},
            ],
        },
        {
            '@context': 'https://schema.org',
            '@type': 'Organization',
            'name': developer.name,
            'url': base_url,
            'description': strip_tags(dev_paragraphs[0])[:300],
            **({'logo': _logo_url(developer)} if _logo_url(developer) else {}),
            **({'sameAs': [developer.website]} if getattr(developer, 'website', '') else {}),
            'areaServed': {'@type': 'Country', 'name': 'United Arab Emirates'},
        },
        {
            '@context': 'https://schema.org',
            '@type': 'FAQPage',
            'mainEntity': [
                {'@type': 'Question', 'name': f['q'],
                 'acceptedAnswer': {'@type': 'Answer', 'text': f['a']}}
                for f in faqs
            ],
        },
    ]

    return render(request, 'developer_detail.html', {
        'developer': developer,
        'logo_url': _logo_url(developer),
        'dev_paragraphs': dev_paragraphs,
        'faqs': faqs,
        'areas': areas,
        'siblings': siblings,

        'page_obj': page_obj,
        'properties': page_obj.object_list,
        'total_count': total,
        'offplan_count': offplan_count,
        'ready_count': ready_count,
        'low_price': low_price,
        'area_count': len(areas),
        'page_range': paginator.get_elided_page_range(page, on_each_side=1, on_ends=1),

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': canonical,
        'robots': ('index, follow, max-image-preview:large, max-snippet:-1'
                   if page == 1 else 'index, follow'),
        'rel_prev': url_for(page_obj.previous_page_number()) if page_obj.has_previous() else None,
        'rel_next': url_for(page_obj.next_page_number()) if page_obj.has_next() else None,
        'schema_json': _dev_json_ld(schema),
    })


def developer_detail_redirect(request, slug):
    """Permanently redirect legacy /developers/<slug>/N/A/ URLs to the profile."""
    return redirect(
        'properties:developer_detail',
        slug=slug,
        permanent=True,
    )





# ----------------------------------------------------------area------------------------------------------------------

import json

from django.core.paginator import Paginator
from django.db.models import Count, Min, Prefetch, Q
from django.db.models.functions import ExtractYear
from django.shortcuts import get_object_or_404, render
from django.utils.html import strip_tags
from urllib.parse import urlencode

from properties.models import District, Property, PropertyImage, PropertyStatus

AREAS_URL = f'{SITE_URL}/properties/areas/'


# ─────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────
def _json_ld(payload):
    """
    Serialise in Python, never in the template. An area name or description
    containing an apostrophe or a quote silently breaks hand-written JSON-LD;
    json.dumps escapes it. The `</` swap stops a description containing
    "</script>" from closing the tag early.
    """
    return json.dumps(payload, ensure_ascii=False).replace('</', r'<\/')


def _cover_map(district_ids):
    """
    One query for the whole directory instead of one per card.

    Ordered by district then newest, so the first row seen for each district
    is its newest property — we stop as soon as every district has a cover.
    """
    covers = {}
    if not district_ids:
        return covers

    qs = (
        Property.objects
        .filter(is_active=True, district_id__in=district_ids)
        .prefetch_related(
            Prefetch('images', queryset=PropertyImage.objects.order_by('order'),
                     to_attr='prefetched_images')
        )
        .order_by('district_id', '-created_at')
    )
    target = len(district_ids)
    for prop in qs:
        if prop.district_id not in covers:
            covers[prop.district_id] = prop.cover_image
            if len(covers) == target:
                break
    return covers


def _area_copy(district, count, low_price, developer_count, offplan, ready):
    """
    Fallback body copy when an area has no admin-written description.

    Thin-content pages are the single most common reason an area page never
    ranks: a heading, a grid of cards and nothing else gives Google almost
    nothing to index. These paragraphs are built from real data for THIS
    area, so no two area pages read identically — boilerplate repeated across
    fifty areas is its own duplicate-content problem.
    """
    city = district.city.name
    name = district.name

    price_line = (
        f'Prices in {name} currently start from AED {int(low_price):,}'
        if low_price else
        f'Pricing in {name} varies by developer, unit type and handover date'
    )

    mix = []
    if offplan:
        mix.append(f'{offplan} off-plan project{"" if offplan == 1 else "s"}')
    if ready:
        mix.append(f'{ready} ready propert{"y" if ready == 1 else "ies"}')
    mix_line = ' and '.join(mix) if mix else f'{count} active listings'

    return [
        f'{name} is one of {city}\u2019s established residential addresses, with '
        f'{count} propert{"y" if count == 1 else "ies"} currently listed through '
        f'{BRAND}. The area covers {mix_line}, giving both investors and end-users '
        f'a choice between immediate handover and construction-linked payment plans.',

        f'{price_line}, and the area is served by '
        f'{developer_count} developer{"" if developer_count == 1 else "s"} on our '
        f'books. Off-plan releases in {name} are typically sold on staged plans '
        f'tied to construction milestones, with the balance due at handover, while '
        f'ready units can be viewed, valued and transferred at the Dubai Land '
        f'Department without waiting for completion.',

        f'Use the filters below to narrow listings in {name} by property type, '
        f'developer, bedroom count, price and handover, or speak to a {BRAND} '
        f'advisor for the current price list, floor plans and payment plans on any '
        f'project in the area.',
    ]


def _area_faqs(district, count, low_price, developer_names, years):
    city = district.city.name
    name = district.name

    faqs = [{
        'q': f'How many properties are available in {name}?',
        'a': (f'There {"is" if count == 1 else "are"} currently {count} active '
              f'propert{"y" if count == 1 else "ies"} listed in {name}, {city}, '
              f'covering both off-plan launches and ready units. The list below '
              f'updates as new releases and resale units come to market.'),
    }]

    faqs.append({
        'q': f'What do properties in {name} cost?',
        'a': (f'Listings in {name} start from AED {int(low_price):,}. The final '
              f'figure depends on unit size, floor, view and payment structure — '
              f'ask a {BRAND} advisor for the live price list on a specific project.'
              if low_price else
              f'Pricing in {name} is quoted per project and moves with launch '
              f'phase and unit availability. Contact a {BRAND} advisor for the '
              f'current price list on any development in the area.'),
    })

    if developer_names:
        names = ', '.join(developer_names[:5])
        faqs.append({
            'q': f'Which developers are building in {name}?',
            'a': (f'Projects currently listed in {name} come from {names}. '
                  f'Each developer sets its own payment plan and handover '
                  f'schedule, so terms differ from one project to the next.'),
        })

    if years:
        span = f'{years[0]}' if len(years) == 1 else f'{years[0]} and {years[-1]}'
        faqs.append({
            'q': f'When do off-plan projects in {name} hand over?',
            'a': (f'Off-plan handovers in {name} are scheduled between {span}. '
                  f'Handover dates are set by the developer and registered with '
                  f'the Dubai Land Department; we confirm the current schedule on '
                  f'each project before you reserve.'),
        })

    faqs.append({
        'q': f'Can a foreign buyer own property in {name}?',
        'a': (f'Freehold ownership in {city} is open to all nationalities in '
              f'designated areas. We confirm the ownership status of any {name} '
              f'project before reservation, along with the DLD fees, service '
              f'charges and registration steps that apply to your purchase.'),
    })

    return faqs


# ─────────────────────────────────────────
# AREAS — directory
# ─────────────────────────────────────────
def district_list(request):
    """
    Directory of every area that actually holds stock.

    Areas with zero active properties are excluded on purpose: linking to an
    empty area page hands Google a thin page to index and hands a visitor a
    dead end. When inventory returns, the area reappears automatically.
    """
    bounce = _clean_url(request)

    
    if bounce:
        return bounce

    search = request.GET.get('q', '').strip()

    districts = (
        District.objects
        .filter(is_active=True)
        .select_related('city')
        .annotate(prop_count=Count('properties', filter=Q(properties__is_active=True)))
        .filter(prop_count__gt=0)
        .order_by('-prop_count', 'name')
    )
    if search:
        districts = districts.filter(
            Q(name__icontains=search) | Q(city__name__icontains=search)
        )

    districts = list(districts)
    count = len(districts)
    total_properties = sum(d.prop_count for d in districts)

    covers = _cover_map([d.pk for d in districts])
    for d in districts:
        d.cover = covers.get(d.pk)

    top_areas = [d.name for d in districts[:6]]

    # ── SEO ──
    if search:
        meta_title = _pick([
            f'\u201c{search}\u201d Areas in Dubai | {BRAND}',
            f'\u201c{search}\u201d Areas in Dubai | Spacesmith',
            f'\u201c{search}\u201d Areas | Spacesmith',
        ])
        meta_description = _describe(
            f'{count} area{"" if count == 1 else "s"} matching \u201c{search}\u201d '
            f'across Dubai, with {total_properties} propert'
            f'{"y" if total_properties == 1 else "ies"} currently listed.',
            filler=f'Browse by location with {BRAND}.',
        )
    else:
        meta_title = _pick([
            f'Dubai Areas & Communities for Property Buyers | {BRAND}',
            f'Dubai Areas & Communities | {BRAND}',
            f'Dubai Areas & Communities | Spacesmith',
        ])
        meta_description = _describe(
            f'Browse {total_properties} properties across {count} Dubai areas — '
            f'from {", ".join(top_areas[:6])} and beyond.'
            if top_areas else
            f'Browse Dubai property by area and community.',
            filler=f'Compare communities, prices and handover dates with {BRAND}.',
        )

    # Search permutations canonicalise back to the clean directory and stay
    # index — the same pattern property_list / ready / off-plan already use,
    # so "?q=marina" never gets indexed as a separate thin page.
    schema = [
        {
            '@context': 'https://schema.org',
            '@type': 'BreadcrumbList',
            'itemListElement': [
                {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': f'{SITE_URL}/'},
                {'@type': 'ListItem', 'position': 2, 'name': 'Properties',
                 'item': f'{SITE_URL}/properties/'},
                {'@type': 'ListItem', 'position': 3, 'name': 'Areas', 'item': AREAS_URL},
            ],
        },
        {
            '@context': 'https://schema.org',
            '@type': 'ItemList',
            'name': 'Property areas and communities in Dubai',
            'numberOfItems': count,
            'itemListElement': [
                {'@type': 'ListItem', 'position': i, 'name': d.name,
                 'url': f'{AREAS_URL}{d.slug}/'}
                for i, d in enumerate(districts[:50], start=1)
            ],
        },
    ]

    return render(request, 'district_list.html', {
        'districts': districts,
        'total_count': count,
        'total_properties': total_properties,
        'top_areas': top_areas,
        'active_search': search,

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': AREAS_URL,
        'robots': ('index, follow' if search else
                   'index, follow, max-image-preview:large, max-snippet:-1'),
        'schema_json': _json_ld(schema),
    })


# ─────────────────────────────────────────
# AREAS — one area + its properties
# ─────────────────────────────────────────

def district_detail(request, slug, page=1):
    """
    /properties/areas/<slug>/
    /properties/areas/<slug>/page/<n>/
    """
    district = get_object_or_404(
        District.objects.select_related('city'), slug=slug, is_active=True
    )
    base_url = f'{AREAS_URL}{district.slug}/'

    rest = {k: v for k, v in request.GET.items() if k != 'page' and v.strip()}
    rest_qs = f'?{urlencode(rest)}' if rest else ''

    # /page/1/ -> clean URL
    if page <= 1 and request.path.endswith('/page/1/'):
        return redirect(base_url + rest_qs, permanent=True)

    # Legacy ?page=N -> /page/N/
    page_param = request.GET.get('page', '').strip()
    if page_param.isdigit():
        if int(page_param) > 1:
            return redirect(f'{base_url}page/{int(page_param)}/{rest_qs}', permanent=True)
        return redirect(base_url + rest_qs, permanent=True)

    bounce = _clean_url(request)
    if bounce:
        return bounce

    scope = _base_qs().filter(district=district)

    active = _read(request)
    active['city'] = ''
    active['district'] = ''

    status = request.GET.get('status', '').strip()

    qs = _filtered(scope, active)
    if status:
        qs = qs.filter(property_status__slug=status)

    has_filters = bool(status) or any(active.values())

    paginator = Paginator(qs, PAGE_SIZE)
    page_obj = paginator.get_page(page)
    current_page = page_obj.number

    # Page range-ine kazhinjal -> real last page-ilekku redirect
    if page > 1 and page != current_page:
        target = base_url + (f'page/{current_page}/' if current_page > 1 else '')
        return redirect(target + rest_qs, permanent=True)

    page = current_page

    facets = _facets(scope, active)
    facets.pop('cities', None)
    facets.pop('districts', None)

    statuses = (
        PropertyStatus.objects
        .filter(is_active=True, properties__in=scope.values('pk'))
        .order_by('name').distinct()
    )

    area_total = scope.count()
    low_price = scope.aggregate(low=Min('price'))['low']
    developer_names = list(facets['developers'].values_list('name', flat=True)[:6])
    offplan_count = scope.filter(property_status__slug='off-plan').count()
    ready_count = scope.filter(property_status__slug='ready').count()

    years = list(
        scope.exclude(delivery_date__isnull=True)
        .annotate(_y=ExtractYear('delivery_date'))
        .values_list('_y', flat=True).order_by('_y').distinct()
    )

    cover_image = _cover_map([district.pk]).get(district.pk)

    admin_copy = (getattr(district, 'description', '') or '').strip()
    area_paragraphs = (
        [p.strip() for p in admin_copy.split('\n') if p.strip()]
        if admin_copy else
        _area_copy(district, area_total, low_price, len(developer_names),
                   offplan_count, ready_count)
    )
    faqs = _area_faqs(district, area_total, low_price, developer_names, years)

    siblings = (
        District.objects
        .filter(is_active=True, city=district.city)
        .exclude(pk=district.pk)
        .annotate(prop_count=Count('properties', filter=Q(properties__is_active=True)))
        .filter(prop_count__gt=0)
        .order_by('-prop_count', 'name')[:8]
    )

    # ── SEO ──
    city = district.city.name
    name = district.name
    page_tag = f' | Page {page}' if page > 1 else ''

    meta_title = _pick([
        f'Property for Sale in {name}, {city}{page_tag} | {BRAND}',
        f'Property for Sale in {name}, {city}{page_tag} | Spacesmith',
        f'{name} Properties for Sale{page_tag} | Spacesmith',
        f'{name}, {city} Property{page_tag} | Spacesmith',
        f'{name} Property for Sale{page_tag}',
    ])

    price_bit = f' from AED {int(low_price):,}' if low_price else ''
    base_description = admin_copy or (
        f'Browse {area_total} propert{"y" if area_total == 1 else "ies"} for sale '
        f'in {name}, {city}{price_bit} — off-plan and ready homes with flexible '
        f'payment plans, premium amenities, and investment opportunities in Dubai.'
    )
    meta_description = _describe(
        strip_tags(base_description),
        filler=f'Floor plans and pricing from {BRAND}.',
    )
    if page > 1:
        meta_description = _describe(f'Page {page} \u2014 {meta_description}', filler=None)

    canonical = base_url + (f'page/{page}/' if page > 1 else '')

    def url_for(target_page):
        return base_url + (f'page/{target_page}/' if target_page > 1 else '')

    schema = [
        {
            '@context': 'https://schema.org',
            '@type': 'BreadcrumbList',
            'itemListElement': [
                {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': f'{SITE_URL}/'},
                {'@type': 'ListItem', 'position': 2, 'name': 'Properties',
                 'item': f'{SITE_URL}/properties/'},
                {'@type': 'ListItem', 'position': 3, 'name': 'Areas', 'item': AREAS_URL},
                {'@type': 'ListItem', 'position': 4, 'name': name, 'item': base_url},
            ],
        },
        {
            '@context': 'https://schema.org',
            '@type': 'Place',
            'name': f'{name}, {city}',
            'url': base_url,
            'description': strip_tags(area_paragraphs[0])[:300],
            'address': {
                '@type': 'PostalAddress',
                'addressLocality': name,
                'addressRegion': city,
                'addressCountry': 'AE',
            },
        },
        {
            '@context': 'https://schema.org',
            '@type': 'FAQPage',
            'mainEntity': [
                {'@type': 'Question', 'name': f['q'],
                 'acceptedAnswer': {'@type': 'Answer', 'text': f['a']}}
                for f in faqs
            ],
        },
    ]

    querystring_parts = {k: v for k, v in active.items() if v}
    if status:
        querystring_parts['status'] = status

    return render(request, 'district_detail.html', {
        'district': district,
        'cover_image': cover_image,
        'area_paragraphs': area_paragraphs,
        'faqs': faqs,
        'siblings': siblings,

        'page_obj': page_obj,
        'properties': page_obj.object_list,
        'total_count': paginator.count,
        'area_total': area_total,
        'offplan_count': offplan_count,
        'ready_count': ready_count,
        'low_price': low_price,
        'developer_count': len(developer_names),
        'page_range': paginator.get_elided_page_range(page, on_each_side=1, on_ends=1),
        'querystring': urlencode(querystring_parts),

        'statuses': statuses,
        **facets,

        'active_status': status,
        'active_type': active['type'],
        'active_developer': active['developer'],
        'active_unit_type': active['unit_type'],
        'active_bedrooms': active['bedrooms'],
        'active_price_min': active['price_min'],
        'active_price_max': active['price_max'],
        'active_sort': active['sort'] or DEFAULT_SORT,
        'active_search': active['q'],
        'has_filters': has_filters,

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': canonical,
        'robots': ('index, follow' if (has_filters or page > 1) else
                   'index, follow, max-image-preview:large, max-snippet:-1'),
        'rel_prev': url_for(page_obj.previous_page_number()) if page_obj.has_previous() else None,
        'rel_next': url_for(page_obj.next_page_number()) if page_obj.has_next() else None,
        'schema_json': _json_ld(schema),
    })




from django.db.models import Q
from django.shortcuts import render
from django.urls import reverse

from properties.models import DeveloperCompany, District

MAP_URL = f'{SITE_URL}/properties/map/'

# Safety cap, not a UX limit — Orange Spaces ships ~800 properties in one
# payload with no problem. Raise this only if the catalogue grows past a
# size where a single page load becomes noticeably slow.
MAP_PIN_LIMIT = 2000


def property_map(request):
    """
    Interactive map of every active, geocoded property that matches the
    current filters. Pins are plotted and clustered entirely client-side
    (see property_map.html) — this view's only job is handing over one JSON
    payload of everything that matches, same pattern as Orange Spaces.
    """
    bounce = _clean_url(request)
    if bounce:
        return bounce

    search = request.GET.get('q', '').strip()
    district_slug = request.GET.get('district', '').strip()
    developer_slug = request.GET.get('developer', '').strip()

    # Only properties with real coordinates can go on the map at all —
    # everything else would either crash Leaflet or need a fake fallback
    # pin, which is worse than just not listing it here.
    scope = (
        _base_qs()
        .filter(latitude__isnull=False, longitude__isnull=False)
        .exclude(latitude=0, longitude=0)
    )

    qs = scope
    if district_slug:
        qs = qs.filter(district__slug=district_slug)
    if developer_slug:
        qs = qs.filter(developer_company__slug=developer_slug)
    if search:
        qs = qs.filter(
            Q(title__icontains=search)
            | Q(district__name__icontains=search)
            | Q(city__name__icontains=search)
            | Q(developer_company__name__icontains=search)
        ).distinct()

    # Same client-priority ordering as the rest of the site, so the
    # developers the client cares about surface first in the card list.
    qs = qs.annotate(dev_priority=_priority_annotation()).order_by('dev_priority', '-created_at')

    total_count = qs.count()
    properties = list(qs[:MAP_PIN_LIMIT])

    # ── Pins for the map ──
    # Rendered via |json_script in the template — handles escaping for us.
    pins = []
    for p in properties:
        dev = p.developer_company
        pins.append({
            'id': p.pk,
            'title': p.title,
            'lat': float(p.latitude),
            'lng': float(p.longitude),
            'image': p.cover_image,
            'devName': dev.name if dev else '',
            'devLogo': (_logo_url(dev) or '') if dev else '',
            'district': p.district.name if p.district else '',
            'city': p.city.name if p.city else '',
            'status': p.property_status.name if p.property_status else '',
            'statusSlug': p.property_status.slug if p.property_status else '',
            'price': float(p.compare_starting_price) if p.compare_starting_price else None,
            'sqft': p.compare_unit_size_range or '',
            'units': p.residential_units or 0,
            'url': reverse('properties:property_detail', args=[p.slug]),
        })

    # ── Facets — scoped to properties that can actually appear on the map ──
    districts = (
        District.objects
        .filter(is_active=True, properties__in=scope.values('pk'))
        .order_by('name').distinct()
    )
    developers = (
        DeveloperCompany.objects
        .filter(is_active=True, properties__in=scope.values('pk'))
        .order_by('name').distinct()
    )

    has_filters = bool(search or district_slug or developer_slug)

    # ── SEO ──
    meta_title = _pick([
        f'UAE Properties — Explore on the Map | {BRAND}',
        f'UAE Property Map | {BRAND}',
        f'Property Map | Spacesmith',
    ])
    meta_description = _describe(
        f'Browse {total_count} properties across the UAE on an interactive map '
        f'— filter by area and developer to find what fits.',
        filler=f'Curated by {BRAND}.',
    )

    return render(request, 'property_map.html', {
        'pins': pins,
        'properties': properties,
        'total_count': total_count,
        'shown_count': len(pins),

        'districts': districts,
        'developers': developers,

        'active_search': search,
        'active_district': district_slug,
        'active_developer': developer_slug,
        'has_filters': has_filters,

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': MAP_URL,
        'robots': 'index, follow' if has_filters else
                  'index, follow, max-image-preview:large, max-snippet:-1',
    })


# Ellington

def ellington(request):
    """
    Ellington Master Community, Al Yalayis 1 — community + project SEO
    landing page. Content is editorial/static (built for organic ranking on
    "Ellington New Launch Dubai" and related terms), not templated from the
    Property model — but enquiries still need a Property row to attach to,
    so we anchor to one seeded record via ELLINGTON_PROPERTY_SLUG.
    """
    property_obj = (
        Property.objects
        .filter(slug=ELLINGTON_PROPERTY_SLUG, is_active=True)
        .first()
    )

    enquiry_form = PropertyEnquiryForm()

    if request.method == 'POST':
        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Ellington Al Yalayis 1 Landing Page',
            page_title='Ellington Al Yalayis 1',
            redirect_url=f"{reverse('properties:ellington')}#enquiry",
        )
        if response:
            return response
    canonical = f'{SITE_URL}/properties/ellington-new-launch-dubai/'

    # Static, SEO-team-authored title/description — audited through the same
    # length checks as property_detail so nothing ships outside Google's
    # display windows.
    meta_title, meta_description, seo_report = _audit_seo(
        property_obj if property_obj else Property(pk=0, title='Ellington New Launch Dubai'),
        'Ellington New Launch Dubai | Al Yalayis 1 Luxury Living',
        'Discover Ellington New Launch Dubai at Al Yalayis 1 featuring luxury villas, '
        'townhouses & apartments in a premium master community by Ellington Properties.',
    )

    return render(request, 'ellington_al_yalayis_landing.html', {
        'property': property_obj,
        'enquiry_form': enquiry_form,

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': canonical,
        'robots': 'index, follow, max-image-preview:large, max-snippet:-1',
        'og_type': 'article',
        'og_image': _absolute(property_obj.cover_image) if property_obj and property_obj.cover_image else None,

        # Swap for '{lat},{lng}' once you have exact coordinates for the plot,
        # e.g. f'{property_obj.latitude},{property_obj.longitude}&z=14'
        'map_embed_url': 'https://www.google.com/maps?q=Al+Yalayis+1,+Dubai,+UAE&z=13&output=embed',

        'seo_report': seo_report if settings.DEBUG else None,
    })


# azizi

AZIZI_FLORENCE_PROPERTY_SLUG = 'azizi-florence/dubai/azizi-florence-dubai'


def azizi_florence(request):
    """
    Azizi Florence, Dubai — community + project SEO landing page. Content is
    editorial/static (built for organic ranking on "Azizi Florence Dubai" and
    related terms), not templated from the Property model — but enquiries
    still need a Property row to attach to, so we anchor to one seeded
    record via AZIZI_FLORENCE_PROPERTY_SLUG.
    """
    property_obj = (
        Property.objects
        .filter(slug=AZIZI_FLORENCE_PROPERTY_SLUG, is_active=True)
        .first()
    )

    enquiry_form = PropertyEnquiryForm()

    if request.method == 'POST':
        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Azizi Florence Landing Page',
            page_title='Azizi Florence',
            redirect_url=f"{reverse('properties:aziziflorence')}#enquiry",
        )
        if response:
            return response
        
    canonical = f'{SITE_URL}/properties/azizi-florence/'

    # Static, SEO-team-authored title/description — audited through the same
    # length checks as property_detail so nothing ships outside Google's
    # display windows.
    meta_title, meta_description, seo_report = _audit_seo(
        property_obj if property_obj else Property(pk=0, title='Azizi Florence Dubai'),
        'Azizi Florence Dubai | Apartments By Azizi Developments',
        'Discover Azizi Florence Dubai — modern apartments with lifestyle amenities '
        'and strong investment potential by Azizi Developments.',
    )

    return render(request, 'aziziflorence.html', {
        'property': property_obj,
        'enquiry_form': enquiry_form,

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': canonical,
        'robots': 'index, follow, max-image-preview:large, max-snippet:-1',
        'og_type': 'article',
        'og_image': _absolute(property_obj.cover_image) if property_obj and property_obj.cover_image else None,

        # Swap for '{lat},{lng}' once you have exact coordinates for the plot,
        # e.g. f'{property_obj.latitude},{property_obj.longitude}&z=14'
        'map_embed_url': 'https://www.google.com/maps?q=Dubai,+UAE&z=11&output=embed',

        'seo_report': seo_report if settings.DEBUG else None,
    })


# Vally by emaar


# properties/views.py

VALLEY_PROPERTY_SLUG = 'valley/dubai/valley-by-emaar-dubai'


def valley_by_emaar(request):
    """
    Valley by Emaar, Dubai — community + project SEO landing page. Content
    is editorial/static (built for organic ranking on "The Valley by Emaar"
    and related terms), not templated from the Property model — but
    enquiries still need a Property row to attach to, so we anchor to one
    seeded record via VALLEY_PROPERTY_SLUG.
    """
    property_obj = (
        Property.objects
        .filter(slug=VALLEY_PROPERTY_SLUG, is_active=True)
        .first()
    )

    enquiry_form = PropertyEnquiryForm()

    if request.method == 'POST':
        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Valley by Emaar Landing Page',
            page_title='Valley by Emaar',
            redirect_url=f"{reverse('properties:valley_by_emaar')}#enquiry",
        )
        if response:
            return response
    canonical = f'{SITE_URL}/properties/valley-by-emaar-dubai/'

    # Static, SEO-team-authored title/description — audited through the same
    # length checks as property_detail so nothing ships outside Google's
    # display windows.
    meta_title, meta_description, seo_report = _audit_seo(
        property_obj if property_obj else Property(pk=0, title='Valley by Emaar'),
        'Valley By Emaar Dubai | Villas & Townhouses On Al Ain Road',
        'Discover The Valley by Emaar — a nature-inspired master community of '
        'villas and townhouses on Dubai-Al Ain Road with strong investment potential.',
    )

    return render(request, 'valley_by_emaar.html', {
        'property': property_obj,
        'enquiry_form': enquiry_form,

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': canonical,
        'robots': 'index, follow, max-image-preview:large, max-snippet:-1',
        'og_type': 'article',
        'og_image': _absolute(property_obj.cover_image) if property_obj and property_obj.cover_image else None,

        # Swap for '{lat},{lng}' once you have exact coordinates for the plot,
        # e.g. f'{property_obj.latitude},{property_obj.longitude}&z=14'
        'map_embed_url': 'https://www.google.com/maps?q=Dubai,+UAE&z=11&output=embed',

        'seo_report': seo_report if settings.DEBUG else None,
    })


# SEEFA_PROPERTY

SEEFA_PROPERTY_SLUG = 'seefa/sharjah/seefa-by-alef-sharjah'


def seefa_by_alef(request):
    """
    SEEFA by Alef, Sharjah — community + project SEO landing page. Content
    is editorial/static (built for organic ranking on "SEEFA by Alef" and
    related terms), not templated from the Property model — but enquiries
    still need a Property row to attach to, so we anchor to one seeded
    record via SEEFA_PROPERTY_SLUG.
    """
    property_obj = (
        Property.objects
        .filter(slug=SEEFA_PROPERTY_SLUG, is_active=True)
        .first()
    )

    enquiry_form = PropertyEnquiryForm()

    if request.method == 'POST':
        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='SEEFA by Alef Landing Page',
            page_title='SEEFA by Alef',
            redirect_url=f"{reverse('properties:seefa_by_alef')}#enquiry",
        )
        if response:
            return response
    canonical = f'{SITE_URL}/properties/seefa-by-alef-sharjah/'

    # Static, SEO-team-authored title/description — audited through the same
    # length checks as property_detail so nothing ships outside Google's
    # display windows.
    meta_title, meta_description, seo_report = _audit_seo(
        property_obj if property_obj else Property(pk=0, title='SEEFA by Alef'),
        'SEEFA by Alef Sharjah | Waterfront Apartments By Alef Group',
        'Discover SEEFA by Alef — a waterfront-inspired residential community of '
        'apartments in Sharjah with modern amenities and strong investment potential.',
    )

    return render(request, 'seefa_by_alef.html', {
        'property': property_obj,
        'enquiry_form': enquiry_form,

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': canonical,
        'robots': 'index, follow, max-image-preview:large, max-snippet:-1',
        'og_type': 'article',
        'og_image': _absolute(property_obj.cover_image) if property_obj and property_obj.cover_image else None,

        # Swap for '{lat},{lng}' once you have exact coordinates for the plot,
        # e.g. f'{property_obj.latitude},{property_obj.longitude}&z=14'
        'map_embed_url': 'https://www.google.com/maps?q=Sharjah,+UAE&z=11&output=embed',

        'seo_report': seo_report if settings.DEBUG else None,
    })


BINGHATTI_STARFALL_PROPERTY_SLUG = "binghatti/starfall/al-jaddaf"


def binghatti_starfall(request):
    """Binghatti Starfall, Al Jaddaf — project landing page."""

    property_obj = (
        Property.objects
        .filter(
            slug=BINGHATTI_STARFALL_PROPERTY_SLUG,
            is_active=True
        )
        .first()
    )

    enquiry_form = PropertyEnquiryForm()

    if request.method == 'POST':
        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Binghatti Starfall Landing Page',
            page_title='Binghatti Starfall',
            redirect_url=(
                f"{reverse('properties:binghatti_starfall')}#enquiry"
            ),
        )

        if response:
            return response

    site_url = (
        getattr(settings, "SITE_URL", "")
        or "https://spacesmith.ae"
    ).rstrip("/")

    canonical = (
        f"{site_url}/properties/binghatti-starfall-al-jaddaf/"
    )

    meta_title = (
        "Binghatti Starfall Al Jaddaf Dubai | Apartments"
    )

    meta_description = (
        "Explore Binghatti Starfall in Al Jaddaf, Dubai. "
        "Discover studio, 1 and 2 bedroom apartments, "
        "amenities, payment plans and investment opportunities."
    )

    context = {
        "property": property_obj,
        "form": enquiry_form,
        "enquiry_form": enquiry_form,
        "site_url": site_url,

        # SEO metadata
        "seo_title": meta_title,
        "meta_title": meta_title,
        "meta_description": meta_description,
        "meta_keywords": (
            "Binghatti Starfall, Binghatti Starfall Al Jaddaf, "
            "Binghatti Starfall Dubai, apartments in Al Jaddaf"
        ),
        "canonical": canonical,
        "robots": "index, follow",
        "og_type": "website",
        "og_image": (
            f"{site_url}/static/img/binghatti_starfall.webp"
        ),
    }

    return render(request, "binghatti.html", context)


    # SHARUKHZ



from django.templatetags.static import static  # add at the top of views.py if it isn't already there

SHAHRUKHZ_PROPERTY_SLUG = None  # replace with the real Property slug once you create one in admin


def shahrukhz(request):
    """Shahrukhz Residences by Danube, Dubai Maritime City: project landing page."""
    property_obj = None
    if SHAHRUKHZ_PROPERTY_SLUG:
        property_obj = Property.objects.filter(
            slug=SHAHRUKHZ_PROPERTY_SLUG, is_active=True
        ).first()

    enquiry_form = PropertyEnquiryForm()

    if request.method == 'POST':
        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Shahrukhz Residences Landing Page',
            page_title='Shahrukhz Residences by Danube',
            redirect_url=f"{reverse('properties:shahrukhz')}#enquiry",
        )
        if response:
            return response

    site_url = getattr(settings, "SITE_URL", "")

    context = {
        "enquiry_form": enquiry_form,
        "property": property_obj,
        "site_url": site_url,
        "meta_title": "Shahrukhz Residences by Danube | Dubai Maritime City",
        "meta_description": (
            "Shahrukhz Residences by Danube Properties: furnished waterfront studios, "
            "1 to 4 bedroom apartments and penthouses in Dubai Maritime City. "
            "30/70 payment plan, completion Q4 2029."
        ),
        "canonical": f"{site_url}{request.path}",
        "robots": "index, follow",
        "og_image": f"{site_url}{static('img/shahrukhz-hero.webp')}",
    }
    return render(request, "shahrukhz.html", context)





# ============================================================
# KORE BY IMTIAZ — SEO LANDING PAGE
# ============================================================

KORE_PROPERTY_SLUG = (
    'dubai-land-residence-complex/dubai/kore-by-imtiaz'
)


def kure(request):
    """
    Kore by Imtiaz — Dubai Land Residence Complex.

    Dedicated SEO landing page with:
    - Static project content from kure.html
    - Existing Property database association
    - Django enquiry form
    - Existing CRM and email notification integrations
    - SEO metadata and canonical URL
    """

    # --------------------------------------------------------
    # 1. FIND PROPERTY IN DATABASE
    # --------------------------------------------------------
    property_obj = (
        Property.objects
        .filter(
            slug=KORE_PROPERTY_SLUG,
            is_active=True
        )
        .first()
    )

    # --------------------------------------------------------
    # 2. INITIALISE ENQUIRY FORM
    # --------------------------------------------------------
    enquiry_form = PropertyEnquiryForm()

    # --------------------------------------------------------
    # 3. HANDLE FORM SUBMISSION
    # --------------------------------------------------------
    if request.method == 'POST':

        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Kore by Imtiaz Landing Page',
            page_title='Kore by Imtiaz',
            redirect_url=(
                f"{reverse('properties:kure')}#enquiry"
            ),
        )

        if response is not None:
            return response

    # --------------------------------------------------------
    # 4. CANONICAL URL
    # --------------------------------------------------------
    canonical = (
        f'{SITE_URL.rstrip("/")}/properties/kore-by-imtiaz/'
    )

    # --------------------------------------------------------
    # 5. SEO META TITLE AND DESCRIPTION
    # --------------------------------------------------------
    meta_title, meta_description, seo_report = _audit_seo(
        property_obj if property_obj else Property(
            pk=0,
            title='Kore by Imtiaz'
        ),
        'Kore by Imtiaz at DLRC | Apartments in Dubailand',
        (
            'Explore Kore by Imtiaz at Dubai Land Residence '
            'Complex. Discover wellness-inspired studio, '
            '1 and 2 bedroom apartments, amenities and payment plans.'
        ),
    )

    # --------------------------------------------------------
    # 6. OPEN GRAPH IMAGE
    # --------------------------------------------------------
    og_image = (
        _absolute(property_obj.cover_image)
        if property_obj and property_obj.cover_image
        else f'{SITE_URL.rstrip("/")}/static/img/kure-hero.webp'
    )

    # --------------------------------------------------------
    # 7. RENDER LANDING PAGE
    # --------------------------------------------------------
    return render(request, 'kure.html', {

        # Property database
        'property': property_obj,

        # Enquiry form
        'enquiry_form': enquiry_form,

        # SEO metadata
        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': canonical,
        'robots': (
            'index, follow, '
            'max-image-preview:large, max-snippet:-1'
        ),

        # Open Graph
        'og_type': 'website',
        'og_image': og_image,

        # SEO diagnostics (development only)
        'seo_report': (
            seo_report if settings.DEBUG else None
        ),
    })





# Confirm this matches the slug in your Property table.
GREENWOODS_PROPERTY_SLUG = (
    'dubai-silicon-oasis/dubai/greenwoods-by-aldar'
)
 
 
def greenwoods(request):
    """
    Greenwoods by Aldar — Dubai Silicon Oasis.
 
    Dedicated SEO landing page with:
    - Static project content from greenwoods.html
    - Existing Property database association
    - Django enquiry form
    - Existing CRM and email notification integrations
    - SEO metadata and canonical URL
    """
 
    # --------------------------------------------------------
    # 1. FIND PROPERTY IN DATABASE
    # --------------------------------------------------------
    property_obj = (
        Property.objects
        .filter(
            slug=GREENWOODS_PROPERTY_SLUG,
            is_active=True
        )
        .first()
    )
 
    # --------------------------------------------------------
    # 2. INITIALISE ENQUIRY FORM
    # --------------------------------------------------------
    enquiry_form = PropertyEnquiryForm()
 
    # --------------------------------------------------------
    # 3. HANDLE FORM SUBMISSION
    # --------------------------------------------------------
    if request.method == 'POST':
 
        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Greenwoods by Aldar Landing Page',
            page_title='Greenwoods by Aldar',
            redirect_url=(
                f"{reverse('properties:greenwoods')}#enquiry"
            ),
        )
 
        if response is not None:
            return response
 
    # --------------------------------------------------------
    # 4. CANONICAL URL
    # --------------------------------------------------------
    canonical = (
        f'{SITE_URL.rstrip("/")}/properties/greenwoods-by-aldar/'
    )
 
    # --------------------------------------------------------
    # 5. SEO META TITLE AND DESCRIPTION
    # --------------------------------------------------------
    meta_title, meta_description, seo_report = _audit_seo(
        property_obj if property_obj else Property(
            pk=0,
            title='Greenwoods by Aldar'
        ),
        'Greenwoods by Aldar DSO | Villas & Townhouses from AED 2.5M',
        (
            'Greenwoods by Aldar in Dubai Silicon Oasis: villas and '
            'townhouses from AED 2.5M, 55/45 payment plan, near the '
            'Metro Blue Line. Get the price list.'
        ),
    )
 
    # --------------------------------------------------------
    # 6. OPEN GRAPH IMAGE
    # --------------------------------------------------------
    og_image = (
        _absolute(property_obj.cover_image)
        if property_obj and property_obj.cover_image
        else f'{SITE_URL.rstrip("/")}/static/img/greenwoods-hero.webp'
    )
 
    # --------------------------------------------------------
    # 7. RENDER LANDING PAGE
    # --------------------------------------------------------
    return render(request, 'greenwoods.html', {
 
        # Property database
        'property': property_obj,
 
        # Enquiry form
        'enquiry_form': enquiry_form,
 
        # SEO metadata
        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': canonical,
        'robots': (
            'index, follow, '
            'max-image-preview:large, max-snippet:-1'
        ),
 
        # Open Graph
        'og_type': 'website',
        'og_image': og_image,
 
        # SEO diagnostics (development only)
        'seo_report': (
            seo_report if settings.DEBUG else None
        ),
    })
    
    
    
    
# ============================================================
# PALM SPRINGS BY NAKHEEL — SEO LANDING PAGE
# ============================================================
#
# 1) Paste this block into properties/views.py (next to kure / greenwoods).
#
# 2) Add this line to properties/urls.py under "LANDING PAGES",
#    ABOVE the property_detail catch-all (it must stay last):
#
#       path('palm-springs-by-nakheel/', views.palmsprings, name='palmsprings'),
#
# ------------------------------------------------------------

# Confirm this matches the slug in your Property table
# (same format as the others: '<area>/dubai/<project>').
# If it doesn't match, the page still renders; it just won't be
# linked to a Property record.
PALMSPRINGS_PROPERTY_SLUG = (
    'jebel-ali/dubai/palm-springs-by-nakheel'
)


def palmsprings(request):
    """
    Palm Springs by Nakheel.

    Dedicated SEO landing page with:
    - Static project content from palmsprings.html
    - Existing Property database association
    - Django enquiry form
    - Existing CRM and email notification integrations
    - SEO metadata and canonical URL
    """

    # --------------------------------------------------------
    # 1. FIND PROPERTY IN DATABASE
    # --------------------------------------------------------
    property_obj = (
        Property.objects
        .filter(
            slug=PALMSPRINGS_PROPERTY_SLUG,
            is_active=True
        )
        .first()
    )

    # --------------------------------------------------------
    # 2. INITIALISE ENQUIRY FORM
    # --------------------------------------------------------
    enquiry_form = PropertyEnquiryForm()

    # --------------------------------------------------------
    # 3. HANDLE FORM SUBMISSION
    # --------------------------------------------------------
    if request.method == 'POST':

        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Palm Springs by Nakheel Landing Page',
            page_title='Palm Springs by Nakheel',
            redirect_url=(
                f"{reverse('properties:palmsprings')}#enquiry"
            ),
        )

        if response is not None:
            return response

    # --------------------------------------------------------
    # 4. CANONICAL URL
    # --------------------------------------------------------
    canonical = (
        f'{SITE_URL.rstrip("/")}/properties/palm-springs-by-nakheel/'
    )

    # --------------------------------------------------------
    # 5. SEO META TITLE AND DESCRIPTION
    # --------------------------------------------------------
    meta_title, meta_description, seo_report = _audit_seo(
        property_obj if property_obj else Property(
            pk=0,
            title='Palm Springs by Nakheel'
        ),
        'Palm Springs by Nakheel | Villas & Townhouses in Jebel Ali',
        (
            'Palm Springs by Nakheel in Jebel Ali: 3 and 4-bedroom '
            'townhouses and 4 and 5-bedroom villas near Palm Jebel Ali. '
            '60/40 payment plan. Get floor plans.'
        ),
    )

    # --------------------------------------------------------
    # 6. OPEN GRAPH IMAGE
    # --------------------------------------------------------
    og_image = (
        _absolute(property_obj.cover_image)
        if property_obj and property_obj.cover_image
        else f'{SITE_URL.rstrip("/")}/static/img/palmsprings-hero.webp'
    )

    # --------------------------------------------------------
    # 7. RENDER LANDING PAGE
    # --------------------------------------------------------
    return render(request, 'palm_springs.html', {

        # Property database
        'property': property_obj,

        # Enquiry form
        'enquiry_form': enquiry_form,

        # SEO metadata
        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': canonical,
        'robots': (
            'index, follow, '
            'max-image-preview:large, max-snippet:-1'
        ),

        # Open Graph
        'og_type': 'website',
        'og_image': og_image,

        # SEO diagnostics (development only)
        'seo_report': (
            seo_report if settings.DEBUG else None
        ),
    })





# ============================================================
# THE ARTS DISTRICT BY BINGHATTI — SEO LANDING PAGE
# ============================================================
#
# 1) Paste this block into properties/views.py (next to greenwoods / palmsprings).
#
# 2) Add this line to properties/urls.py under "LANDING PAGES",
#    ABOVE the property_detail catch-all (it must stay last):
#
#       path('the-arts-district-by-binghatti/', views.artsdistrict, name='artsdistrict'),
#
# 3) Save the template as templates/artsdistrict.html
#
# ------------------------------------------------------------

# Confirm this matches the slug in your Property table
# (same format as the others: '<area>/dubai/<project>').
# If it doesn't match, the page still renders; it just won't be
# linked to a Property record.
ARTSDISTRICT_PROPERTY_SLUG = (
    'al-rowaiyah-first/dubai/the-arts-district-by-binghatti'
)


def artsdistrict(request):
    """
    The Arts District by Binghatti — Al Rowaiyah First.

    Dedicated SEO landing page with:
    - Static project content from artsdistrict.html
    - Existing Property database association
    - Django enquiry form
    - Existing CRM and email notification integrations
    - SEO metadata and canonical URL
    """

    # --------------------------------------------------------
    # 1. FIND PROPERTY IN DATABASE
    # --------------------------------------------------------
    property_obj = (
        Property.objects
        .filter(
            slug=ARTSDISTRICT_PROPERTY_SLUG,
            is_active=True
        )
        .first()
    )

    # --------------------------------------------------------
    # 2. INITIALISE ENQUIRY FORM
    # --------------------------------------------------------
    enquiry_form = PropertyEnquiryForm()

    # --------------------------------------------------------
    # 3. HANDLE FORM SUBMISSION
    # --------------------------------------------------------
    if request.method == 'POST':

        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='The Arts District by Binghatti Landing Page',
            page_title='The Arts District by Binghatti',
            redirect_url=(
                f"{reverse('properties:artsdistrict')}#enquiry"
            ),
        )

        if response is not None:
            return response

    # --------------------------------------------------------
    # 4. CANONICAL URL
    # --------------------------------------------------------
    canonical = (
        f'{SITE_URL.rstrip("/")}/properties/the-arts-district-by-binghatti/'
    )

    # --------------------------------------------------------
    # 5. SEO META TITLE AND DESCRIPTION
    # --------------------------------------------------------
    meta_title, meta_description, seo_report = _audit_seo(
        property_obj if property_obj else Property(
            pk=0,
            title='The Arts District by Binghatti'
        ),
        'The Arts District by Binghatti – Apartments Dubai',
        (
            'Explore The Arts District by Binghatti in Dubai. Discover '
            'studio, 1 and 2-bedroom apartments, floor plans, payment '
            'plans and investment opportunities.'
        ),
    )
    # SEO Title
    seo_title = (
        'The Arts District by Binghatti Dubai – Prices & Floor Plans'
    )

# Excerpt
    excerpt = (
       'The Arts District by Binghatti introduces an art-inspired '
       'residential concept in Dubai, combining contemporary apartments, '
       'creative architecture, landscaped surroundings and convenient '
       'connectivity to Academic City and Dubai Silicon Oasis. Explore '
       'apartment configurations, payment options and investment '
       'opportunities with Spacesmith.'
    )

    # --------------------------------------------------------
    # 6. OPEN GRAPH IMAGE
    # --------------------------------------------------------
    og_image = (
        _absolute(property_obj.cover_image)
        if property_obj and property_obj.cover_image
        else f'{SITE_URL.rstrip("/")}/static/img/artsdistrict-hero.webp'
    )

    # --------------------------------------------------------
    # 7. RENDER LANDING PAGE
    # --------------------------------------------------------
    return render(request, 'artsdistrict.html', {

        # Property database
        'property': property_obj,

        # Enquiry form
        'enquiry_form': enquiry_form,

        # SEO metadata
        # SEO metadata
       'seo_title': seo_title,
       'meta_title': meta_title,
       'meta_description': meta_description,
       'excerpt': excerpt,
       'canonical': canonical,
        'robots': (
            'index, follow, '
            'max-image-preview:large, max-snippet:-1'
        ),

        # Open Graph
        'og_type': 'website',
        'og_image': og_image,

        # SEO diagnostics (development only)
        'seo_report': (
            seo_report if settings.DEBUG else None
        ),
    })



# ============================================================
# THE GROUNDS BY ALDAR — SEO LANDING PAGE
# ============================================================
#
# 1) Paste this block into properties/views.py (next to greenwoods / palmsprings).
#
# 2) Add this line to properties/urls.py under "LANDING PAGES",
#    ABOVE the property_detail catch-all (it must stay last):
#
#       path('the-grounds-by-aldar/', views.thegrounds, name='thegrounds'),
#
# 3) Save the template as templates/thegrounds.html
#    (the view below renders 'thegrounds.html', and the template's form posts to
#     {% url 'properties:thegrounds' %}, so both names must stay exactly as they are).
#    If you still have an older templates/thegroundsbyaldar.html, delete it so the
#    two files cannot get mixed up.
#
# ------------------------------------------------------------

# Confirm this matches the slug in your Property table
# (same format as the others: '<area>/dubai/<project>').
# If it doesn't match, the page still renders; it just won't be
# linked to a Property record.
THEGROUNDS_PROPERTY_SLUG = (
    'dubai-silicon-oasis/dubai/the-grounds-by-aldar'
)

# --- SEO copy (edit here, nowhere else) ---------------------
THEGROUNDS_META_TITLE = (
    'The Grounds by Aldar Dubai: Prices, Payment Plan & Villas'
)
THEGROUNDS_META_DESCRIPTION = (
    'The Grounds by Aldar near Dubai Silicon Oasis: villas & '
    'townhouses from AED 2.65M, 5% down payment, 60/40 payment '
    'plan. Register for floor plans & brochure.'
)
THEGROUNDS_EXCERPT = (
    'Discover The Grounds by Aldar, an upcoming vitality-focused '
    'residential community near Dubai Silicon Oasis, offering premium '
    'villas, townhouses, landscaped green spaces, modern amenities and '
    'long-term investment opportunities within Dubai\u2019s emerging '
    'residential growth corridor.'
)


def thegrounds(request):
    """
    The Grounds by Aldar — near Dubai Silicon Oasis.

    Dedicated SEO landing page with:
    - Static project content from thegrounds.html
    - Existing Property database association
    - Django enquiry form
    - Existing CRM and email notification integrations
    - SEO metadata and canonical URL
    """

    # --------------------------------------------------------
    # 1. FIND PROPERTY IN DATABASE
    # --------------------------------------------------------
    property_obj = (
        Property.objects
        .filter(
            slug=THEGROUNDS_PROPERTY_SLUG,
            is_active=True
        )
        .first()
    )

    # --------------------------------------------------------
    # 2. INITIALISE ENQUIRY FORM
    # --------------------------------------------------------
    enquiry_form = PropertyEnquiryForm()

    # --------------------------------------------------------
    # 3. HANDLE FORM SUBMISSION
    # --------------------------------------------------------
    if request.method == 'POST':

        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='The Grounds by Aldar Landing Page',
            page_title='The Grounds by Aldar',
            redirect_url=(
                f"{reverse('properties:thegrounds')}#enquiry"
            ),
        )

        if response is not None:
            return response

    # --------------------------------------------------------
    # 4. CANONICAL URL
    #    Built from the URL name, so it always matches the real
    #    route in urls.py (no hard-coded path to get out of sync).
    # --------------------------------------------------------
    canonical = (
        f'{SITE_URL.rstrip("/")}{reverse("properties:thegrounds")}'
    )

    # --------------------------------------------------------
    # 5. SEO META TITLE AND DESCRIPTION
    #    NOTE: if the Property record in the database has its own
    #    meta_title / meta_description, _audit_seo may prefer those.
    #    The 'is the title live?' check below handles that case.
    # --------------------------------------------------------
    meta_title, meta_description, seo_report = _audit_seo(
        property_obj if property_obj else Property(
            pk=0,
            title='The Grounds by Aldar'
        ),
        THEGROUNDS_META_TITLE,
        THEGROUNDS_META_DESCRIPTION,
    )

    # Safety net: this landing page must always use the copy defined
    # above, even if _audit_seo (or the Property record) returns an
    # older or auto-generated title. Remove these two lines only if
    # you want the database values to win.
    meta_title = THEGROUNDS_META_TITLE
    meta_description = THEGROUNDS_META_DESCRIPTION

    # Long-form SEO title (kept for templates that use it)
    seo_title = THEGROUNDS_META_TITLE

    # --------------------------------------------------------
    # 6. OPEN GRAPH IMAGE
    # --------------------------------------------------------
    og_image = (
        _absolute(property_obj.cover_image)
        if property_obj and property_obj.cover_image
        else f'{SITE_URL.rstrip("/")}/static/img/groundsbyaldarhero.webp'
    )

    # --------------------------------------------------------
    # 7. RENDER LANDING PAGE
    # --------------------------------------------------------
    return render(request, 'thegroundsbyaldar.html', {

        # Property database
        'property': property_obj,

        # Enquiry form
        'enquiry_form': enquiry_form,

        # SEO metadata
        'seo_title': seo_title,
        'meta_title': meta_title,
        'meta_description': meta_description,
        'excerpt': THEGROUNDS_EXCERPT,
        'canonical': canonical,
        'robots': (
            'index, follow, '
            'max-image-preview:large, max-snippet:-1'
        ),

        # Open Graph
        'og_type': 'website',
        'og_image': og_image,

        # SEO diagnostics (development only)
        'seo_report': (
            seo_report if settings.DEBUG else None
        ),
    })


# ============================================================
# LUXURY APARTMENTS IN UAE — SEO LANDING PAGE
# ============================================================
#
# 1) Paste this block into properties/views.py (next to thegrounds / palmsprings).
#
# 2) Add this line to properties/urls.py under "LANDING PAGES",
#    ABOVE the property_detail catch-all (it must stay last):
#
#       path('luxury-apartments-uae/', views.luxury_apartments_uae, name='luxury_apartments_uae'),
#
# 3) Save the template as templates/luxury_apartments_uae.html
#    (the view below renders 'luxury_apartments_uae.html', and the template's
#     form posts to {% url 'properties:luxury_apartments_uae' %}, so both names
#     must stay exactly as they are).
#
# 4) Needed in /static/img/: luxury-apartments-hero.webp (1920 x 1080)
#
# ------------------------------------------------------------

# --- SEO copy (edit here, nowhere else) ---------------------
LUXAPT_META_TITLE = (
    'Luxury Apartments in UAE | Premium Homes & Penthouses'
)
LUXAPT_META_DESCRIPTION = (
    'Explore luxury apartments in UAE, branded residences, '
    'penthouses and waterfront homes. Get tailored property '
    'guidance from Spacesmith Real Estate today.'
)
LUXAPT_EXCERPT = (
    'Discover luxury apartments, branded residences, waterfront homes '
    'and penthouses across Dubai, Abu Dhabi and the wider UAE with '
    'professional property guidance from Spacesmith Real Estate.'
)


def luxury_apartments_uae(request):
    """
    Luxury Apartments in UAE — category landing page.

    Dedicated SEO landing page with:
    - Static content from luxury_apartments_uae.html
    - Django enquiry form
    - Existing CRM and email notification integrations
    - SEO metadata and canonical URL

    This is a category page (not a single project), so it is not
    linked to one Property record: property_obj is None.
    """

    # --------------------------------------------------------
    # 1. NO SINGLE PROPERTY FOR A CATEGORY PAGE
    #    (_handle_landing_enquiry must accept property_obj=None;
    #     if it does not, see the note at the bottom of this file.)
    # --------------------------------------------------------
    property_obj = None

    # --------------------------------------------------------
    # 2. INITIALISE ENQUIRY FORM
    # --------------------------------------------------------
    enquiry_form = PropertyEnquiryForm()

    # --------------------------------------------------------
    # 3. HANDLE FORM SUBMISSION
    # --------------------------------------------------------
    if request.method == 'POST':

        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Luxury Apartments UAE Landing Page',
            page_title='Luxury Apartments in UAE',
            redirect_url=(
                f"{reverse('properties:luxury_apartments_uae')}#enquiry"
            ),
        )

        if response is not None:
            return response

    # --------------------------------------------------------
    # 4. CANONICAL URL
    #    Built from the URL name, so it always matches urls.py.
    #    Result: https://spacesmith.ae/luxury-apartments-uae/
    # --------------------------------------------------------
    canonical = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:luxury_apartments_uae")}'
    )

    # --------------------------------------------------------
    # 5. SEO META TITLE AND DESCRIPTION
    # --------------------------------------------------------
    meta_title, meta_description, seo_report = _audit_seo(
        Property(pk=0, title='Luxury Apartments in UAE'),
        LUXAPT_META_TITLE,
        LUXAPT_META_DESCRIPTION,
    )

    # Safety net: this page must always use the copy defined above.
    meta_title = LUXAPT_META_TITLE
    meta_description = LUXAPT_META_DESCRIPTION

    # Long-form SEO title (kept for templates that use it)
    seo_title = LUXAPT_META_TITLE

    # --------------------------------------------------------
    # 6. OPEN GRAPH IMAGE
    # --------------------------------------------------------
    og_image = (
        f'{SITE_URL.rstrip("/")}/static/img/luxury-apartments-hero.webp'
    )

    # --------------------------------------------------------
    # 7. RENDER LANDING PAGE
    # --------------------------------------------------------
    return render(request, 'laxuaryapartmentsuae.html', {

        # Property database (none for a category page)
        'property': property_obj,

        # Enquiry form
        'enquiry_form': enquiry_form,

        # SEO metadata
        'seo_title': seo_title,
        'meta_title': meta_title,
        'meta_description': meta_description,
        'meta_keywords': 'Luxury Apartments in UAE',
        'excerpt': LUXAPT_EXCERPT,
        'canonical': canonical,
        'robots': (
            'index, follow, '
            'max-image-preview:large, max-snippet:-1'
        ),

        # Open Graph
        'og_type': 'website',
        'og_image': og_image,

        # SEO diagnostics (development only)
        'seo_report': (
            seo_report if settings.DEBUG else None
        ),
    })


# ------------------------------------------------------------
# NOTE: if _handle_landing_enquiry fails with property_obj=None
# (for example it reads property_obj.title or property_obj.id),
# guard those lines inside that helper, e.g.:
#
#     property_title = property_obj.title if property_obj else page_title
#
# I have not seen that helper, so check it once before going live.
# ------------------------------------------------------------


# ============================================================
# TOWNHOUSES AND VILLAS IN UAE — SEO LANDING PAGE
# ============================================================
#
# 1) Paste this block into properties/views.py (next to luxury_apartments_uae).
#
# 2) Add this line to properties/urls.py under "LANDING PAGES",
#    ABOVE the property_detail catch-all (it must stay last):
#
#       path('townhouses-and-villas-in-uae/', views.townhouses_villas_uae, name='townhouses_villas_uae'),
#
# 3) Save the template as templates/townhouses_villas_uae.html
#    (the view below renders 'townhouses_villas_uae.html', and the template's
#     form posts to {% url 'properties:townhouses_villas_uae' %}, so both names
#     must stay exactly as they are).
#
# 4) Needed in /static/img/: townhouses-villas-hero.webp (1920 x 1080)
#
# ------------------------------------------------------------

# --- SEO copy (edit here, nowhere else) ---------------------
# Primary Keyword: Townhouses and Villas in UAE
# Search Intent: Transactional, commercial and informational
THV_META_TITLE = (
    'Townhouses and Villas in UAE for Sale | Spacesmith'
)
THV_META_DESCRIPTION = (
    'Explore townhouses and villas in UAE, from luxury homes in Dubai '
    'to off-plan and ready properties in premium communities. '
    'Find your ideal home with Spacesmith.'
)
THV_EXCERPT = (
    'Discover exceptional townhouses and villas across the UAE, including '
    'luxury residences, waterfront homes, family-friendly communities and '
    'off-plan developments with flexible payment plans. Explore property '
    'opportunities suited to your lifestyle and investment objectives.'
)


def townhouses_villas_uae(request):
    """
    Townhouses and Villas in UAE — category landing page.

    Dedicated SEO landing page with:
    - Static content from townhouses_villas_uae.html
    - Django enquiry form
    - Existing CRM and email notification integrations
    - SEO metadata and canonical URL

    This is a category page (not a single project), so it is not
    linked to one Property record: property_obj is None.
    """

    # --------------------------------------------------------
    # 1. NO SINGLE PROPERTY FOR A CATEGORY PAGE
    # --------------------------------------------------------
    property_obj = None

    # --------------------------------------------------------
    # 2. INITIALISE ENQUIRY FORM
    # --------------------------------------------------------
    enquiry_form = PropertyEnquiryForm()

    # --------------------------------------------------------
    # 3. HANDLE FORM SUBMISSION
    # --------------------------------------------------------
    if request.method == 'POST':

        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Townhouses and Villas UAE Landing Page',
            page_title='Townhouses and Villas in UAE',
            redirect_url=(
                f"{reverse('properties:townhouses_villas_uae')}#enquiry"
            ),
        )

        if response is not None:
            return response

    # --------------------------------------------------------
    # 4. CANONICAL URL
    #    Result: https://spacesmith.ae/townhouses-and-villas-in-uae/
    # --------------------------------------------------------
    canonical = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:townhouses_villas_uae")}'
    )

    # --------------------------------------------------------
    # 5. SEO META TITLE AND DESCRIPTION
    # --------------------------------------------------------
    meta_title, meta_description, seo_report = _audit_seo(
        Property(pk=0, title='Townhouses and Villas in UAE'),
        THV_META_TITLE,
        THV_META_DESCRIPTION,
    )

    # Safety net: this page must always use the copy defined above.
    meta_title = THV_META_TITLE
    meta_description = THV_META_DESCRIPTION

    # Long-form SEO title (kept for templates that use it)
    seo_title = 'Townhouses and Villas in UAE | Luxury & Off-Plan Homes'

    # --------------------------------------------------------
    # 6. OPEN GRAPH IMAGE
    # --------------------------------------------------------
    og_image = (
        f'{SITE_URL.rstrip("/")}/static/img/townvillaheroimg.webp'
    )

    # --------------------------------------------------------
    # 7. RENDER LANDING PAGE
    # --------------------------------------------------------
    return render(request, 'townhouses_villas_uae.html', {

        # Property database (none for a category page)
        'property': property_obj,

        # Enquiry form
        'enquiry_form': enquiry_form,

        # SEO metadata
        'seo_title': seo_title,
        'meta_title': meta_title,
        'meta_description': meta_description,
        'meta_keywords': 'Townhouses and Villas in UAE',
        'excerpt': THV_EXCERPT,
        'canonical': canonical,
        'robots': (
            'index, follow, '
            'max-image-preview:large, max-snippet:-1'
        ),

        # Open Graph
        'og_type': 'website',
        'og_image': og_image,

        # SEO diagnostics (development only)
        'seo_report': (
            seo_report if settings.DEBUG else None
        ),
    })


# ============================================================
# APARTAMENTOS DE LUJO EN LOS EAU — PÁGINA SEO EN ESPAÑOL
# ============================================================
#
# 1) Pegue este bloque en properties/views.py, justo debajo de la vista
#    en inglés `luxury_apartments_uae`.
#
# 2) Añada esta línea en properties/urls.py, en "LANDING PAGES",
#    ENCIMA del catch-all property_detail (que debe quedar el último):
#
#       path('es/apartamentos-de-lujo-eau/', views.luxury_apartments_uae_es, name='luxury_apartments_uae_es'),
#
# 3) Plantilla: templates/laxuaryapartmentsuae_spanish.html
#    IMPORTANTE: dentro de esa plantilla, el <form> debe enviar a la URL
#    española (si no, el formulario se enviaría a la página en inglés):
#
#       action="{% url 'properties:luxury_apartments_uae_es' %}#enquiry"
#
# ------------------------------------------------------------

# --- Textos SEO (edite aquí, en ningún otro sitio) ----------
LUXAPT_ES_META_TITLE = (
    'Apartamentos de lujo en los EAU | Viviendas premium y áticos'
)
LUXAPT_ES_META_DESCRIPTION = (
    'Explore apartamentos de lujo en los EAU, residencias de marca, '
    'áticos y viviendas frente al mar. Obtenga hoy asesoramiento '
    'inmobiliario personalizado de Spacesmith Real Estate.'
)
LUXAPT_ES_EXCERPT = (
    'Descubra apartamentos de lujo, residencias de marca, viviendas '
    'frente al mar y áticos en Dubái, Abu Dabi y el resto de los EAU '
    'con el asesoramiento inmobiliario profesional de Spacesmith Real Estate.'
)


def luxury_apartments_uae_es(request):
    """
    Apartamentos de lujo en los EAU — landing page en español.

    Misma lógica que la vista en inglés, pero con:
    - plantilla en español
    - metadatos SEO en español
    - URL canónica propia (/es/apartamentos-de-lujo-eau/)
    - formulario que redirige a la página en español
    """

    # 1. Página de categoría: no hay una propiedad concreta
    property_obj = None

    # 2. Formulario de consulta
    enquiry_form = PropertyEnquiryForm()

    # 3. Envío del formulario
    if request.method == 'POST':

        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Luxury Apartments UAE Landing Page (Spanish)',
            page_title='Apartamentos de lujo en los EAU',
            redirect_url=(
                f"{reverse('properties:luxury_apartments_uae_es')}#enquiry"
            ),
        )

        if response is not None:
            return response

    # 4. URL canónica (se construye desde el nombre de la URL)
    #    Resultado: https://spacesmith.ae/es/apartamentos-de-lujo-eau/
    canonical = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:luxury_apartments_uae_es")}'
    )

    # URL de la versión en inglés (para hreflang)
    canonical_en = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:luxury_apartments_uae")}'
    )

    # 5. Meta título y descripción
    meta_title, meta_description, seo_report = _audit_seo(
        Property(pk=0, title='Apartamentos de lujo en los EAU'),
        LUXAPT_ES_META_TITLE,
        LUXAPT_ES_META_DESCRIPTION,
    )

    # Red de seguridad: esta página debe usar siempre los textos definidos arriba.
    meta_title = LUXAPT_ES_META_TITLE
    meta_description = LUXAPT_ES_META_DESCRIPTION
    seo_title = LUXAPT_ES_META_TITLE

    # 6. Imagen Open Graph
    og_image = (
        f'{SITE_URL.rstrip("/")}/static/img/luxuaryhero.webp'
    )

    # 7. Renderizar la página
    return render(request, 'laxuaryapartmentsuae_spanish.html', {

        # Propiedad (ninguna en una página de categoría)
        'property': property_obj,

        # Formulario
        'enquiry_form': enquiry_form,

        # SEO
        'seo_title': seo_title,
        'meta_title': meta_title,
        'meta_description': meta_description,
        'meta_keywords': 'Apartamentos de lujo en los EAU, luxury apartments UAE, luxury apartments in UAE',
        'excerpt': LUXAPT_ES_EXCERPT,
        'canonical': canonical,
        'canonical_en': canonical_en,
        'lang_code': 'es',
        'robots': (
            'index, follow, '
            'max-image-preview:large, max-snippet:-1'
        ),

        # Open Graph
        'og_type': 'website',
        'og_image': og_image,

        # Diagnóstico SEO (solo en desarrollo)
        'seo_report': (
            seo_report if settings.DEBUG else None
        ),
    })



# ============================================================
# LUXURY APARTMENTS IN UAE — FRENCH SEO LANDING PAGE
# ============================================================

LUXAPT_FR_META_TITLE = (
    'Appartements de luxe aux EAU | Penthouses et résidences'
)

LUXAPT_FR_META_DESCRIPTION = (
    'Explorez les appartements de luxe aux EAU, les résidences de marque, '
    'les penthouses et les logements en bord de mer. '
    'Bénéficiez dès aujourd’hui de conseils immobiliers personnalisés '
    'de Spacesmith Real Estate.'
)

LUXAPT_FR_EXCERPT = (
    'Découvrez des appartements de luxe, des résidences de marque, '
    'des logements en bord de mer et des penthouses à Dubaï, '
    'à Abou Dhabi et dans le reste des EAU, avec les conseils '
    'immobiliers professionnels de Spacesmith Real Estate.'
)


def luxury_apartments_uae_fr(request):
    """
    Luxury Apartments in UAE — French landing page.
    """

    # 1. Property
    property_obj = None

    # 2. Enquiry form
    enquiry_form = PropertyEnquiryForm()

    # 3. Handle form submission
    if request.method == 'POST':

        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Luxury Apartments UAE Landing Page (French)',
            page_title='Appartements de luxe aux EAU',
            redirect_url=(
                f"{reverse('properties:luxury_apartments_uae_fr')}#enquiry"
            ),
        )

        if response is not None:
            return response

    # 4. Canonical URL
    canonical = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:luxury_apartments_uae_fr")}'
    )

    # English canonical URL
    canonical_en = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:luxury_apartments_uae")}'
    )

    # Spanish canonical URL
    canonical_es = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:luxury_apartments_uae_es")}'
    )

    # 5. SEO metadata
    meta_title, meta_description, seo_report = _audit_seo(
        Property(pk=0, title='Appartements de luxe aux EAU'),
        LUXAPT_FR_META_TITLE,
        LUXAPT_FR_META_DESCRIPTION,
    )

    meta_title = LUXAPT_FR_META_TITLE
    meta_description = LUXAPT_FR_META_DESCRIPTION
    seo_title = LUXAPT_FR_META_TITLE

    # 6. Open Graph image
    og_image = (
        f'{SITE_URL.rstrip("/")}/static/img/luxuaryhero.webp'
    )

    # 7. Render French landing page
    return render(request, 'laxuaryapartmentsuae_french.html', {

        # Property
        'property': property_obj,

        # Form
        'enquiry_form': enquiry_form,

        # SEO
        'seo_title': seo_title,
        'meta_title': meta_title,
        'meta_description': meta_description,
        'meta_keywords': 'Appartements de luxe aux EAU, luxury apartments UAE, luxury apartments in UAE',
        'excerpt': LUXAPT_FR_EXCERPT,
        'canonical': canonical,
        'canonical_en': canonical_en,
        'canonical_es': canonical_es,
        'lang_code': 'fr',

        'robots': (
            'index, follow, '
            'max-image-preview:large, max-snippet:-1'
        ),

        # Open Graph
        'og_type': 'website',
        'og_image': og_image,
        'og_locale': 'fr_FR',

        # SEO report
        'seo_report': (
            seo_report if settings.DEBUG else None
        ),
    })

# ============================================================
# LUXURY APARTMENTS IN UAE — ARABIC SEO LANDING PAGE
# ============================================================

LUXAPT_AR_META_TITLE = (
    'شقق فاخرة في الإمارات | منازل راقية وشقق بنتهاوس'
)

LUXAPT_AR_META_DESCRIPTION = (
    'استكشف الشقق الفاخرة في الإمارات والمساكن ذات العلامات التجارية '
    'وشقق البنتهاوس والمنازل المطلة على الواجهة البحرية. '
    'احصل اليوم على إرشادات عقارية مخصصة من سبيس سميث العقارية.'
)

LUXAPT_AR_EXCERPT = (
    'اكتشف الشقق الفاخرة والمساكن ذات العلامات التجارية '
    'والمنازل المطلة على الواجهة البحرية وشقق البنتهاوس '
    'في دبي وأبوظبي وسائر الإمارات، '
    'مع إرشادات عقارية احترافية من سبيس سميث العقارية.'
)


def luxury_apartments_uae_ar(request):
    """
    Luxury Apartments in UAE — Arabic landing page.
    """

    # 1. Property
    property_obj = None

    # 2. Enquiry form
    enquiry_form = PropertyEnquiryForm()

    # 3. Handle form submission
    if request.method == 'POST':

        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Luxury Apartments UAE Landing Page (Arabic)',
            page_title='شقق فاخرة في الإمارات العربية المتحدة',
            redirect_url=(
                f"{reverse('properties:luxury_apartments_uae_ar')}#enquiry"
            ),
        )

        if response is not None:
            return response

    # 4. Arabic canonical URL
    canonical = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:luxury_apartments_uae_ar")}'
    )

    # English canonical URL
    canonical_en = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:luxury_apartments_uae")}'
    )

    # Spanish canonical URL
    canonical_es = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:luxury_apartments_uae_es")}'
    )

    # French canonical URL
    canonical_fr = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:luxury_apartments_uae_fr")}'
    )

    # 5. SEO metadata
    meta_title, meta_description, seo_report = _audit_seo(
        Property(
            pk=0,
            title='شقق فاخرة في الإمارات العربية المتحدة'
        ),
        LUXAPT_AR_META_TITLE,
        LUXAPT_AR_META_DESCRIPTION,
    )

    meta_title = LUXAPT_AR_META_TITLE
    meta_description = LUXAPT_AR_META_DESCRIPTION
    seo_title = LUXAPT_AR_META_TITLE

    # 6. Open Graph image
    og_image = (
        f'{SITE_URL.rstrip("/")}/static/img/luxuaryhero.webp'
    )

    # 7. Render Arabic landing page
    return render(request, 'laxuaryapartmentsuae_arabic.html', {

        # Property
        'property': property_obj,

        # Form
        'enquiry_form': enquiry_form,

        # SEO
        'seo_title': seo_title,
        'meta_title': meta_title,
        'meta_description': meta_description,
        'meta_keywords': 'شقق فاخرة في الإمارات العربية المتحدة, luxury apartments UAE, luxury apartments in UAE',
        'excerpt': LUXAPT_AR_EXCERPT,

        # Canonical URLs
        'canonical': canonical,
        'canonical_en': canonical_en,
        'canonical_es': canonical_es,
        'canonical_fr': canonical_fr,

        # Language
        'lang_code': 'ar',

        'robots': (
            'index, follow, '
            'max-image-preview:large, max-snippet:-1'
        ),

        # Open Graph
        'og_type': 'website',
        'og_image': og_image,
        'og_locale': 'ar_AE',

        # SEO report
        'seo_report': (
            seo_report if settings.DEBUG else None
        ),
    })

# ============================================================
# TOWNHOUSES AND VILLAS IN UAE — SPANISH SEO LANDING PAGE
# ============================================================

# SEO Title
THV_ES_SEO_TITLE = (
    'Casas adosadas y villas en los EAU | Lujo y sobre plano'
)

# Meta Title
THV_ES_META_TITLE = (
    'Casas adosadas y villas en venta en los EAU | Spacesmith'
)

# Meta Description
THV_ES_META_DESCRIPTION = (
    'Explore casas adosadas y villas en los EAU, desde viviendas '
    'de lujo en Dubái hasta propiedades sobre plano y listas para '
    'habitar en comunidades exclusivas. Encuentre su hogar ideal '
    'con Spacesmith.'
)

# Primary Keyword
THV_ES_META_KEYWORDS = (
    'Casas adosadas y villas en los EAU'
)

# Search Intent
THV_ES_SEARCH_INTENT = (
    'Transaccional, comercial e informativa'
)

# Excerpt
THV_ES_EXCERPT = (
    'Descubra excepcionales casas adosadas y villas en los EAU, '
    'incluidas residencias de lujo, viviendas frente al agua, '
    'comunidades familiares y proyectos sobre plano con planes '
    'de pago flexibles. Explore oportunidades inmobiliarias '
    'adaptadas a su estilo de vida y objetivos de inversión.'
)


def townhouses_villas_uae_es(request):
    """
    Casas adosadas y villas en los EAU — Spanish landing page.
    """

    # 1. Property
    property_obj = None

    # 2. Enquiry form
    enquiry_form = PropertyEnquiryForm()

    # 3. Handle form submission
    if request.method == 'POST':

        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Townhouses and Villas UAE Landing Page (Spanish)',
            page_title='Casas adosadas y villas en los EAU',
            redirect_url=(
                f"{reverse('properties:townhouses_villas_uae_es')}#enquiry"
            ),
        )

        if response is not None:
            return response

    # 4. Spanish canonical URL
    canonical = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:townhouses_villas_uae_es")}'
    )

    # English canonical URL for hreflang
    canonical_en = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:townhouses_villas_uae")}'
    )

    # 5. SEO metadata
    meta_title, meta_description, seo_report = _audit_seo(
        Property(
            pk=0,
            title='Casas adosadas y villas en los EAU'
        ),
        THV_ES_META_TITLE,
        THV_ES_META_DESCRIPTION,
    )

    # Preserve the original SEO content
    meta_title = THV_ES_META_TITLE
    meta_description = THV_ES_META_DESCRIPTION
    seo_title = THV_ES_SEO_TITLE

    # 6. Open Graph image
    og_image = (
        f'{SITE_URL.rstrip("/")}/static/img/townvillaheroimg.webp'
    )

    # 7. Render Spanish landing page
    return render(request, 'townhouses_villas_uae_spanish.html', {

        # Property
        'property': property_obj,

        # Enquiry form
        'enquiry_form': enquiry_form,

        # SEO
        'seo_title': seo_title,
        'meta_title': meta_title,
        'meta_description': meta_description,
        'meta_keywords': f'{THV_ES_META_KEYWORDS}, townhouses and villas in UAE',
        'search_intent': THV_ES_SEARCH_INTENT,
        'excerpt': THV_ES_EXCERPT,
        'canonical': canonical,
        'canonical_en': canonical_en,
        'lang_code': 'es',
        'robots': (
            'index, follow, '
            'max-image-preview:large, max-snippet:-1'
        ),

        # Open Graph
        'og_type': 'website',
        'og_image': og_image,

        # SEO report
        'seo_report': (
            seo_report if settings.DEBUG else None
        ),
    })


    # ============================================================
# TOWNHOUSES AND VILLAS IN UAE — FRENCH SEO LANDING PAGE
# ============================================================

THV_FR_SEO_TITLE = (
    'Maisons de ville et villas aux EAU | Luxe et sur plan'
)

THV_FR_META_TITLE = (
    'Maisons de ville et villas à vendre aux EAU | Spacesmith'
)

THV_FR_META_DESCRIPTION = (
    'Découvrez les maisons de ville et villas aux EAU, '
    'des résidences de luxe à Dubaï aux biens sur plan et achevés '
    'dans des communautés haut de gamme. '
    'Trouvez votre logement idéal avec Spacesmith.'
)

THV_FR_PRIMARY_KEYWORD = (
    'Maisons de ville et villas aux EAU'
)

THV_FR_SEARCH_INTENT = (
    'Transactionnelle, commerciale et informationnelle'
)

THV_FR_EXCERPT = (
    'Découvrez des maisons de ville et villas exceptionnelles aux EAU, '
    'notamment des résidences de luxe, des logements en bord de mer, '
    'des communautés adaptées aux familles et des programmes sur plan '
    'avec des modalités de paiement flexibles. '
    'Explorez les opportunités immobilières adaptées à votre mode de vie '
    'et à vos objectifs d’investissement.'
)


def townhouses_villas_uae_fr(request):
    """
    Townhouses and Villas in UAE — French landing page.
    """

    # 1. Property
    property_obj = None

    # 2. Enquiry form
    enquiry_form = PropertyEnquiryForm()

    # 3. Handle form submission
    if request.method == 'POST':

        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Townhouses and Villas UAE Landing Page (French)',
            page_title='Maisons de ville et villas aux EAU',
            redirect_url=(
                f"{reverse('properties:townhouses_villas_uae_fr')}#enquiry"
            ),
        )

        if response is not None:
            return response

    # 4. French canonical URL
    canonical = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:townhouses_villas_uae_fr")}'
    )

    # English canonical URL
    canonical_en = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:townhouses_villas_uae")}'
    )

    # Spanish canonical URL
    canonical_es = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:townhouses_villas_uae_es")}'
    )

    # 5. SEO metadata
    meta_title, meta_description, seo_report = _audit_seo(
        Property(
            pk=0,
            title='Maisons de ville et villas aux EAU'
        ),
        THV_FR_META_TITLE,
        THV_FR_META_DESCRIPTION,
    )

    meta_title = THV_FR_META_TITLE
    meta_description = THV_FR_META_DESCRIPTION
    seo_title = THV_FR_SEO_TITLE

    # 6. Open Graph image
    og_image = (
        f'{SITE_URL.rstrip("/")}/static/img/townvillaheroimg.webp'
    )

    # 7. Render French landing page
    return render(request, 'townhouses_villas_uae_french.html', {

        # Property
        'property': property_obj,

        # Form
        'enquiry_form': enquiry_form,

        # SEO
        'seo_title': seo_title,
        'meta_title': meta_title,
        'meta_description': meta_description,
        'meta_keywords': f'{THV_FR_PRIMARY_KEYWORD}, townhouses and villas in UAE',
        'search_intent': THV_FR_SEARCH_INTENT,
        'excerpt': THV_FR_EXCERPT,

        # Canonical URLs
        'canonical': canonical,
        'canonical_en': canonical_en,
        'canonical_es': canonical_es,

        # Language
        'lang_code': 'fr',

        # Robots
        'robots': (
            'index, follow, '
            'max-image-preview:large, max-snippet:-1'
        ),

        # Open Graph
        'og_type': 'website',
        'og_image': og_image,
        'og_locale': 'fr_FR',

        # SEO report
        'seo_report': (
            seo_report if settings.DEBUG else None
        ),
    })


    # ============================================================
# TOWNHOUSES AND VILLAS IN UAE — ARABIC SEO LANDING PAGE
# ============================================================

THV_AR_SEO_TITLE = (
    'التاون هاوس والفلل في الإمارات | منازل فاخرة وعلى المخطط'
)

THV_AR_META_TITLE = (
    'تاون هاوس وفلل للبيع في الإمارات | Spacesmith'
)

THV_AR_META_DESCRIPTION = (
    'استكشف التاون هاوس والفلل في الإمارات، '
    'من المنازل الفاخرة في دبي إلى العقارات الجاهزة '
    'وعلى المخطط في المجمعات الراقية. '
    'اعثر على منزلك المثالي مع Spacesmith.'
)

THV_AR_PRIMARY_KEYWORD = (
    'التاون هاوس والفلل في الإمارات العربية المتحدة'
)

THV_AR_SEARCH_INTENT = (
    'إتمام المعاملات، والبحث التجاري والمعلوماتي'
)

THV_AR_EXCERPT = (
    'اكتشف منازل تاون هاوس وفللاً استثنائية في أنحاء الإمارات، '
    'بما فيها المساكن الفاخرة والمنازل المطلة على الواجهات المائية '
    'والمجمعات المناسبة للعائلات والمشاريع على المخطط '
    'ذات خطط الدفع المرنة. '
    'استكشف الفرص العقارية التي تناسب نمط حياتك وأهدافك الاستثمارية.'
)


def townhouses_villas_uae_ar(request):
    """
    Townhouses and Villas in UAE — Arabic landing page.
    """

    # 1. Property
    property_obj = None

    # 2. Enquiry form
    enquiry_form = PropertyEnquiryForm()

    # 3. Handle form submission
    if request.method == 'POST':

        enquiry_form, response = _handle_landing_enquiry(
            request,
            property_obj=property_obj,
            source='Townhouses and Villas UAE Landing Page (Arabic)',
            page_title='التاون هاوس والفلل في الإمارات العربية المتحدة',
            redirect_url=(
                f"{reverse('properties:townhouses_villas_uae_ar')}#enquiry"
            ),
        )

        if response is not None:
            return response

    # 4. Arabic canonical URL
    canonical = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:townhouses_villas_uae_ar")}'
    )

    # English canonical URL
    canonical_en = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:townhouses_villas_uae")}'
    )

    # Spanish canonical URL
    canonical_es = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:townhouses_villas_uae_es")}'
    )

    # French canonical URL
    canonical_fr = (
        f'{SITE_URL.rstrip("/")}'
        f'{reverse("properties:townhouses_villas_uae_fr")}'
    )

    # 5. SEO metadata
    meta_title, meta_description, seo_report = _audit_seo(
        Property(
            pk=0,
            title='التاون هاوس والفلل في الإمارات العربية المتحدة'
        ),
        THV_AR_META_TITLE,
        THV_AR_META_DESCRIPTION,
    )

    meta_title = THV_AR_META_TITLE
    meta_description = THV_AR_META_DESCRIPTION
    seo_title = THV_AR_SEO_TITLE

    # 6. Open Graph image
    og_image = (
        f'{SITE_URL.rstrip("/")}/static/img/townvillaheroimg.webp'
    )

    # 7. Render Arabic landing page
    return render(request, 'townhouses_villas_uae_arabic.html', {

        # Property
        'property': property_obj,

        # Form
        'enquiry_form': enquiry_form,

        # SEO
        'seo_title': seo_title,
        'meta_title': meta_title,
        'meta_description': meta_description,
        'meta_keywords': f'{THV_AR_PRIMARY_KEYWORD}, townhouses and villas in UAE',
        'search_intent': THV_AR_SEARCH_INTENT,
        'excerpt': THV_AR_EXCERPT,

        # Canonical URLs
        'canonical': canonical,
        'canonical_en': canonical_en,
        'canonical_es': canonical_es,
        'canonical_fr': canonical_fr,

        # Language
        'lang_code': 'ar',
        'text_direction': 'rtl',

        # Robots
        'robots': (
            'index, follow, '
            'max-image-preview:large, max-snippet:-1'
        ),

        # Open Graph
        'og_type': 'website',
        'og_image': og_image,
        'og_locale': 'ar_AE',

        # SEO report
        'seo_report': (
            seo_report if settings.DEBUG else None
        ),
    })
=======
"""
properties/views.py — Spacesmith listings, powered by the XOPP CRM.

Every property, developer and area now comes from XOPP through
properties/services/xopp_service.py. Nothing is read from the local Property,
DeveloperCompany or District tables.

The templates don't need rewriting: properties reach them as objects that
answer the same names the old models did (property.city.name,
property.developer_company.logo.url, property.grouped_apartments.all ...).
See wrap_property() in the service.

Filter params: city, district, type, developer, unit_type,
               bedrooms (minimum), price_min, price_max, sort, q, page
"""

import json
import logging
import re
from functools import lru_cache
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.core.mail import EmailMultiAlternatives
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.urls import reverse
from django.utils.html import strip_tags
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import slugify

from properties.forms import PropertyEnquiryForm
from properties.services.xopp_service import (
    ImageRef,
    Obj,
    XOPPAPIError,
    XOPPService,
    card_image,
    clean_description,
    wrap_list,
    wrap_property,
)

logger = logging.getLogger(__name__)

SITE_URL = getattr(settings, 'SITE_URL', 'https://spacesmith.ae').rstrip('/')
BRAND = 'Spacesmith Real Estate'
IGNORED_PARAMS = {'page', 'gclid', 'fbclid', 'msclkid'}

PAGE_SIZE = 12
UNIT_ROWS_SHOWN = 50
ELLINGTON_PROPERTY_SLUG = 'al-yalayis-1/dubai/ellington-master-community-al-yalayis-1'

SORT_OPTIONS = ('priority', 'newest', 'oldest', 'price_asc', 'price_desc')
DEFAULT_SORT = 'priority'

FILTER_KEYS = (
    'city', 'district', 'type', 'developer', 'unit_type',
    'bedrooms', 'price_min', 'price_max', 'sort', 'q',
)

# Facets that make a real landing page. These stay indexable and keep their
# own canonical.
INDEXABLE_FACETS = ('city', 'unit_type')

STATUS_READY = 'ready'
STATUS_OFFPLAN = 'off-plan'

DEVELOPERS_URL = f'{SITE_URL}/properties/developers/'
AREAS_URL = f'{SITE_URL}/properties/areas/'
MAP_URL = f'{SITE_URL}/properties/map/'
MAP_PIN_LIMIT = 2000

# Google's display windows. Titles over 60 get cut with an ellipsis;
# descriptions under 120 look thin and over 160 get truncated mid-sentence.
TITLE_MAX = 60
DESC_MIN = 120
DESC_MAX = 160

ADMIN_EMAIL = getattr(settings, 'ADMIN_EMAIL', 'hello@spacesmithrealestate.com')
FROM_EMAIL = getattr(settings, 'DEFAULT_FROM_EMAIL',
                     'Spacesmith Real Estate <hello@spacesmithrealestate.com>')


# ─────────────────────────────────────────
# DEVELOPER PRIORITY — client's builder focus list
# ─────────────────────────────────────────
# Order = priority. Each element is a tuple of developer slugs sharing a rank.
#
# XOPP slugs are slugify(developer_name). A slug matches a rank if it is the
# same as an entry below, or starts with it plus "-" — so XOPP's
# "damac-properties" or "emaar-properties" still land on ('damac',) and
# ('emaar',). If XOPP spells a developer some other way, map it in
# DEVELOPER_SLUG_ALIASES (XOPP slug -> slug used below).
#
# Anything unmatched sorts after every ranked developer, newest first.
#
# Not yet in XOPP (from the client's lists — add the slug here once they appear):
#   Tier 1:  Al Barari, Dubai Holding, DIFC
#   Tier 2:  Ohana Development
#   Tier 3:  Fakhruddin Properties
#   Tie-ups: Muraba, CG Developers, Time Properties, Grovy Developers,
#            Invespy Properties, Savills/DIFC, Sanzen Development,
#            Jamal Living-Better Homes, SBK Real Estate/Alyakka,
#            Lapis Properties, Deca Properties, Alishaan Development

DEVELOPER_PRIORITY = [
    # ── TIER 1 ──────────────────────────────────────────────
    ('binghatti',),
    ('damac',),
    ('danube-properties', 'danube'),
    ('nshama',),
    ('emaar',),
    ('azizi',),
    ('majid-al-futtaim-group', 'majid-al-futtaim'),
    ('deyaar',),
    ('omniyat',),
    ('arada-properties', 'arada'),
    ('wasl',),
    ('aldar',),
    ('ellington-properties', 'ellington'),
    ('sobha',),
    ('alef-group', 'alef'),
    ('imtiaz',),
    ('dubai-south',),

    # ── TIER 2 ──────────────────────────────────────────────
    ('vincitore',),
    ('mag',),
    ('union-properties',),
    ('samana-developers', 'samana'),
    ('select-group',),
    ('beyond',),
    ('hre-development',),
    ('hh',),
    ('dubai-invesment', 'dubai-investments'),

    # ── TIER 3 ──────────────────────────────────────────────
    ('skyline-builders',),
    ('aqua-properties',),
    ('tiger-properties',),
    ('reportage',),
    ('object-1',),
    ('al-ghurair',),
    ('leos',),
    ('kasco-development',),
    ('bnw-developments',),
    ('reef-luxury-development',),
    ('peace-homes-development',),
    ('dugasta',),
    ('mira-developments',),

    # ── WIDER "BUILDER TIE-UPS" ROSTER ──────────────────────
    ('alhabtoor-group',),
    ('stamn-development',),
    ('seven-tides',),
    ('liv-developers',),
    ('pantheon-development',),
    ('prescott',),
    ('ahs-properties',),
    ('nakheel', 'meraas', 'dubai-properties', 'meydan'),  # "DHRE" group
    ('rak-properties',),
    ('avenew-real-estate',),
    ('takmeel-real-estate',),
    ('tarrad-real-estate',),
    ('emirates-properties',),
    ('amber',),
    ('expo-city',),
    ('gulf-land',),
    ('meraki-developers',),
    ('oro24',),
    ('tabeer-developments',),
    ('irth',),
    ('ays-developments',),
    ('empire-development',),
    ('anax-developments',),
    ('major-developments',),
    ('one-development',),
    ('mr-eight-development',),
    ('oksa-developer',),
    ('symbolic',),
    ('palma-holding',),
    ('abou-eid-real-estate',),
    ('nine-development',),
    ('iman-developers',),
]

# XOPP slug -> a slug used in DEVELOPER_PRIORITY, for spellings that don't match.
DEVELOPER_SLUG_ALIASES = {
    # 'damac-properties-co-llc': 'damac',
}

_PRIORITY_RANK = {
    slug: rank for rank, group in enumerate(DEVELOPER_PRIORITY) for slug in group
}
_UNRANKED = len(DEVELOPER_PRIORITY)


@lru_cache(maxsize=4096)
def _dev_rank(dev_slug):
    """Priority rank for a developer slug (0 = highest)."""
    if not dev_slug:
        return _UNRANKED
    dev_slug = DEVELOPER_SLUG_ALIASES.get(dev_slug, dev_slug)
    if dev_slug in _PRIORITY_RANK:
        return _PRIORITY_RANK[dev_slug]
    # longest prefix wins: "dubai-properties-group" -> dubai-properties, not dubai-south
    matches = [s for s in _PRIORITY_RANK if dev_slug.startswith(f'{s}-')]
    return _PRIORITY_RANK[max(matches, key=len)] if matches else _UNRANKED


# ─────────────────────────────────────────
# XOPP CATALOGUE
# ─────────────────────────────────────────
def _service():
    return XOPPService()


def _catalog(include_hidden=False):
    """
    Every live XOPP property as a normalized dict. Returns [] (and logs) if
    XOPP is unreachable and there's no stale copy, so a list page renders
    empty instead of a 500.
    """
    try:
        props = _service().get_properties()
    except XOPPAPIError as exc:
        logger.error('XOPP catalogue unavailable: %s', exc)
        return []

    live = [
        p for p in props
        if p.get('slug')
        and p.get('is_active', True) is not False
        and p.get('is_published', True) is not False
    ]
    if include_hidden:
        return live
    return [p for p in live if p['slug'] != ELLINGTON_PROPERTY_SLUG]


def _base_items(status_slug=None):
    items = _catalog()
    if status_slug:
        items = [p for p in items if p.get('status_slug') == status_slug]
    return items


def xopp_home_context():
    """Search options and newest properties for the home page."""
    items = _catalog()

    locations = []
    for city in _choices(items, 'city_slug', 'city_name'):
        districts = _choices([p for p in items if p.get('city_slug') == city.slug],
                             'district_slug', 'district_name')
        if districts:
            locations.append({'city': city, 'districts': districts})

    # The slider's top end means "no limit", so a few trophy listings
    # shouldn't stretch it until the normal range is unusable.
    step = 500000
    top = min(max((p['price_value'] for p in items if p.get('price_value')), default=20000000),
              50000000)

    newest = sorted((p for p in items if p.get('cover_image')), key=_newest_key, reverse=True)
    return {
        'locations': locations,
        'types': _type_choices(items),
        'bedroom_options': [b for b in range(1, 6)
                            if any((p.get('bedrooms_max') or 0) >= b for p in items)],
        'max_price': int(-(-top // step) * step),
        'price_step': step,
        'featured_properties': wrap_list(newest[:8]),
    }


def _unavailable():
    """XOPP down and nothing cached: a 503 tells Google to come back, a 404 would deindex."""
    response = HttpResponse(
        'Listings are temporarily unavailable. Please try again in a few minutes.',
        status=503,
    )
    response['Retry-After'] = '600'
    return response


def _newest_key(p):
    try:
        pid = int(p.get('id') or 0)
    except (TypeError, ValueError):
        pid = 0
    return (p.get('created_sort') or '', pid)


def _sort(items, sort_key):
    items = list(items)
    if sort_key == 'oldest':
        items.sort(key=_newest_key)
    elif sort_key == 'price_asc':
        items.sort(key=lambda p: (p.get('price_value') is None, p.get('price_value') or 0))
    elif sort_key == 'price_desc':
        items.sort(key=lambda p: (p.get('price_value') is None, -(p.get('price_value') or 0)))
    else:
        items.sort(key=_newest_key, reverse=True)
        if sort_key != 'newest':
            # 'priority' (default): client's builder order, newest first inside a rank.
            # Python's sort is stable, so the newest-first order survives.
            items.sort(key=lambda p: _dev_rank(p.get('developer_slug', '')))
    return items


def _choices(items, slug_key, name_key):
    """Unique (slug, name) pairs from the catalogue, as objects, sorted by name."""
    seen = {}
    for p in items:
        slug, name = p.get(slug_key), p.get(name_key)
        if slug and name and slug not in seen:
            seen[slug] = Obj(slug=slug, name=name)
    return sorted(seen.values(), key=lambda o: o.name.lower())


def _type_choices(items):
    """Individual types: "Apartment, Duplex" offers Apartment and Duplex."""
    seen = {}
    for p in items:
        for name in p.get('unit_types') or []:
            seen.setdefault(slugify(name), name)
    return sorted((Obj(slug=slug, name=name) for slug, name in seen.items() if slug),
                  key=lambda o: o.name.lower())


def _name_for(choices, slug):
    return next((c.name for c in choices if c.slug == slug), '')


def _years(items):
    return sorted({p['handover_year'] for p in items if p.get('handover_year')})


def _min_price(items):
    prices = [p['price_value'] for p in items if p.get('price_value')]
    return min(prices) if prices else None


def _paginate(items, number):
    """Paginate raw dicts, then wrap only the visible page for the template."""
    paginator = Paginator(items, PAGE_SIZE)
    page_obj = paginator.get_page(number or 1)
    page_obj.object_list = wrap_list(page_obj.object_list)
    return paginator, page_obj


# ─────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────
def _clean_url(request):
    """Drop empty params and ?page=1 — both create duplicate URLs."""
    cleaned, changed = {}, False

    for key in request.GET.keys():
        values = [v for v in request.GET.getlist(key) if v.strip()]
        if key == 'page' and values and values[0] == '1':
            changed = True
            continue
        if len(values) != len(request.GET.getlist(key)):
            changed = True
        if values:
            cleaned[key] = values

    if not changed:
        return None
    url = request.path
    if cleaned:
        url += '?' + urlencode(cleaned, doseq=True)
    return redirect(url)


def _read(request):
    return {k: request.GET.get(k, '').strip() for k in FILTER_KEYS}


def _filtered(items, active):
    """
    Python-side filtering of XOPP dicts. `bedrooms` is a MINIMUM, matching
    the '2+' labels in the UI.
    """
    out = items

    for key, field in (('city', 'city_slug'), ('district', 'district_slug'),
                       ('developer', 'developer_slug')):
        if active[key]:
            out = [p for p in out if p.get(field) == active[key]]

    # `type` and the older `unit_type` read the same XOPP field
    for wanted in {slugify(active['type']), slugify(active['unit_type'])} - {''}:
        out = [p for p in out if wanted in (p.get('type_slugs') or [])]

    if active['bedrooms'] == 'studio':
        out = [p for p in out if p.get('bedrooms_min') == 0]
    elif active['bedrooms'].isdigit():
        minimum = int(active['bedrooms'])
        out = [p for p in out
               if p.get('bedrooms_max') is not None and p['bedrooms_max'] >= minimum]

    # A project matches if its price range touches the requested range, so a
    # project from AED 900k still shows under "max 1M".
    for key in ('price_min', 'price_max'):
        if not active[key]:
            continue
        try:
            value = float(active[key])
        except ValueError:
            continue
        if key == 'price_min':
            out = [p for p in out if (p.get('price_to_value') or 0) >= value]
        else:
            out = [p for p in out if p.get('price_value') and p['price_value'] <= value]

    if active['q']:
        term = active['q'].lower()
        out = [p for p in out if term in p.get('search_text', '')]

    sort_key = active['sort'] if active['sort'] in SORT_OPTIONS else DEFAULT_SORT
    return _sort(out, sort_key)


def _facets(scope, active):
    """
    Dropdowns scoped to real inventory — never offer a choice that leads to
    an empty page.
    """
    in_city = ([p for p in scope if p.get('city_slug') == active['city']]
               if active['city'] else scope)

    logos = {}
    for p in scope:
        if p.get('developer_logo'):
            logos.setdefault(p.get('developer_slug'), p['developer_logo'])
    developers = _choices(scope, 'developer_slug', 'developer_name')
    for d in developers:
        d.logo = ImageRef(logos.get(d.slug, ''))

    return {
        'cities': _choices(scope, 'city_slug', 'city_name'),
        'districts': _choices(in_city, 'district_slug', 'district_name'),
        'types': _type_choices(scope),
        'developers': developers,
        'unit_types': sorted({u for p in scope for u in p.get('unit_types') or []},
                             key=str.lower),
    }


def _pick(candidates, limit=60):
    """First candidate that fits. Never truncate-then-append — that overshoots."""
    for c in candidates:
        if len(c) <= limit:
            return c
    return min(candidates, key=len)[:limit].rsplit(' ', 1)[0]


def _describe(text, filler=None, low=120, high=160):
    text = ' '.join(text.split())
    if len(text) < low and filler and len(f'{text} {filler}') <= high:
        text = f'{text} {filler}'
    if len(text) > high:
        text = text[:high - 3].rsplit(' ', 1)[0].rstrip('.,;:') + '...'
    return text


def _city_path(city_slug, unit_type=''):
    """Clean, parameter-free URL path for a city (and optional unit type)."""
    path = f'/properties/city/{city_slug}/'
    if unit_type:
        path += f'{slugify(unit_type)}/'
    return path


def _type_path(type_slug):
    """Clean, parameter-free URL path for a property type."""
    return f'/properties/type/{type_slug}/'


def _offplan_path(city=None, page=None):
    path = '/properties/off-plan/'
    if city:
        path += f'{city}/'
    if page and page > 1:
        path += f'page/{page}/'
    return path


def _active_context(active):
    return {
        'active_city': active['city'],
        'active_district': active['district'],
        'active_type': active['type'] or slugify(active['unit_type']),
        'active_developer': active['developer'],
        'active_unit_type': active['unit_type'],
        'active_bedrooms': active['bedrooms'],
        'active_price_min': active['price_min'],
        'active_price_max': active['price_max'],
        'active_sort': active['sort'] or DEFAULT_SORT,
        'active_search': active['q'],
    }


# ─────────────────────────────────────────
# ALL PROPERTIES
# ─────────────────────────────────────────
def property_list(request, city=None, ptype=None, unit_type=None, page=None):

    catalog = _base_items()

    active = _read(request)
    used = {k for k in request.GET if request.GET.get(k, '').strip()}

    query_page = request.GET.get('page', '').strip()
    query_page = int(query_page) if query_page.isdigit() else None
    page_suffix = f'page/{query_page}/' if query_page and query_page > 1 else ''

    # ── ?status=off-plan / ?status=ready → their own pages, filters kept ──
    status_param = request.GET.get('status', '').strip()
    if status_param in (STATUS_OFFPLAN, STATUS_READY):
        target = f'/properties/{status_param}/'
        rest = {k: v for k, v in request.GET.items() if k not in ('status', 'page') and v.strip()}
        if city:
            rest.setdefault('city', city)
        if ptype or unit_type:
            rest.setdefault('type', ptype or unit_type)
        return redirect(target + (f'?{urlencode(rest)}' if rest else ''), permanent=True)

    known_types = {o.slug for o in _type_choices(catalog)}
    known_cities = {o.slug for o in _choices(catalog, 'city_slug', 'city_name')}

    # ── Only a type, or only a city (+ type) → clean URL ────
    # Any other filter stays in the query string, or it would be lost.
    if city is None and ptype is None:
        wanted_type = active['type'] or slugify(active['unit_type'])
        if active['city'] in known_cities and used <= {'city', 'type', 'unit_type', 'page'}:
            if not wanted_type or wanted_type in known_types:
                return redirect(_city_path(active['city'], wanted_type) + page_suffix,
                                permanent=True)
        if active['type'] in known_types and used <= {'type', 'page'}:
            return redirect(_type_path(active['type']) + page_suffix, permanent=True)

    # ── Only ?page=N → /page/N/ ─────────────────────────────
    if query_page and used == {'page'}:
        base = re.sub(r'page/\d+/$', '', request.path)
        return redirect(base + page_suffix, permanent=True)

    # ── Existing legacy URL cleanup ─────────────────────────
    bounce = _clean_url(request)
    if bounce:
        return bounce

    if query_page:
        page = query_page

    # ── Clean type route ────────────────────────────────────
    # When the catalogue is empty (XOPP down), skip the 404 checks: a 404
    # would get these pages dropped from Google over a temporary outage.
    if ptype is not None:
        if catalog and ptype not in known_types:
            # old combined URLs, e.g. /type/apartment-duplex/ -> /type/apartment/
            combined = next((p for p in catalog if p.get('type_slug') == ptype), None)
            if combined and combined.get('type_slugs'):
                return redirect(_type_path(combined['type_slugs'][0]), permanent=True)
            raise Http404('Unknown property type')
        active['type'] = ptype

    # ── Clean city routes ───────────────────────────────────
    path_unit_slug = ''

    if city is not None:
        if catalog and city not in known_cities:
            raise Http404('Unknown city')

        active['city'] = city

        if unit_type:
            options = {
                slugify(u): u
                for p in catalog if p.get('city_slug') == city
                for u in p.get('unit_types') or []
            }
            if catalog and unit_type not in options and unit_type not in known_types:
                raise Http404('Unknown unit type for this city')

            active['unit_type'] = options.get(unit_type, unit_type.replace('-', ' ').title())
            path_unit_slug = unit_type

    # ── FILTER + PAGINATE ───────────────────────────────────
    scope = catalog
    qs = _filtered(scope, active)
    paginator, page_obj = _paginate(qs, page)
    page = page_obj.number

    facets = _facets(scope, active)

    # ── SEO ──
    page_tag = f' | Page {page}' if page > 1 else ''

    seo_city = active.get('city', '').strip()
    seo_district = active.get('district', '').strip()
    seo_type = active.get('type', '').strip()
    seo_developer = active.get('developer', '').strip()
    seo_unit_type = active.get('unit_type', '').strip()
    seo_bedrooms = request.GET.get('bedrooms', '').strip()
    seo_search = request.GET.get('q', '').strip()

    city_name = _name_for(facets['cities'], seo_city) if seo_city else ''
    district_name = _name_for(facets['districts'], seo_district) if seo_district else ''
    type_name = _name_for(facets['types'], seo_type) if seo_type else ''
    developer_name = _name_for(facets['developers'], seo_developer) if seo_developer else ''

    # SEARCH
    if seo_search:
        meta_title = f'{seo_search.title()} Properties for Sale{page_tag} | {BRAND}'
        meta_description = _describe(
            f'Browse properties matching {seo_search} for sale '
            f'in Dubai & the UAE. Explore available properties, '
            f'prices, locations and project details.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # CITY + DISTRICT + UNIT TYPE
    elif city_name and district_name and seo_unit_type:
        meta_title = (f'{seo_unit_type.title()} Properties Sale in '
                      f'{district_name}, {city_name}{page_tag} | {BRAND}')
        meta_description = _describe(
            f'Browse {seo_unit_type.lower()} properties sale in '
            f'{district_name}, {city_name}. Explore available properties, '
            f'prices and investment opportunities.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # CITY + UNIT TYPE
    elif city_name and seo_unit_type:
        meta_title = (f'{seo_unit_type.title()} Properties Sale in '
                      f'{city_name}{page_tag} | {BRAND}')
        meta_description = _describe(
            f'Browse {seo_unit_type.lower()} properties for sale '
            f'in {city_name}. Explore available properties, prices, '
            f'locations and investment opportunities.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # CITY + DISTRICT + PROPERTY TYPE
    elif city_name and district_name and type_name:
        meta_title = (f'{type_name} for Sale in {district_name}, '
                      f'{city_name}{page_tag} | {BRAND}')
        meta_description = _describe(
            f'Browse {type_name.lower()} for sale in {district_name}, '
            f'{city_name}. Explore ready and off-plan properties with '
            f'prices and project details.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # CITY + PROPERTY TYPE
    elif city_name and type_name:
        meta_title = f'{type_name} for Sale in {city_name}{page_tag} | {BRAND}'
        meta_description = _describe(
            f'Browse {type_name.lower()} for sale in {city_name}. '
            f'Explore available properties, prices and project details.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # CITY + DEVELOPER
    elif city_name and developer_name:
        meta_title = f'{developer_name} Properties Sale in {city_name}{page_tag} | {BRAND}'
        meta_description = _describe(
            f'Explore {developer_name} properties for sale in {city_name}. '
            f'Browse available projects, prices and property details.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # CITY + BEDROOM
    elif city_name and seo_bedrooms:
        beds_label = 'Studio' if seo_bedrooms == 'studio' else f'{seo_bedrooms}+ Bedroom'
        meta_title = (f'{beds_label} Properties Sale in '
                      f'{city_name}{page_tag} | {BRAND}')
        meta_description = _describe(
            f'Browse {beds_label.lower()} properties sale in '
            f'{city_name}. Explore apartments, villas and residential '
            f'properties.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # CITY ONLY
    elif city_name:
        meta_title = f'Properties Sale in {city_name}{page_tag} | {BRAND}'
        meta_description = _describe(
            f'Browse {paginator.count} properties sale in {city_name}. '
            f'Explore apartments, villas and penthouses, including ready '
            f'and off-plan properties.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # UNIT TYPE ONLY
    elif seo_unit_type:
        meta_title = f'{seo_unit_type.title()} Properties for Sale{page_tag} | {BRAND}'
        meta_description = _describe(
            f'Browse {seo_unit_type.lower()} properties for sale '
            f'in Dubai & the UAE. Explore available properties and '
            f'investment opportunities.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # PROPERTY TYPE ONLY
    elif type_name:
        meta_title = f'{type_name} for Sale in Dubai & the UAE{page_tag} | {BRAND}'
        meta_description = _describe(
            f'Browse {type_name.lower()} for sale in Dubai & the UAE. '
            f'Explore available properties, prices and project details.',
            filler=f'Expert guidance from {BRAND}.',
        )

    # STATIC
    else:
        meta_title = f'Properties Sale in Dubai & UAE{page_tag}|{BRAND}'
        meta_description = _describe(
            f'Browse {paginator.count} properties in Dubai & the UAE — '
            f'apartments, villas and penthouses, ready and off-plan.',
            filler=f'Expert guidance from {BRAND}.',
        )

    if page > 1:
        meta_description = f'Page {page} — {meta_description}'[:160]

    # ── SEO CANONICAL / ROBOTS ─────────────────────────────
    filter_params = {
        k for k in request.GET
        if request.GET.get(k, '').strip()
        and k not in IGNORED_PARAMS
        and not k.startswith('utm_')
    }
    filtered = bool(filter_params)

    if city is not None:
        base_path = _city_path(active['city'], active['unit_type'] if path_unit_slug else '')
    elif ptype is not None:
        base_path = _type_path(ptype)
    else:
        base_path = '/properties/'

    def url_for(target_page=None):
        url = f'{SITE_URL}{base_path}'
        if target_page and target_page > 1:
            url += f'page/{target_page}/'
        return url

    # what the URL path already says doesn't belong in the pagination links
    in_path = ({'city'} | ({'unit_type'} if path_unit_slug else set()) if city is not None else
               {'type'} if ptype is not None else set())

    canonical_url = url_for(None) if filtered else url_for(page)
    robots = ('noindex, follow' if filtered
              else 'index, follow, max-image-preview:large, max-snippet:-1')

    return render(request, 'property_list.html', {
        'page_obj': page_obj,
        'properties': page_obj.object_list,
        'total_count': paginator.count,
        'page_range': paginator.get_elided_page_range(page, on_each_side=1, on_ends=1),
        'querystring': urlencode({k: v for k, v in active.items() if v and k not in in_path}),
        'list_path': base_path,

        **facets,
        **_active_context(active),
        'has_filters': any(active.values()),

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': canonical_url,
        'robots': robots,
        'rel_prev': url_for(page_obj.previous_page_number()) if page_obj.has_previous() else None,
        'rel_next': url_for(page_obj.next_page_number()) if page_obj.has_next() else None,
    })


# ─────────────────────────────────────────
# EMAIL + ENQUIRIES
# ─────────────────────────────────────────
def _attach_property(enquiry, prop=None, fallback_title=''):
    """
    Enquiries are saved as General Enquiries: properties live in XOPP, so there
    is no local row to link to. The property goes in the subject, and its link
    in the message. `property` is a plain attribute for the email templates.
    """
    title = (prop.title if prop else '') or fallback_title
    enquiry.property = prop or Obj(title=title)
    enquiry.property_title = title
    enquiry.subject = title[:255]


def _enquiry_title(enquiry):
    title = getattr(enquiry, 'property_title', '') or ''
    return title or 'Property enquiry'


def _send_property_admin_email(enquiry):
    title = _enquiry_title(enquiry)
    subject = f'New enquiry: {title} — {enquiry.name}'
    html = render_to_string('emails/property_enquiry_admin.html',
                            {'enquiry': enquiry, 'property_title': title})
    msg = EmailMultiAlternatives(subject, strip_tags(html), FROM_EMAIL, [ADMIN_EMAIL])
    msg.attach_alternative(html, 'text/html')
    if enquiry.email:
        msg.reply_to = [enquiry.email]     # replying goes straight to the lead
    msg.send(fail_silently=False)


def _send_property_client_email(enquiry):
    title = _enquiry_title(enquiry)
    subject = f'Thank you for your enquiry — {title}'
    html = render_to_string('emails/property_enquiry_client.html',
                            {'enquiry': enquiry, 'property_title': title})
    msg = EmailMultiAlternatives(subject, strip_tags(html), FROM_EMAIL, [enquiry.email])
    msg.attach_alternative(html, 'text/html')
    msg.send(fail_silently=True)


def _send_enquiry_emails(enquiry, label):
    for sender, who in ((_send_property_admin_email, 'admin'),
                        (_send_property_client_email, 'client')):
        try:
            sender(enquiry)
        except Exception as exc:
            logger.error('%s enquiry %s email failed: %s', label, who, exc)


def _save_enquiry(request, form, prop, source, fallback_title=''):
    """Save + email. Returns True on success; on failure logs and flashes an error."""
    enquiry = form.save(commit=False)
    _attach_property(enquiry, prop, fallback_title)
    enquiry.source = source
    typed_message = enquiry.message
    if prop and prop.slug:
        enquiry.message = f'{typed_message}\n\nProperty: {SITE_URL}/properties/{prop.slug}/'.strip()
    try:
        enquiry.save()
    except Exception:
        logger.exception('Saving %s enquiry failed', source)
        messages.error(request, 'Sorry, we couldn\u2019t save your enquiry. Please call or '
                                'WhatsApp us directly and we\u2019ll help right away.')
        return False
    enquiry.message = typed_message      # the emails already show the property
    _send_enquiry_emails(enquiry, source)
    messages.success(request, 'Thank you. Your enquiry has been received — our team will '
                              'be in touch within 24 hours.')
    return True


# ─────────────────────────────────────────
# PROPERTY DETAIL — helpers
# ─────────────────────────────────────────
def _audit_seo(property_obj, title, description):
    """
    Guarantee the final strings sit inside the display windows, and log which
    property is at fault when a meta field is out of range.

    Returns (title, description, report).
    """
    if len(title) > TITLE_MAX:
        logger.warning('SEO: meta_title %d chars (max %d) on property #%s "%s" — trimmed',
                       len(title), TITLE_MAX, property_obj.pk, property_obj.title)
        title = title[:TITLE_MAX].rsplit(' ', 1)[0].rstrip(' -–—|,')

    if len(description) > DESC_MAX:
        logger.warning('SEO: meta_description %d chars (max %d) on property #%s — trimmed',
                       len(description), DESC_MAX, property_obj.pk)
        description = description[:DESC_MAX - 3].rsplit(' ', 1)[0].rstrip('.,;:') + '...'
    elif len(description) < DESC_MIN:
        logger.warning('SEO: meta_description only %d chars (min %d) on property #%s — '
                       'add a longer description in XOPP',
                       len(description), DESC_MIN, property_obj.pk)

    report = {
        'title_len': len(title),
        'title_max': TITLE_MAX,
        'title_ok': len(title) <= TITLE_MAX,
        'description_len': len(description),
        'description_min': DESC_MIN,
        'description_max': DESC_MAX,
        'description_ok': DESC_MIN <= len(description) <= DESC_MAX,
    }
    return title, description, report


def _absolute(url):
    """OG images and JSON-LD must be absolute — relative paths get ignored."""
    if not url:
        return None
    url = str(url)
    if url.startswith(('http://', 'https://')):
        return url
    return f"{SITE_URL}/{url.lstrip('/')}"


def _gallery(property_obj):
    """Cover first, then gallery images, de-duplicated."""
    urls, seen = [], set()
    for candidate in [property_obj.cover_image] + [
        img.image_url for img in property_obj.prefetched_images or []
    ]:
        if candidate and candidate not in seen:
            seen.add(candidate)
            urls.append(str(candidate))
    return urls


def _build_schema(property_obj, canonical, images):
    """JSON-LD assembled in Python; json.dumps escapes quotes and apostrophes."""
    city = property_obj.city.name
    district = property_obj.district.name

    breadcrumbs = {
        '@context': 'https://schema.org',
        '@type': 'BreadcrumbList',
        'itemListElement': [
            {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': f'{SITE_URL}/'},
            {'@type': 'ListItem', 'position': 2, 'name': 'Properties',
             'item': f'{SITE_URL}/properties/'},
            {'@type': 'ListItem', 'position': 3, 'name': city,
             'item': f'{SITE_URL}{_city_path(property_obj.city.slug)}'},
            {'@type': 'ListItem', 'position': 4, 'name': property_obj.title, 'item': canonical},
        ],
    }

    listing = {
        '@context': 'https://schema.org',
        '@type': 'Product',
        'name': property_obj.title,
        'url': canonical,
        'image': [_absolute(u) for u in images[:6]],
        'description': strip_tags(property_obj.description or '')[:500],
        'category': property_obj.property_type.name if property_obj.property_type else 'Real Estate',
    }
    if property_obj.developer_company.name:
        listing['brand'] = {'@type': 'Brand', 'name': property_obj.developer_company.name}

    price = property_obj.compare_starting_price
    if price:
        listing['offers'] = {
            '@type': 'AggregateOffer',
            'priceCurrency': 'AED',
            'lowPrice': float(price),
            'availability': 'https://schema.org/InStock',
            'url': canonical,
            'seller': {'@type': 'RealEstateAgent', 'name': BRAND},
        }

    if property_obj.latitude and property_obj.longitude:
        listing['additionalProperty'] = [{
            '@type': 'PropertyValue', 'name': 'Location',
            'value': f'{district}, {city}',
        }]

    payload = json.dumps([breadcrumbs, listing], ensure_ascii=False)
    return payload.replace('</', r'<\/')


def _related(catalog, prop, limit=4):
    """
    Same district; widen to the city if the area is thin. Listings with a photo
    and a price come first, then the newest.
    """
    others = [p for p in catalog if p['slug'] != prop['slug']]
    related = [p for p in others if p.get('district_slug') == prop.get('district_slug')]
    if len(related) < limit:
        related = [p for p in others if p.get('city_slug') == prop.get('city_slug')]
    return wrap_list(sorted(
        related, reverse=True,
        key=lambda p: (bool(p.get('cover_image')), bool(p.get('price_value')), _newest_key(p)),
    )[:limit])


def _wrapped_by_slug(slug):
    """Landing-page helper: the XOPP property for a slug, wrapped, or None."""
    if not slug:
        return None
    wanted = slug.strip('/').lower()
    prop = next((p for p in _catalog(include_hidden=True) if p['slug'].lower() == wanted), None)
    return wrap_property(prop) if prop else None


# ─────────────────────────────────────────
# PROPERTY DETAIL
# ─────────────────────────────────────────
def property_detail(request, slug):
    """
    Slug is `district/city/title` and contains slashes, so the URL routing
    here is the re_path catch-all and MUST stay last in urls.py.
    """
    clean_slug = slug.strip('/')
    canonical_path = f'/properties/{clean_slug}/'

    if request.path != canonical_path:
        return redirect(canonical_path, permanent=True)

    catalog = _catalog(include_hidden=True)
    if not catalog:
        return _unavailable()

    listing = next((p for p in catalog if p['slug'].lower() == clean_slug.lower()), None)
    if listing is None:
        raise Http404('Property not found')

    # wrong letter case in the URL -> the one true URL
    if listing['slug'] != clean_slug:
        return redirect(f"/properties/{listing['slug']}/", permanent=True)

    full, units = _service().get_property_full(listing)
    property_obj = wrap_property(full, units)
    property_obj.description_html = clean_description(property_obj.description)

    # "Back to results" link. startswith('/') is NOT enough — "//evil.com" is a
    # protocol-relative URL that passes that check and redirects off-site.
    return_url = request.GET.get('return', '')
    if not url_has_allowed_host_and_scheme(
        url=return_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return_url = None

    # ── Enquiry ──
    enquiry_form = PropertyEnquiryForm()

    if request.method == 'POST':
        enquiry_form = PropertyEnquiryForm(request.POST)
        if enquiry_form.is_valid():
            if _save_enquiry(request, enquiry_form, property_obj, 'Property Detail'):
                return redirect(canonical_path)
        else:
            messages.error(request, 'Please correct the highlighted fields and try again.')

    related_properties = _related(
        [p for p in catalog if p['slug'] != ELLINGTON_PROPERTY_SLUG], listing,
    )

    images = _gallery(property_obj)
    canonical = f'{SITE_URL}/properties/{property_obj.slug}/'

    # ── SEO ──
    district = property_obj.district.name
    city = property_obj.city.name
    developer = property_obj.developer_company.name or 'a leading developer'

    if property_obj.meta_title:
        meta_title = _pick([property_obj.meta_title, property_obj.title])
    else:
        meta_title = _pick([
            f'{property_obj.title} {city} | {BRAND}',
            f'{property_obj.title} | {district}, {city}',
            f'{property_obj.title} | {district}',
            f'{property_obj.title} | {BRAND}',
            property_obj.title,
        ])

    price = property_obj.compare_starting_price
    price_str = f'AED {int(price):,}' if price else 'price on request'
    status = (property_obj.property_status.name.lower()
              if property_obj.property_status else 'residential')

    meta_description = _describe(
        property_obj.meta_description or (
            f'{property_obj.title} is a {status} development by {developer} '
            f'in {district}, {city}. Discover luxury residences, modern amenities, '
            f'investment opportunities and flexible payment plans. Starting from {price_str}.'
        ),
        filler=f'Contact {BRAND} for latest availability.'
    )

    meta_title, meta_description, seo_report = _audit_seo(
        property_obj, meta_title, meta_description
    )

    return render(request, 'property_detail.html', {
        'property': property_obj,
        'images': images,
        'enquiry_form': enquiry_form,
        'related_properties': related_properties,
        'return_url': return_url,
        'unit_rows': property_obj.unit_rows[:UNIT_ROWS_SHOWN],
        'unit_total': len(property_obj.unit_rows),

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': canonical,
        'robots': ('index, follow' if property_obj.slug == ELLINGTON_PROPERTY_SLUG
                   else 'index, follow, max-image-preview:large, max-snippet:-1'),
        'og_type': 'article',
        'og_image': _absolute(images[0] if images else None),
        'schema_json': _build_schema(property_obj, canonical, images),
        # Visible only when DEBUG is on — see the badge in property_detail.html
        'seo_report': seo_report if settings.DEBUG else None,
    })


# =========================================================================
#  READY PROPERTIES
# =========================================================================
def ready_properties(request, page=None):
    """Completed, move-in-ready properties."""

    # ?page=N  ->  /properties/ready/page/N/  (301)
    query_page = request.GET.get('page', '').strip()
    if query_page:
        rest = {k: v for k, v in request.GET.items() if k != 'page' and v.strip()}
        if query_page.isdigit() and int(query_page) > 1:
            target = f'/properties/ready/page/{int(query_page)}/'
        else:
            target = '/properties/ready/'
        if rest:
            target += f'?{urlencode(rest)}'
        return redirect(target, permanent=True)

    # /page/1/ -> /properties/ready/
    if page is not None and page <= 1:
        rest = {k: v for k, v in request.GET.items() if v.strip()}
        target = '/properties/ready/' + (f'?{urlencode(rest)}' if rest else '')
        return redirect(target, permanent=True)

    bounce = _clean_url(request)
    if bounce:
        return bounce

    scope = _base_items(STATUS_READY)
    active = _read(request)
    qs = _filtered(scope, active)

    paginator, page_obj = _paginate(qs, page)
    current_page = page_obj.number

    # page beyond last -> redirect to the real last page
    if page and page != current_page:
        target = (f'/properties/ready/page/{current_page}/'
                  if current_page > 1 else '/properties/ready/')
        return redirect(target, permanent=True)

    facets = _facets(scope, active)

    location = ' in Dubai & the UAE'
    if active['city']:
        name = _name_for(facets['cities'], active['city'])
        if name:
            location = f' in {name}'

    page_tag = f' | Page {current_page}' if current_page > 1 else ''

    meta_title = _pick([
        f'Ready Properties for Sale{location}{page_tag} | {BRAND}',
        f'Ready Properties for Sale{location}{page_tag} | Spacesmith',
        f'Ready Properties{location}{page_tag} | Spacesmith',
        f'Ready Properties{location}{page_tag}',
    ])

    meta_description = _describe(
        f'Browse {paginator.count} ready, completed properties{location} '
        f'available for immediate handover — apartments, villas and penthouses.',
        filler='Book a viewing this week.',
    )
    if current_page > 1:
        meta_description = f'Page {current_page} — {meta_description}'[:160]

    canonical_params = {k: active[k] for k in INDEXABLE_FACETS if active[k]}
    index = any(active[k] for k in FILTER_KEYS if k not in INDEXABLE_FACETS)

    def url_for(target_page=None):
        base = (f'{SITE_URL}/properties/ready/page/{target_page}/'
                if target_page and target_page > 1
                else f'{SITE_URL}/properties/ready/')
        return base + (f'?{urlencode(canonical_params)}' if canonical_params else '')

    return render(request, 'ready_properties.html', {
        'page_obj': page_obj,
        'properties': page_obj.object_list,
        'total_count': paginator.count,
        'page_range': paginator.get_elided_page_range(current_page, on_each_side=1, on_ends=1),
        'querystring': urlencode({k: v for k, v in active.items() if v}),

        **facets,
        **_active_context(active),
        'has_filters': any(active.values()),

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': url_for(current_page),
        'robots': 'noindex, follow' if index else
                  'index, follow, max-image-preview:large, max-snippet:-1',
        'rel_prev': url_for(page_obj.previous_page_number()) if page_obj.has_previous() else None,
        'rel_next': url_for(page_obj.next_page_number()) if page_obj.has_next() else None,
    })


# =========================================================================
#  OFF-PLAN PROPERTIES
# =========================================================================
def offplan_properties(request, city=None, page=None):
    """
    Pre-launch and under-construction developments.

    /properties/off-plan/
    /properties/off-plan/page/<n>/
    /properties/off-plan/<city>/
    /properties/off-plan/<city>/page/<n>/
    """
    query_city = request.GET.get('city', '').strip()
    query_page = request.GET.get('page', '').strip()

    def rest_params(*drop):
        return {k: v for k, v in request.GET.items() if k not in drop and v.strip()}

    # ── Legacy ?city=... -> /off-plan/<city>/ ────────────────
    if not city and query_city:
        n = int(query_page) if query_page.isdigit() else None
        target = _offplan_path(query_city, n)
        rest = rest_params('city', 'page')
        if rest:
            target += f'?{urlencode(rest)}'
        return redirect(target, permanent=True)

    # ── /page/1/ -> clean URL ────────────────────────────────
    if page is not None and page <= 1:
        rest = rest_params()
        target = _offplan_path(city) + (f'?{urlencode(rest)}' if rest else '')
        return redirect(target, permanent=True)

    # ── Legacy ?page=N -> /page/N/ ───────────────────────────
    if query_page:
        n = int(query_page) if query_page.isdigit() else None
        rest = rest_params('page', 'city')
        target = _offplan_path(city, n) + (f'?{urlencode(rest)}' if rest else '')
        return redirect(target, permanent=True)

    bounce = _clean_url(request)
    if bounce:
        return bounce

    scope = _base_items(STATUS_OFFPLAN)
    active = _read(request)

    if city:
        all_cities = {o.slug for o in _choices(_catalog(), 'city_slug', 'city_name')}
        if all_cities and city not in all_cities:
            raise Http404('Unknown city')
        active['city'] = city

    qs = _filtered(scope, active)

    # ── HANDOVER YEAR ────────────────────────────────────────
    handover = request.GET.get('handover', '').strip()
    if handover.isdigit():
        qs = [p for p in qs if p.get('handover_year') == int(handover)]

    paginator, page_obj = _paginate(qs, page)
    current_page = page_obj.number

    # page beyond last -> real last page
    if page and page != current_page:
        rest = rest_params()
        target = _offplan_path(city, current_page) + (f'?{urlencode(rest)}' if rest else '')
        return redirect(target, permanent=True)

    facets = _facets(scope, active)
    handover_options = _years(scope)

    location = ' in Dubai & the UAE'
    if active['city']:
        name = _name_for(facets['cities'], active['city'])
        if name:
            location = f' in {name}'

    page_tag = f' | Page {current_page}' if current_page > 1 else ''

    meta_title = _pick([
        f'Off-Plan Properties for Sale{location}{page_tag} | {BRAND}',
        f'Off-Plan Properties{location}{page_tag} | {BRAND}',
        f'Off-Plan Properties{location}{page_tag} | Spacesmith',
        f'Off-Plan Properties{location}{page_tag}',
    ])

    meta_description = _describe(
        f'Discover {paginator.count} off-plan projects{location} with flexible '
        f'payment plans and pre-launch pricing from leading UAE developers.',
        filler='Register for priority allocation.',
    )
    if current_page > 1:
        meta_description = f'Page {current_page} — {meta_description}'[:160]

    # ── CANONICAL (city lives in the path, so drop it from params) ──
    canonical_params = {k: active[k] for k in INDEXABLE_FACETS if active[k] and k != 'city'}
    if handover:
        canonical_params['handover'] = handover

    def url_for(target_page=None):
        url = f'{SITE_URL}{_offplan_path(city, target_page)}'
        return f'{url}?{urlencode(canonical_params)}' if canonical_params else url

    querystring_parts = {k: v for k, v in active.items() if v}
    if handover:
        querystring_parts['handover'] = handover

    index = bool(handover) or any(active[k] for k in FILTER_KEYS if k not in INDEXABLE_FACETS)
    robots = 'index, follow' if index else 'index, follow, max-image-preview:large, max-snippet:-1'

    return render(request, 'offplan_properties.html', {
        'page_obj': page_obj,
        'properties': page_obj.object_list,
        'total_count': paginator.count,
        'page_range': paginator.get_elided_page_range(current_page, on_each_side=1, on_ends=1),
        'querystring': urlencode(querystring_parts),

        **facets,
        'handover_options': handover_options,

        **_active_context(active),
        'active_handover': handover,
        'has_filters': bool(handover) or any(active.values()),

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': url_for(current_page),
        'robots': robots,
        'rel_prev': url_for(page_obj.previous_page_number()) if page_obj.has_previous() else None,
        'rel_next': url_for(page_obj.next_page_number()) if page_obj.has_next() else None,
    })


# ─────────────────────────────────────────
# DEVELOPERS — helpers
# ─────────────────────────────────────────
def _dev_json_ld(payload):
    return json.dumps(payload, ensure_ascii=False).replace('</', r'<\/')


def _logo_url(developer):
    logo = getattr(developer, 'logo', '') if developer else ''
    if not logo:
        return None
    raw = str(logo)
    return raw if raw.startswith('http') else _absolute(getattr(logo, 'url', raw))


def _developer_objects(catalog):
    """XOPP developer summaries as template objects, with the client's rank."""
    devs = []
    for d in XOPPService.build_developers(catalog):
        dev = Obj(d)
        dev.prop_count = d['properties_count']
        dev.logo = ImageRef(d.get('logo') or '')
        dev.cover_image = ImageRef(d.get('cover_image') or '')
        dev.dev_priority = _dev_rank(d['slug'])
        dev.is_active = True
        devs.append(dev)
    devs.sort(key=lambda d: (d.dev_priority, -d.prop_count, d.name.lower()))
    return devs


def _developer_copy(developer, count, area_names, low_price, offplan, ready):
    """
    Fallback body copy when a developer has no description in XOPP. Built
    from this developer's real inventory, so no two pages read identically.
    """
    name = developer.name

    mix = []
    if offplan:
        mix.append(f'{offplan} off-plan project{"" if offplan == 1 else "s"}')
    if ready:
        mix.append(f'{ready} ready propert{"y" if ready == 1 else "ies"}')
    mix_line = ' and '.join(mix) if mix else f'{count} active listings'

    if area_names:
        shown = ', '.join(area_names[:4])
        area_line = (
            f'Their current portfolio with us spans {shown}'
            + (f' and {len(area_names) - 4} other communities' if len(area_names) > 4 else '')
        )
    else:
        area_line = 'Their current portfolio with us spans several Dubai communities'

    price_line = (
        f'Entry pricing across their live projects starts from AED {int(low_price):,}'
        if low_price else
        'Pricing is quoted per project and moves with launch phase and unit availability'
    )

    return [
        f'{name} is one of the developers {BRAND} works with across Dubai and the '
        f'wider UAE. We currently list {count} propert'
        f'{"y" if count == 1 else "ies"} from this developer, covering {mix_line}.',

        f'{area_line}. {price_line}, though the figure that matters is the one on '
        f'the specific unit — floor, view, layout and payment structure move the '
        f'final number more than the headline does.',

        f'Off-plan releases from {name} are sold on construction-linked payment '
        f'plans, with buyer funds held in a RERA-supervised escrow account and '
        f'released against verified build milestones. Ready units can be viewed, '
        f'valued and transferred at the Dubai Land Department without waiting for '
        f'a completion date. Speak to a {BRAND} advisor for the live price list, '
        f'floor plans and payment plan on any project below.',
    ]


def _developer_faqs(developer, count, area_names, low_price, years):
    name = developer.name

    faqs = [{
        'q': f'How many {name} properties are available right now?',
        'a': (f'We currently list {count} active {name} propert'
              f'{"y" if count == 1 else "ies"}. The grid below updates as new '
              f'phases release and units sell, so it always reflects live '
              f'availability rather than a fixed brochure.'),
    }]

    faqs.append({
        'q': f'What do {name} properties cost?',
        'a': (f'{name} listings start from AED {int(low_price):,} with us. Final '
              f'pricing depends on unit size, floor, view and the payment plan you '
              f'take, so ask an advisor for the current price list on a specific '
              f'project.'
              if low_price else
              f'{name} prices are quoted per project and per release phase. Contact '
              f'a {BRAND} advisor for the current price list on any of their '
              f'developments.'),
    })

    if area_names:
        faqs.append({
            'q': f'Where in Dubai does {name} build?',
            'a': (f'The {name} projects we list sit in {", ".join(area_names[:5])}. '
                  f'Each community carries its own price band, service charge and '
                  f'rental profile, so the area matters as much as the developer '
                  f'when you compare options.'),
        })

    if years:
        span = f'{years[0]}' if len(years) == 1 else f'{years[0]} and {years[-1]}'
        faqs.append({
            'q': f'When do {name} projects hand over?',
            'a': (f'Handovers on the {name} projects we list are scheduled between '
                  f'{span}. Dates are set by the developer and registered with the '
                  f'Dubai Land Department; we confirm the current schedule before '
                  f'you reserve.'),
        })

    faqs.append({
        'q': f'Is buying off-plan from {name} safe?',
        'a': (f'Off-plan sales in Dubai are regulated by RERA. Payments go into a '
              f'project escrow account rather than to the developer directly, and '
              f'are released against construction milestones verified by an '
              f'appointed consultant. We check a project\u2019s escrow registration '
              f'and current build progress before recommending it.'),
    })

    return faqs


# ─────────────────────────────────────────
# DEVELOPERS — directory
# ─────────────────────────────────────────
def developer_list(request):
    """Directory of developers with live XOPP stock, 15 per page."""

    search = request.GET.get('q', '').strip()

    developers = _developer_objects(_catalog())
    if search:
        developers = [d for d in developers if search.lower() in d.name.lower()]

    total_count = len(developers)
    total_properties = sum(d.prop_count for d in developers)
    with_stock = sum(1 for d in developers if d.prop_count)

    paginator = Paginator(developers, 15)
    developers_page = paginator.get_page(request.GET.get('page', 1))

    # ── SEO ──
    if search:
        meta_title = _pick([
            f'“{search}” Developers in Dubai | {BRAND}',
            f'“{search}” Developers in Dubai | Spacesmith',
            f'“{search}” Developers | Spacesmith',
        ])
        meta_description = _describe(
            f'{total_count} developer{"" if total_count == 1 else "s"} matching '
            f'“{search}” in Dubai and the UAE, with '
            f'{total_properties} live project{"" if total_properties == 1 else "s"} listed.',
            filler=f'Compare payment plans and handover dates with {BRAND}.',
        )
    else:
        meta_title = _pick([
            f'Property Developers in Dubai & the UAE | {BRAND}',
            f'Property Developers in Dubai | {BRAND}',
            f'Dubai Property Developers | {BRAND}',
            f'Property Developers in Dubai | Spacesmith',
        ])
        meta_description = _describe(
            f'Browse {total_count} property developers building across Dubai '
            f'and the UAE, with {total_properties} live projects listed.',
            filler='Compare delivery records, payment plans and handover dates.',
        )

    schema = [
        {
            '@context': 'https://schema.org',
            '@type': 'BreadcrumbList',
            'itemListElement': [
                {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': f'{SITE_URL}/'},
                {'@type': 'ListItem', 'position': 2, 'name': 'Properties',
                 'item': f'{SITE_URL}/properties/'},
                {'@type': 'ListItem', 'position': 3, 'name': 'Developers', 'item': DEVELOPERS_URL},
            ],
        },
        {
            '@context': 'https://schema.org',
            '@type': 'ItemList',
            'name': 'Property developers in Dubai and the UAE',
            'numberOfItems': total_count,
            'itemListElement': [
                {'@type': 'ListItem', 'position': i, 'name': d.name,
                 'url': f'{DEVELOPERS_URL}{d.slug}/'}
                for i, d in enumerate(
                    developers_page,
                    start=((developers_page.number - 1) * paginator.per_page) + 1,
                )
            ],
        },
    ]

    return render(request, 'developer_list.html', {
        'developers': developers_page,
        'total_count': total_count,
        'total_properties': total_properties,
        'with_stock': with_stock,
        'active_search': search,
        'page_obj': developers_page,
        'paginator': paginator,

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': DEVELOPERS_URL,
        'robots': ('index, follow' if search or developers_page.number > 1
                   else 'index, follow, max-image-preview:large, max-snippet:-1'),
        'schema_json': _dev_json_ld(schema),
    })


# ─────────────────────────────────────────
# DEVELOPERS — profile + their properties
# ─────────────────────────────────────────
def developer_detail(request, slug, page=1):
    """A developer's profile plus a paginated grid of their XOPP properties."""

    base_url = f'{DEVELOPERS_URL}{slug}/'
    local_url = f'/properties/developers/{slug}/'   # redirects stay on this host

    # /page/1/ -> clean profile URL
    if page <= 1 and request.path.endswith('/page/1/'):
        return redirect(local_url, permanent=True)

    # Legacy ?page=N -> /page/N/
    page_param = request.GET.get('page', '').strip()
    if page_param.isdigit() and int(page_param) > 1:
        return redirect(f'{local_url}page/{page_param}/', permanent=True)

    catalog = _catalog()
    if not catalog:
        return _unavailable()

    developers = _developer_objects(catalog)
    developer = next((d for d in developers if d.slug == slug), None)
    if developer is None:
        raise Http404('Developer not found')

    qs = sorted((p for p in catalog if p.get('developer_slug') == slug),
                key=_newest_key, reverse=True)

    paginator, page_obj = _paginate(qs, page)
    current_page = page_obj.number

    # Beyond last page -> real last page
    if page > 1 and page != current_page:
        return redirect(local_url + (f'page/{current_page}/' if current_page > 1 else ''),
                        permanent=True)
    page = current_page

    # ── Portfolio stats — these drive the copy, the FAQs and the schema ──
    total = paginator.count
    low_price = _min_price(qs)
    offplan_count = sum(1 for p in qs if p.get('status_slug') == STATUS_OFFPLAN)
    ready_count = sum(1 for p in qs if p.get('status_slug') == STATUS_READY)

    area_counts = {}
    for p in qs:
        if p.get('district_slug'):
            area = area_counts.setdefault(p['district_slug'], Obj(
                name=p['district_name'], slug=p['district_slug'], prop_count=0,
                city=Obj(name=p.get('city_name', ''), slug=p.get('city_slug', '')),
            ))
            area.prop_count += 1
    areas = sorted(area_counts.values(), key=lambda a: (-a.prop_count, a.name))[:8]
    area_names = [a.name for a in areas]
    years = _years(qs)

    admin_copy = strip_tags(developer.description or '').strip()
    # No real words (stray dots, empty tags) = not usable copy; fall back.
    has_real_copy = bool(re.search(r'[A-Za-z]{3,}', admin_copy))

    dev_paragraphs = (
        [p.strip() for p in admin_copy.split('\n') if p.strip()]
        if has_real_copy else
        _developer_copy(developer, total, area_names, low_price, offplan_count, ready_count)
    )
    faqs = _developer_faqs(developer, total, area_names, low_price, years)

    # Other developers — internal links so the page passes authority on
    siblings = [d for d in developers if d.slug != slug and d.prop_count > 0][:8]

    page_tag = f' | Page {page}' if page > 1 else ''

    meta_title = _pick([
        f'{developer.name} Properties Sale in Dubai{page_tag}|{BRAND}',
        f'{developer.name} Properties in Dubai{page_tag}|{BRAND}',
        f'{developer.name} Properties in Dubai{page_tag}|Spacesmith',
        f'{developer.name} Properties{page_tag}|Spacesmith',
        f'{developer.name} Properties for Sale{page_tag}',
    ])

    price_bit = f' from AED {int(low_price):,}' if low_price else ''
    meta_description = _describe(
        admin_copy if has_real_copy else (
            f'Browse {total} propert{"y" if total == 1 else "ies"} by '
            f'{developer.name} in Dubai{price_bit} — off-plan and ready homes '
            f'with payment plans.'
        ),
        filler=f'Floor plans, pricing and availability from {BRAND}.',
    )
    if page > 1:
        meta_description = _describe(f'Page {page} \u2014 {meta_description}')

    canonical = base_url + (f'page/{page}/' if page > 1 else '')

    def url_for(target_page):
        return base_url + (f'page/{target_page}/' if target_page > 1 else '')

    schema = [
        {
            '@context': 'https://schema.org',
            '@type': 'BreadcrumbList',
            'itemListElement': [
                {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': f'{SITE_URL}/'},
                {'@type': 'ListItem', 'position': 2, 'name': 'Properties',
                 'item': f'{SITE_URL}/properties/'},
                {'@type': 'ListItem', 'position': 3, 'name': 'Developers',
                 'item': DEVELOPERS_URL},
                {'@type': 'ListItem', 'position': 4, 'name': developer.name, 'item': base_url},
            ],
        },
        {
            '@context': 'https://schema.org',
            '@type': 'Organization',
            'name': developer.name,
            'url': base_url,
            'description': strip_tags(dev_paragraphs[0])[:300],
            **({'logo': _logo_url(developer)} if _logo_url(developer) else {}),
            **({'sameAs': [developer.website]} if developer.website else {}),
            'areaServed': {'@type': 'Country', 'name': 'United Arab Emirates'},
        },
        {
            '@context': 'https://schema.org',
            '@type': 'FAQPage',
            'mainEntity': [
                {'@type': 'Question', 'name': f['q'],
                 'acceptedAnswer': {'@type': 'Answer', 'text': f['a']}}
                for f in faqs
            ],
        },
    ]

    return render(request, 'developer_detail.html', {
        'developer': developer,
        'logo_url': _logo_url(developer),
        'dev_paragraphs': dev_paragraphs,
        'faqs': faqs,
        'areas': areas,
        'siblings': siblings,

        'page_obj': page_obj,
        'properties': page_obj.object_list,
        'total_count': total,
        'offplan_count': offplan_count,
        'ready_count': ready_count,
        'low_price': low_price,
        'area_count': len(areas),
        'page_range': paginator.get_elided_page_range(page, on_each_side=1, on_ends=1),

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': canonical,
        'robots': ('index, follow, max-image-preview:large, max-snippet:-1'
                   if page == 1 else 'index, follow'),
        'rel_prev': url_for(page_obj.previous_page_number()) if page_obj.has_previous() else None,
        'rel_next': url_for(page_obj.next_page_number()) if page_obj.has_next() else None,
        'schema_json': _dev_json_ld(schema),
    })


def developer_detail_redirect(request, slug):
    """Permanently redirect legacy /developers/<slug>/N/A/ URLs to the profile."""
    return redirect('properties:developer_detail', slug=slug, permanent=True)


# ─────────────────────────────────────────
# AREAS — helpers
# ─────────────────────────────────────────
def _json_ld(payload):
    return json.dumps(payload, ensure_ascii=False).replace('</', r'<\/')


def _area_objects(catalog):
    """XOPP districts as template objects (name, slug, city, prop_count, cover)."""
    areas = []
    for a in XOPPService.build_areas(catalog):
        city = a['cities'][0] if a['cities'] else 'Dubai'
        area = Obj(a)
        area.prop_count = a['properties_count']
        area.cover = area.cover_image = ImageRef(a.get('cover_image') or '')
        area.city = Obj(name=city, slug=slugify(city))
        area.description = ''
        area.is_active = True
        areas.append(area)
    return areas


def _breakdown(items, by):
    """Listing count and lowest price per property type or developer."""
    rows = {}
    for p in items:
        pairs = (zip(p.get('type_slugs') or [], p.get('unit_types') or []) if by == 'type'
                 else [(p.get('developer_slug'), p.get('developer_name'))])
        for slug, name in pairs:
            if not slug:
                continue
            row = rows.setdefault(slug, Obj(slug=slug, name=name, count=0, low_price=None))
            row['count'] += 1
            price = p.get('price_value')
            if price and (row['low_price'] is None or price < row['low_price']):
                row['low_price'] = price
    return sorted(rows.values(), key=lambda o: (-o['count'], o['name'].lower()))


def _area_copy(district, count, low_price, developer_count, offplan, ready):
    """Fallback body copy for an area, built from this area's real data."""
    city = district.city.name
    name = district.name

    price_line = (
        f'Prices in {name} currently start from AED {int(low_price):,}'
        if low_price else
        f'Pricing in {name} varies by developer, unit type and handover date'
    )

    mix = []
    if offplan:
        mix.append(f'{offplan} off-plan project{"" if offplan == 1 else "s"}')
    if ready:
        mix.append(f'{ready} ready propert{"y" if ready == 1 else "ies"}')
    mix_line = ' and '.join(mix) if mix else f'{count} active listings'

    return [
        f'{name} is one of {city}\u2019s established residential addresses, with '
        f'{count} propert{"y" if count == 1 else "ies"} currently listed through '
        f'{BRAND}. The area covers {mix_line}, giving both investors and end-users '
        f'a choice between immediate handover and construction-linked payment plans.',

        f'{price_line}, and the area is served by '
        f'{developer_count} developer{"" if developer_count == 1 else "s"} on our '
        f'books. Off-plan releases in {name} are typically sold on staged plans '
        f'tied to construction milestones, with the balance due at handover, while '
        f'ready units can be viewed, valued and transferred at the Dubai Land '
        f'Department without waiting for completion.',

        f'Use the filters below to narrow listings in {name} by property type, '
        f'developer, bedroom count, price and handover, or speak to a {BRAND} '
        f'advisor for the current price list, floor plans and payment plans on any '
        f'project in the area.',
    ]


def _area_faqs(district, count, low_price, developer_names, years):
    city = district.city.name
    name = district.name

    faqs = [{
        'q': f'How many properties are available in {name}?',
        'a': (f'There {"is" if count == 1 else "are"} currently {count} active '
              f'propert{"y" if count == 1 else "ies"} listed in {name}, {city}, '
              f'covering both off-plan launches and ready units. The list below '
              f'updates as new releases and resale units come to market.'),
    }]

    faqs.append({
        'q': f'What do properties in {name} cost?',
        'a': (f'Listings in {name} start from AED {int(low_price):,}. The final '
              f'figure depends on unit size, floor, view and payment structure — '
              f'ask a {BRAND} advisor for the live price list on a specific project.'
              if low_price else
              f'Pricing in {name} is quoted per project and moves with launch '
              f'phase and unit availability. Contact a {BRAND} advisor for the '
              f'current price list on any development in the area.'),
    })

    if developer_names:
        names = ', '.join(developer_names[:5])
        faqs.append({
            'q': f'Which developers are building in {name}?',
            'a': (f'Projects currently listed in {name} come from {names}. '
                  f'Each developer sets its own payment plan and handover '
                  f'schedule, so terms differ from one project to the next.'),
        })

    if years:
        span = f'{years[0]}' if len(years) == 1 else f'{years[0]} and {years[-1]}'
        faqs.append({
            'q': f'When do off-plan projects in {name} hand over?',
            'a': (f'Off-plan handovers in {name} are scheduled between {span}. '
                  f'Handover dates are set by the developer and registered with '
                  f'the Dubai Land Department; we confirm the current schedule on '
                  f'each project before you reserve.'),
        })

    faqs.append({
        'q': f'Can a foreign buyer own property in {name}?',
        'a': (f'Freehold ownership in {city} is open to all nationalities in '
              f'designated areas. We confirm the ownership status of any {name} '
              f'project before reservation, along with the DLD fees, service '
              f'charges and registration steps that apply to your purchase.'),
    })

    return faqs


# ─────────────────────────────────────────
# AREAS — directory
# ─────────────────────────────────────────
def district_list(request):
    """
    Directory of every area that actually holds XOPP stock. Areas with no
    live properties simply don't appear, so there are no empty area pages.
    """
    bounce = _clean_url(request)
    if bounce:
        return bounce

    search = request.GET.get('q', '').strip()

    districts = _area_objects(_catalog())
    districts.sort(key=lambda d: (-d.prop_count, d.name))
    if search:
        term = search.lower()
        districts = [d for d in districts
                     if term in d.name.lower() or any(term in c.lower() for c in d.cities)]

    count = len(districts)
    total_properties = sum(d.prop_count for d in districts)
    top_areas = [d.name for d in districts[:6]]

    if search:
        meta_title = _pick([
            f'\u201c{search}\u201d Areas in Dubai | {BRAND}',
            f'\u201c{search}\u201d Areas in Dubai | Spacesmith',
            f'\u201c{search}\u201d Areas | Spacesmith',
        ])
        meta_description = _describe(
            f'{count} area{"" if count == 1 else "s"} matching \u201c{search}\u201d '
            f'across Dubai, with {total_properties} propert'
            f'{"y" if total_properties == 1 else "ies"} currently listed.',
            filler=f'Browse by location with {BRAND}.',
        )
    else:
        meta_title = _pick([
            f'Dubai Areas & Communities for Property Buyers | {BRAND}',
            f'Dubai Areas & Communities | {BRAND}',
            f'Dubai Areas & Communities | Spacesmith',
        ])
        meta_description = _describe(
            f'Browse {total_properties} properties across {count} Dubai areas — '
            f'from {", ".join(top_areas[:6])} and beyond.'
            if top_areas else
            'Browse Dubai property by area and community.',
            filler=f'Compare communities, prices and handover dates with {BRAND}.',
        )

    schema = [
        {
            '@context': 'https://schema.org',
            '@type': 'BreadcrumbList',
            'itemListElement': [
                {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': f'{SITE_URL}/'},
                {'@type': 'ListItem', 'position': 2, 'name': 'Properties',
                 'item': f'{SITE_URL}/properties/'},
                {'@type': 'ListItem', 'position': 3, 'name': 'Areas', 'item': AREAS_URL},
            ],
        },
        {
            '@context': 'https://schema.org',
            '@type': 'ItemList',
            'name': 'Property areas and communities in Dubai',
            'numberOfItems': count,
            'itemListElement': [
                {'@type': 'ListItem', 'position': i, 'name': d.name,
                 'url': f'{AREAS_URL}{d.slug}/'}
                for i, d in enumerate(districts[:50], start=1)
            ],
        },
    ]

    return render(request, 'district_list.html', {
        'districts': districts,
        'total_count': count,
        'total_properties': total_properties,
        'top_areas': top_areas,
        'active_search': search,

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': AREAS_URL,
        'robots': ('index, follow' if search else
                   'index, follow, max-image-preview:large, max-snippet:-1'),
        'schema_json': _json_ld(schema),
    })


# ─────────────────────────────────────────
# AREAS — one area + its properties
# ─────────────────────────────────────────
def district_detail(request, slug, page=1):
    """
    /properties/areas/<slug>/
    /properties/areas/<slug>/page/<n>/
    """
    base_url = f'{AREAS_URL}{slug}/'
    local_url = f'/properties/areas/{slug}/'   # redirects stay on this host

    rest = {k: v for k, v in request.GET.items() if k != 'page' and v.strip()}
    rest_qs = f'?{urlencode(rest)}' if rest else ''

    # /page/1/ -> clean URL
    if page <= 1 and request.path.endswith('/page/1/'):
        return redirect(local_url + rest_qs, permanent=True)

    # Legacy ?page=N -> /page/N/
    page_param = request.GET.get('page', '').strip()
    if page_param.isdigit():
        if int(page_param) > 1:
            return redirect(f'{local_url}page/{int(page_param)}/{rest_qs}', permanent=True)
        return redirect(local_url + rest_qs, permanent=True)

    bounce = _clean_url(request)
    if bounce:
        return bounce

    catalog = _catalog()
    if not catalog:
        return _unavailable()

    district = next((a for a in _area_objects(catalog) if a.slug == slug), None)
    if district is None:
        raise Http404('Area not found')

    scope = [p for p in catalog if p.get('district_slug') == slug]

    active = _read(request)
    active['city'] = ''
    active['district'] = ''

    status = request.GET.get('status', '').strip()

    qs = _filtered(scope, active)
    if status:
        qs = [p for p in qs if p.get('status_slug') == status]

    handover = request.GET.get('handover', '').strip()
    if handover.isdigit():
        qs = [p for p in qs if p.get('handover_year') == int(handover)]

    has_filters = bool(status or handover) or any(active.values())

    paginator, page_obj = _paginate(qs, page)
    current_page = page_obj.number

    # beyond last page -> real last page
    if page > 1 and page != current_page:
        target = local_url + (f'page/{current_page}/' if current_page > 1 else '')
        return redirect(target + rest_qs, permanent=True)
    page = current_page

    facets = _facets(scope, active)
    facets.pop('cities', None)
    facets.pop('districts', None)
    handover_options = _years(scope)

    statuses = _choices(scope, 'status_slug', 'status_name')

    area_total = len(scope)
    low_price = _min_price(scope)
    developer_count = len(facets['developers'])
    developer_names = [d.name for d in facets['developers']][:6]
    offplan_count = sum(1 for p in scope if p.get('status_slug') == STATUS_OFFPLAN)
    ready_count = sum(1 for p in scope if p.get('status_slug') == STATUS_READY)
    # handover FAQ is about off-plan; ready stock would drag it back decades
    years = _years(p for p in scope if p.get('status_slug') == STATUS_OFFPLAN)
    type_stats = _breakdown(scope, 'type')
    developer_stats = _breakdown(scope, 'developer')[:12]
    cover_image = district.cover_image

    area_paragraphs = _area_copy(district, area_total, low_price, developer_count,
                                 offplan_count, ready_count)
    faqs = _area_faqs(district, area_total, low_price, developer_names, years)

    siblings = sorted(
        (a for a in _area_objects(catalog)
         if a.slug != slug and a.city.slug == district.city.slug and a.prop_count > 0),
        key=lambda a: (-a.prop_count, a.name),
    )[:8]

    city = district.city.name
    name = district.name
    page_tag = f' | Page {page}' if page > 1 else ''

    meta_title = _pick([
        f'Property for Sale in {name}, {city}{page_tag} | {BRAND}',
        f'Property for Sale in {name}, {city}{page_tag} | Spacesmith',
        f'{name} Properties for Sale{page_tag} | Spacesmith',
        f'{name}, {city} Property{page_tag} | Spacesmith',
        f'{name} Property for Sale{page_tag}',
    ])

    price_bit = f' from AED {int(low_price):,}' if low_price else ''
    meta_description = _describe(
        f'Browse {area_total} propert{"y" if area_total == 1 else "ies"} for sale '
        f'in {name}, {city}{price_bit} — off-plan and ready homes with flexible '
        f'payment plans, premium amenities, and investment opportunities in Dubai.',
        filler=f'Floor plans and pricing from {BRAND}.',
    )
    if page > 1:
        meta_description = _describe(f'Page {page} \u2014 {meta_description}', filler=None)

    canonical = base_url + (f'page/{page}/' if page > 1 else '')

    def url_for(target_page):
        return base_url + (f'page/{target_page}/' if target_page > 1 else '')

    schema = [
        {
            '@context': 'https://schema.org',
            '@type': 'BreadcrumbList',
            'itemListElement': [
                {'@type': 'ListItem', 'position': 1, 'name': 'Home', 'item': f'{SITE_URL}/'},
                {'@type': 'ListItem', 'position': 2, 'name': 'Properties',
                 'item': f'{SITE_URL}/properties/'},
                {'@type': 'ListItem', 'position': 3, 'name': 'Areas', 'item': AREAS_URL},
                {'@type': 'ListItem', 'position': 4, 'name': name, 'item': base_url},
            ],
        },
        {
            '@context': 'https://schema.org',
            '@type': 'Place',
            'name': f'{name}, {city}',
            'url': base_url,
            'description': strip_tags(area_paragraphs[0])[:300],
            'address': {
                '@type': 'PostalAddress',
                'addressLocality': name,
                'addressRegion': city,
                'addressCountry': 'AE',
            },
        },
        {
            '@context': 'https://schema.org',
            '@type': 'FAQPage',
            'mainEntity': [
                {'@type': 'Question', 'name': f['q'],
                 'acceptedAnswer': {'@type': 'Answer', 'text': f['a']}}
                for f in faqs
            ],
        },
    ]

    querystring_parts = {k: v for k, v in active.items() if v}
    if status:
        querystring_parts['status'] = status
    if handover:
        querystring_parts['handover'] = handover

    return render(request, 'district_detail.html', {
        'district': district,
        'cover_image': cover_image,
        'area_paragraphs': area_paragraphs,
        'faqs': faqs,
        'siblings': siblings,

        'page_obj': page_obj,
        'properties': page_obj.object_list,
        'total_count': paginator.count,
        'area_total': area_total,
        'offplan_count': offplan_count,
        'ready_count': ready_count,
        'low_price': low_price,
        'developer_count': developer_count,
        'available_units': district.available_units_count,
        'handover_years': years,
        'type_stats': type_stats,
        'developer_stats': developer_stats,
        'handover_options': handover_options,
        'active_handover': handover,
        'page_range': paginator.get_elided_page_range(page, on_each_side=1, on_ends=1),
        'querystring': urlencode(querystring_parts),

        'statuses': statuses,
        **facets,

        'active_status': status,
        'active_type': active['type'] or slugify(active['unit_type']),
        'active_developer': active['developer'],
        'active_unit_type': active['unit_type'],
        'active_bedrooms': active['bedrooms'],
        'active_price_min': active['price_min'],
        'active_price_max': active['price_max'],
        'active_sort': active['sort'] or DEFAULT_SORT,
        'active_search': active['q'],
        'has_filters': has_filters,

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': canonical,
        'robots': ('index, follow' if (has_filters or page > 1) else
                   'index, follow, max-image-preview:large, max-snippet:-1'),
        'rel_prev': url_for(page_obj.previous_page_number()) if page_obj.has_previous() else None,
        'rel_next': url_for(page_obj.next_page_number()) if page_obj.has_next() else None,
        'schema_json': _json_ld(schema),
    })


# ─────────────────────────────────────────
# MAP
# ─────────────────────────────────────────
def property_map(request):
    """
    Interactive map of every geocoded XOPP property that matches the filters.
    Pins are plotted and clustered client-side (property_map.html); this view
    hands over one JSON payload.
    """
    bounce = _clean_url(request)
    if bounce:
        return bounce

    search = request.GET.get('q', '').strip()
    district_slug = request.GET.get('district', '').strip()
    developer_slug = request.GET.get('developer', '').strip()

    # Only properties with real coordinates can go on the map at all.
    scope = [p for p in _catalog() if p.get('lat') is not None and p.get('lng') is not None]

    qs = scope
    if district_slug:
        qs = [p for p in qs if p.get('district_slug') == district_slug]
    if developer_slug:
        qs = [p for p in qs if p.get('developer_slug') == developer_slug]
    if search:
        term = search.lower()
        qs = [p for p in qs if term in ' '.join([
            p.get('title', ''), p.get('district_name', ''),
            p.get('city_name', ''), p.get('developer_name', ''),
        ]).lower()]

    # Same client-priority ordering as the rest of the site.
    qs = _sort(qs, 'priority')

    total_count = len(qs)
    shown = qs[:MAP_PIN_LIMIT]

    # Rendered via |json_script in the template — handles escaping for us.
    pins = [{
        'id': p.get('id'),
        'title': p.get('title', ''),
        'lat': p['lat'],
        'lng': p['lng'],
        'image': card_image(p),
        'devName': p.get('developer_name', ''),
        'devLogo': p.get('developer_logo', ''),
        'district': p.get('district_name', ''),
        'city': p.get('city_name', ''),
        'status': p.get('status_name', ''),
        'statusSlug': p.get('status_slug', ''),
        'price': p.get('price_value'),
        'sqft': p.get('area_display', '') if p.get('area_display') != 'N/A' else '',
        'units': int(float(p.get('available_units_count') or 0)),
        'url': f"/properties/{p['slug']}/",
    } for p in shown]

    has_filters = bool(search or district_slug or developer_slug)

    meta_title = _pick([
        f'UAE Properties — Explore on the Map | {BRAND}',
        f'UAE Property Map | {BRAND}',
        'Property Map | Spacesmith',
    ])
    meta_description = _describe(
        f'Browse {total_count} properties across the UAE on an interactive map '
        f'— filter by area and developer to find what fits.',
        filler=f'Curated by {BRAND}.',
    )

    return render(request, 'property_map.html', {
        'pins': pins,
        'properties': wrap_list(shown),
        'total_count': total_count,
        'shown_count': len(pins),

        'districts': _choices(scope, 'district_slug', 'district_name'),
        'developers': _choices(scope, 'developer_slug', 'developer_name'),

        'active_search': search,
        'active_district': district_slug,
        'active_developer': developer_slug,
        'has_filters': has_filters,

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': MAP_URL,
        'robots': 'index, follow' if has_filters else
                  'index, follow, max-image-preview:large, max-snippet:-1',
    })


# ─────────────────────────────────────────
# PROJECT LANDING PAGES
# ─────────────────────────────────────────
# Content is editorial/static. Each page looks up its XOPP property by slug
# (for the OG image and to tag enquiries); if XOPP doesn't have it, the page
# still renders and enquiries still save, tagged with the page's project name.

def _landing_page(request, *, slug, source, url_name, template, canonical_path,
                  fallback_title, meta_title, meta_description, map_embed_url):
    property_obj = _wrapped_by_slug(slug)
    enquiry_form = PropertyEnquiryForm()

    if request.method == 'POST':
        enquiry_form = PropertyEnquiryForm(request.POST)
        if enquiry_form.is_valid():
            if _save_enquiry(request, enquiry_form, property_obj, source, fallback_title):
                return redirect(f'{reverse(url_name)}#enquiry')
        else:
            messages.error(request, 'Please correct the highlighted fields and try again.')

    # SEO-team-authored strings, run through the same length checks as
    # property_detail so nothing ships outside Google's display windows.
    meta_title, meta_description, seo_report = _audit_seo(
        property_obj or Obj(pk=0, title=fallback_title), meta_title, meta_description,
    )

    return render(request, template, {
        'property': property_obj,
        'enquiry_form': enquiry_form,

        'meta_title': meta_title,
        'meta_description': meta_description,
        'canonical': f'{SITE_URL}{canonical_path}',
        'robots': 'index, follow, max-image-preview:large, max-snippet:-1',
        'og_type': 'article',
        'og_image': (_absolute(property_obj.cover_image)
                     if property_obj and property_obj.cover_image else None),

        # Swap for '{lat},{lng}' once you have exact coordinates for the plot
        'map_embed_url': map_embed_url,
        'seo_report': seo_report if settings.DEBUG else None,
    })


def ellington(request):
    """Ellington Master Community, Al Yalayis 1 — community + project landing page."""
    return _landing_page(
        request,
        slug=ELLINGTON_PROPERTY_SLUG,
        source='Ellington Al Yalayis 1 Landing Page',
        url_name='properties:ellington',
        template='ellington_al_yalayis_landing.html',
        canonical_path='/properties/ellington-new-launch-dubai/',
        fallback_title='Ellington New Launch Dubai',
        meta_title='Ellington New Launch Dubai | Al Yalayis 1 Luxury Living',
        meta_description=(
            'Discover Ellington New Launch Dubai at Al Yalayis 1 featuring luxury villas, '
            'townhouses & apartments in a premium master community by Ellington Properties.'
        ),
        map_embed_url='https://www.google.com/maps?q=Al+Yalayis+1,+Dubai,+UAE&z=13&output=embed',
    )


AZIZI_FLORENCE_PROPERTY_SLUG = 'azizi-florence/dubai/azizi-florence-dubai'


def azizi_florence(request):
    """Azizi Florence, Dubai — project landing page."""
    return _landing_page(
        request,
        slug=AZIZI_FLORENCE_PROPERTY_SLUG,
        source='Azizi Florence Landing Page',
        url_name='properties:aziziflorence',     # matches the name in urls.py
        template='aziziflorence.html',
        canonical_path='/properties/azizi-florence/',
        fallback_title='Azizi Florence Dubai',
        meta_title='Azizi Florence Dubai | Apartments By Azizi Developments',
        meta_description=(
            'Discover Azizi Florence Dubai — modern apartments with lifestyle amenities '
            'and strong investment potential by Azizi Developments.'
        ),
        map_embed_url='https://www.google.com/maps?q=Dubai,+UAE&z=11&output=embed',
    )


VALLEY_PROPERTY_SLUG = 'valley/dubai/valley-by-emaar-dubai'


def valley_by_emaar(request):
    """Valley by Emaar, Dubai — community + project landing page."""
    return _landing_page(
        request,
        slug=VALLEY_PROPERTY_SLUG,
        source='Valley by Emaar Landing Page',
        url_name='properties:valley_by_emaar',
        template='valley_by_emaar.html',
        canonical_path='/properties/valley-by-emaar-dubai/',
        fallback_title='Valley by Emaar',
        meta_title='Valley By Emaar Dubai | Villas & Townhouses On Al Ain Road',
        meta_description=(
            'Discover The Valley by Emaar — a nature-inspired master community of '
            'villas and townhouses on Dubai-Al Ain Road with strong investment potential.'
        ),
        map_embed_url='https://www.google.com/maps?q=Dubai,+UAE&z=11&output=embed',
    )


SEEFA_PROPERTY_SLUG = 'seefa/sharjah/seefa-by-alef-sharjah'


def seefa_by_alef(request):
    """SEEFA by Alef, Sharjah — community + project landing page."""
    return _landing_page(
        request,
        slug=SEEFA_PROPERTY_SLUG,
        source='SEEFA by Alef Landing Page',
        url_name='properties:seefa_by_alef',
        template='seefa_by_alef.html',
        canonical_path='/properties/seefa-by-alef-sharjah/',
        fallback_title='SEEFA by Alef',
        meta_title='SEEFA by Alef Sharjah | Waterfront Apartments By Alef Group',
        meta_description=(
            'Discover SEEFA by Alef — a waterfront-inspired residential community of '
            'apartments in Sharjah with modern amenities and strong investment potential.'
        ),
        map_embed_url='https://www.google.com/maps?q=Sharjah,+UAE&z=11&output=embed',
    )


BINGHATTI_STARFALL_PROPERTY_SLUG = 'binghatti/starfall/al-jaddaf'


def binghatti_starfall(request):
    """Binghatti Starfall, Al Jaddaf — project landing page."""
    property_obj = _wrapped_by_slug(BINGHATTI_STARFALL_PROPERTY_SLUG)

    if request.method == 'POST':
        form = PropertyEnquiryForm(request.POST)
        if form.is_valid():
            enquiry = form.save(commit=False)
            _attach_property(enquiry, property_obj, 'Binghatti Starfall')
            if request.user.is_authenticated:
                enquiry.user = request.user
            enquiry.save()
            messages.success(request, 'Your enquiry has been submitted successfully.')
            return redirect(request.path)
    else:
        form = PropertyEnquiryForm()

    return render(request, 'binghatti.html', {
        'property': property_obj,
        'form': form,
        'site_url': getattr(settings, 'SITE_URL', ''),
    })


SHAHRUKHZ_PROPERTY_SLUG = None  # set to the XOPP slug (district/city/title) once it's in XOPP


def shahrukhz(request):
    """Shahrukhz Residences by Danube, Dubai Maritime City: project landing page."""
    property_obj = _wrapped_by_slug(SHAHRUKHZ_PROPERTY_SLUG)

    if request.method == 'POST':
        # Honeypot: the template has a hidden "website" field, bots fill it
        if request.POST.get('website'):
            return redirect(request.path)

        form = PropertyEnquiryForm(request.POST)
        if form.is_valid():
            enquiry = form.save(commit=False)
            _attach_property(enquiry, property_obj, 'Shahrukhz Residences by Danube')
            if request.user.is_authenticated:
                enquiry.user = request.user
            enquiry.save()
            messages.success(request, 'Your enquiry has been submitted successfully.')
            return redirect(f'{request.path}#enquiry')
    else:
        form = PropertyEnquiryForm()

    site_url = getattr(settings, 'SITE_URL', '')

    return render(request, 'shahrukhz.html', {
        'enquiry_form': form,   # the template reads `enquiry_form`, not `form`
        'property': property_obj,
        'site_url': site_url,
        'meta_title': 'Shahrukhz Residences by Danube | Dubai Maritime City Waterfront Apartments',
        'meta_description': (
            'Shahrukhz Residences by Danube Properties: furnished waterfront studios, '
            '1 to 4 bedroom apartments and penthouses in Dubai Maritime City. '
            '30/70 payment plan, completion Q4 2029.'
        ),
        'canonical': f'{site_url}{request.path}',
        'robots': 'index, follow',
        'og_image': f"{site_url}{static('img/shahrukhz-hero.webp')}",
    })
>>>>>>> 43d964a (done)


# Additional project landing pages (XOPP-compatible)
def kure(request):
    return _landing_page(
        request, slug='dubai-land-residence-complex/dubai/kore-by-imtiaz',
        source='Kore by Imtiaz Landing Page', url_name='properties:kure',
        template='kure.html', canonical_path='/properties/kore-by-imtiaz/',
        fallback_title='Kore by Imtiaz',
        meta_title='Kore by Imtiaz Dubai | Luxury Residences',
        meta_description='Discover Kore by Imtiaz in Dubai Land Residence Complex. Register for project details and availability.',
        map_embed_url='https://www.google.com/maps?q=Dubai+Land+Residence+Complex,+Dubai&output=embed',
    )


def greenwoods(request):
    return _landing_page(
        request, slug='dubai-silicon-oasis/dubai/greenwoods-by-aldar',
        source='Greenwoods by Aldar Landing Page', url_name='properties:greenwoods',
        template='greenwoods.html', canonical_path='/properties/greenwoods-by-aldar/',
        fallback_title='Greenwoods by Aldar',
        meta_title='Greenwoods by Aldar Dubai | Villas & Townhouses',
        meta_description='Discover Greenwoods by Aldar in Dubai Silicon Oasis. Explore premium homes and register your interest.',
        map_embed_url='https://www.google.com/maps?q=Dubai+Silicon+Oasis,+Dubai&output=embed',
    )


def palmsprings(request):
    return _landing_page(
        request, slug='jebel-ali/dubai/palm-springs-by-nakheel',
        source='Palm Springs by Nakheel Landing Page', url_name='properties:palmsprings',
        template='palmsprings.html', canonical_path='/properties/palm-springs-by-nakheel/',
        fallback_title='Palm Springs by Nakheel',
        meta_title='Palm Springs by Nakheel Dubai | Luxury Villas',
        meta_description='Explore Palm Springs by Nakheel in Dubai. Register for project details, floor plans and availability.',
        map_embed_url='https://www.google.com/maps?q=Jebel+Ali,+Dubai&output=embed',
    )


def artsdistrict(request):
    return _landing_page(
        request, slug='al-rowaiyah-first/dubai/the-arts-district-by-binghatti',
        source='The Arts District by Binghatti Landing Page', url_name='properties:artsdistrict',
        template='artsdistrict.html', canonical_path='/properties/the-arts-district-by-binghatti/',
        fallback_title='The Arts District by Binghatti',
        meta_title='The Arts District by Binghatti | Dubai',
        meta_description='Discover The Arts District by Binghatti in Dubai. Explore residences and register for project details.',
        map_embed_url='https://www.google.com/maps?q=Al+Rowaiyah+First,+Dubai&output=embed',
    )


def thegrounds(request):
    return _landing_page(
        request, slug='dubai-silicon-oasis/dubai/the-grounds-by-aldar',
        source='The Grounds by Aldar Landing Page', url_name='properties:thegrounds',
        template='thegroundsbyaldar.html', canonical_path='/properties/the-grounds-by-aldar/',
        fallback_title='The Grounds by Aldar',
        meta_title='The Grounds by Aldar Dubai | Villas & Townhouses',
        meta_description='Discover The Grounds by Aldar near Dubai Silicon Oasis. Explore premium villas and townhouses.',
        map_embed_url='https://www.google.com/maps?q=Dubai+Silicon+Oasis,+Dubai&output=embed',
    )
