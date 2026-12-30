import sys
import time
from django.core.management.base import BaseCommand, OutputWrapper
from django.db import transaction
from django.utils import timezone

from blog_automation.models import TopicBatch, Topic, GeneratedBlog
from blog_automation.services import duplicates, keywords, llm, writer
from blog_automation.services.slots import (LOG_DIR, LOG_FILE, local, next_free_slot,
                                            run_lock, tomorrow_9am, used_in_slot)


class _Tee:
    """Write to the console (server/platform logs) and logs/blog_generate.log,
    flushing every line so progress is visible while the run is going."""

    def __init__(self, *streams):
        self.streams = streams

    def write(self, text):
        for s in self.streams:
            try:
                s.write(text)
                s.flush()
            except Exception:
                pass

    def flush(self):
        pass

    def isatty(self):
        return False


class Command(BaseCommand):
    help = ("Generate today's blogs as Drafts in Blog automation > Generated blogs. "
            "Run daily (see run_scheduler); the admin reviews and publishes them.")

    def add_arguments(self, parser):
        parser.add_argument(
            "--next-free-day", action="store_true",
            help="Fill the first day (from tomorrow on) whose daily limit isn't "
                 "reached yet, e.g. generate the day after tomorrow's blogs today.")

    def handle(self, *args, **opts):
        # Windows consoles can't print some characters the LLM uses (e.g. ‑)
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(errors="replace")
            except Exception:
                pass

        LOG_DIR.mkdir(exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as log:
            self.stdout = OutputWrapper(_Tee(sys.stdout, log))
            self.stdout.write(f"\n=== daily_generate{' --next-free-day' if opts['next_free_day'] else ''}"
                              f" | {local(timezone.now()):%d %b %Y %H:%M:%S} (Dubai) ===")
            with run_lock() as got_it:
                if not got_it:
                    self.stdout.write(self.style.WARNING(
                        "Another blog generation is already running; skipped."))
                    return
                self.generate_all(opts["next_free_day"])
                self.stdout.write(f"=== finished {local(timezone.now()):%H:%M:%S} ===")

    def generate_all(self, next_free_day):
        # topics stuck in 'processing' from a crashed run go back to the queue
        Topic.objects.filter(status="processing",
                             generated__isnull=True).update(status="pending")

        batches = TopicBatch.objects.filter(is_active=True)
        if not batches.exists():
            self.stdout.write(self.style.WARNING("No active topic batch found."))
            return

        for batch in batches:
            slot = next_free_slot(batch) if next_free_day else tomorrow_9am()
            self.stdout.write(f"{batch.name}: planned publish time "
                              f"{local(slot):%d %b %Y %H:%M} (Dubai)")
            already = used_in_slot(batch, slot)
            remaining = batch.daily_limit - already
            if remaining <= 0:
                self.stdout.write(f"{batch.name}: limit reached for {local(slot):%d %b}")
                continue

            with transaction.atomic():
                topics = self.claim_topics(batch, remaining, slot)

            if not topics:
                self.stdout.write(self.style.WARNING(
                    f"{batch.name}: no pending topics left."))
                continue

            for i, topic in enumerate(topics):
                if i:
                    time.sleep(5)       # llm.chat already waits out Groq 429s
                self.generate(topic, slot)

    def claim_topics(self, batch, wanted, slot):
        """Take the next `wanted` pending topics, skipping (not counting) any whose
        title or slug already exists as a blog. Runs inside a transaction."""
        keys = duplicates.existing_keys()
        claimed = []
        for topic in (Topic.objects.select_for_update()
                      .filter(batch=batch, status="pending").order_by("id")):
            if len(claimed) >= wanted:
                break
            dup = duplicates.find(topic.title, keys)
            if dup:
                topic.status = Topic.Status.SKIPPED
                topic.error = (f"Duplicate: a blog with this title/slug already "
                               f"exists (/insights/{dup}/). Not generated.")
                topic.save(update_fields=["status", "error"])
                self.stdout.write(self.style.WARNING(
                    f"Skipped (duplicate): {topic.title}"))
                continue
            keys.add(duplicates.key(topic.title))   # same title twice in one batch
            claimed.append(topic)
        Topic.objects.filter(id__in=[t.id for t in claimed]).update(
            status="processing", planned_publish_at=slot)
        return claimed

    def generate(self, topic, slot):
        self.stdout.write(f"Generating: {topic.title}")
        llm.reset_usage()
        try:
            main = topic.title.strip()
            google = keywords.research(main)
            # keywords marketing typed after "|" are offered to the planner first,
            # as the most important suggestions (the company prompt picks from them)
            given = writer.parse_supporting(topic.supporting_keywords)
            if given:
                google["candidates"] = given + [c for c in google.get("candidates", [])
                                                if c not in given]

            plan = writer.plan(main, google)

            # duplicate rule: the AI title must not exist already; fall back to
            # the main keyword itself, and skip if that exists too
            if duplicates.find(plan["title"]):
                plan["title"] = writer._cap(main)
            if duplicates.find(plan["title"]):
                topic.status = Topic.Status.SKIPPED
                topic.error = "Duplicate: a blog with this title/slug was created meanwhile."
                topic.save()
                self.stdout.write(self.style.WARNING("  skipped (duplicate)"))
                return

            html, meta = writer.write(main, plan)
            words = meta["words"]
            research_text = "\n".join([
                "Google autocomplete suggestions: "
                + (", ".join(google.get("candidates", [])) or "-"),
                "Google Trends top queries: "
                + (", ".join(google.get("trends_top", [])) or "-"),
                "Google Trends rising queries: "
                + (", ".join(google.get("trends_rising", [])) or "-"),
                "",
                "Secondary keywords chosen: " + ", ".join(plan["secondary_keywords"]),
                "Search intent: " + str(plan.get("intent", "")),
            ] + (["", "NOTE: " + meta["length_note"]] if meta["length_note"] else []))

            gb = GeneratedBlog.objects.create(
                topic=topic,
                title=plan["title"][:200],
                slug=duplicates.key(plan["title"])[:200],
                content=html,
                excerpt=meta["excerpt"],
                word_count=words,
                meta_title=meta["meta_title"],
                meta_description=meta["meta_description"],
                primary_keyword=main[:120],
                secondary_keywords=plan["secondary_keywords"],
                keyword_data={"google": google, "intent": plan.get("intent"),
                              "groq_usage": dict(llm.USAGE)},
                research=research_text,
                planned_publish_at=slot,
                status=GeneratedBlog.STATUS_DRAFT,
            )
            topic.planned_publish_at = slot
            topic.status = "done"
            topic.error = ""
            topic.save()
            self.stdout.write(self.style.SUCCESS(
                f"  done -> draft #{gb.pk} ({words} words incl. FAQ, "
                f"{meta['subheadings']} H3 subheadings, excerpt "
                f"{len(meta['excerpt'])} chars)"))
            if meta["length_note"]:
                self.stdout.write(self.style.WARNING(f"  note: {meta['length_note']}"))
            by_model = ", ".join(f"{m.split('/')[-1]} {t:,}"
                                 for m, t in llm.USAGE["by_model"].items())
            self.stdout.write(f"  Groq usage: {llm.USAGE['tokens']:,} tokens in "
                              f"{llm.USAGE['calls']} calls ({by_model or '-'})")
        except llm.DailyLimitReached as e:
            # not the topic's fault: put it back in the queue for the next run
            topic.status = "pending"
            topic.planned_publish_at = None
            topic.error = f"Waiting: {e}"[:1000]
            topic.save()
            self.stdout.write(self.style.WARNING(
                f"  postponed: {e} It stays pending and is written on the next run."))
        except Exception as e:
            topic.status = "failed"
            topic.error = str(e)[:1000]
            topic.save()
            self.stdout.write(self.style.ERROR(f"  failed: {e}"))