"""
Fill in sqft for properties XOPP lists without a size, using their units.

    python manage.py fill_property_sizes            # everything not checked yet
    python manage.py fill_property_sizes --recheck  # also re-check earlier misses

Progress is saved as it goes, so it can be stopped and re-run.
"""

from concurrent.futures import ThreadPoolExecutor

from django.core.cache import cache
from django.core.management.base import BaseCommand

from properties.services.xopp_service import (
    XOPP_SIZES_CACHE_KEY,
    XOPPAPIError,
    XOPPService,
    size_text,
    units_size_range,
)

BATCH = 40
WORKERS = 4     # XOPP answers 502 when pushed harder


class Command(BaseCommand):
    help = "Work out missing property sizes (sqft) from XOPP unit data"

    def add_arguments(self, parser):
        parser.add_argument("--recheck", action="store_true")

    def handle(self, *args, **options):
        service = XOPPService()
        sizes = cache.get(XOPP_SIZES_CACHE_KEY) or {}

        def wanted(prop):
            if prop.get("area_display") != "N/A":
                return False
            if prop["id"] in sizes and not (options["recheck"] and sizes[prop["id"]] is None):
                return False
            # Land Department rows with no available units carry no unit data
            return bool(prop.get("available_units_count")) or not str(
                prop.get("external_id") or "").startswith("dld-")

        todo = [p["id"] for p in service.get_properties() if wanted(p)]
        # the ones with units on sale are the likeliest to have a size
        available = {p["id"] for p in service.get_properties() if p.get("available_units_count")}
        todo.sort(key=lambda pid: pid not in available)
        self.stdout.write(f"{len(todo)} properties to check")

        def check(pid):
            try:
                return pid, units_size_range(service.get_property_units(pid)), True
            except XOPPAPIError:
                return pid, None, False

        failed = 0
        with ThreadPoolExecutor(WORKERS) as pool:
            for start in range(0, len(todo), BATCH):
                for pid, size, ok in pool.map(check, todo[start:start + BATCH]):
                    if ok:
                        sizes[pid] = size
                    else:
                        failed += 1
                cache.set(XOPP_SIZES_CACHE_KEY, sizes, None)
                self.stdout.write(f"checked {min(start + BATCH, len(todo))}/{len(todo)}")
                self.stdout.flush()

        # show the new sizes now instead of at the next catalogue refresh
        properties = service.get_properties()
        filled = 0
        for prop in properties:
            if prop.get("area_display") == "N/A" and sizes.get(prop["id"]):
                prop["area_display"] = size_text(*sizes[prop["id"]])
                filled += 1
        service._store_properties(properties)
        with_size = sum(p.get("area_display") != "N/A" for p in properties)
        self.stdout.write(self.style.SUCCESS(
            f"Filled {filled}, failed {failed}. {with_size} of {len(properties)} have a size."))
