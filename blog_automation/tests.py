"""Tests for the Spacesmith house rules. The LLM and Google are faked, so these
run offline and cost no Groq tokens:   python manage.py test blog_automation
"""
import re
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from blogs.models import BlogAuthor, BlogPost
from blog_automation.models import GeneratedBlog, Topic, TopicBatch
from blog_automation.services import duplicates, writer
from blog_automation.services.publisher import sync_to_blog

PLAN = {
    "title": "Living in JVC: Community Guide",
    "meta_title": "Living in JVC: Community Guide",
    "meta_description": "What living in JVC is like for tenants and buyers.",
    "subtitle": "Schools, parks, commute and what to check before you sign.",
    "primary_keyword": "living in jvc",
    "secondary_keywords": ["jvc dubai", "jvc schools", "jvc price per sqft"],
    "intent": "informational",
    "outline": ["Where JVC Is", "Getting Around", "Schools Nearby", "Parks",
                "JVC Prices in 2026", "Choosing a Building", "Renting vs Buying",
                "Ejari and Tenancy"],
    "faqs": ["Is JVC family friendly?", "How much is rent in JVC?",
             "Is JVC good for investors?", "How far is JVC from Marina?",
             "Does JVC have a metro?"],
}


def words(n):
    return " ".join(["community"] * n)


class FakeLLM:
    """Writes exactly the number of words each prompt step asks for, so the test
    checks that the requested budget adds up to ~1500 words."""

    def __init__(self, price_first=False):
        self.price_first = price_first
        self.calls = 0

    def chat(self, prompt, **kw):
        self.calls += 1
        if prompt.startswith(writer.RULES):        # _fit_length rewrite
            return "<h2>X</h2><p>" + words(writer.TARGET_WORDS) + "</p>"
        out = []
        for line in prompt.splitlines():
            if re.match(r"\d+\. <h2>Frequently Asked", line):
                out.append("<h2>Frequently Asked Questions</h2>")
            m = re.match(r"\d+\. (?:A (\d+)-word introduction|(<h2>.*?</h2>) "
                         r"followed by (?:about |a )?(\d+)[- ]word)", line)
            if m and m.group(1):
                out.append(f"<p>{words(int(m.group(1)))}</p>")
            elif m:
                out.append(f"{m.group(2)}<p>{words(int(m.group(3)))}</p>")
            if "Frequently Asked" in line:
                for q in re.findall(r"<h3>(.*?)</h3>", line):
                    out.append(f"<h3>{q}</h3><p>{words(writer.FAQ_ANSWER_WORDS)}</p>")
        if self.price_first and self.calls <= 2:
            out.append("<p>Apartments start from AED 850,000.</p>")
        return "\n".join(out)

    def chat_json(self, prompt, **kw):
        return dict(PLAN)


def fake_research(title):
    return {"candidates": [], "trends_top": [], "trends_rising": []}


class PricingRules(TestCase):
    def test_price_figures_detected(self):
        for s in ["AED 1.2 million", "1,500,000 AED", "Dhs 90,000 a year",
                  "$400,000", "price per sq ft", "a 7% rental yield",
                  "yields of around 6.5%", "the 4% DLD fee", "8 per cent ROI",
                  "commission of 2%"]:
            self.assertTrue(writer.find_pricing(s), s)

    def test_ordinary_numbers_allowed(self):
        for s in ["Handover is planned for 2027.", "a 60/40 payment plan",
                  "JVC has more than 30 parks", "Section 3 of the law",
                  "prices vary by building, so ask for the latest figures",
                  "within 15 minutes of Dubai Marina", "100% of the community"]:
            self.assertIsNone(writer.find_pricing(s), s)

    def test_pricing_topic_rejected(self):
        with self.assertRaises(ValueError):
            writer.check_topic("Apartment prices in Business Bay")
        writer.check_topic("Living in Business Bay")      # no error


@mock.patch("blog_automation.services.keywords.research", fake_research)
class Generation(TestCase):
    def setUp(self):
        self.batch = TopicBatch.objects.create(name="Dec", daily_limit=1)
        BlogAuthor.objects.create(name="Spacesmith Team")

    def run_cmd(self, llm):
        out = StringIO()
        with mock.patch("blog_automation.services.writer._chat", llm.chat), \
             mock.patch("blog_automation.services.writer.chat_json", llm.chat_json), \
             mock.patch("blog_automation.management.commands.daily_generate.time.sleep"):
            call_command("daily_generate", stdout=out)
        return out.getvalue()

    def test_duplicate_topic_skipped_and_next_one_used(self):
        BlogPost.objects.create(title="Living in Dubai Marina: A Guide",
                                content="<p>x</p>", status="published")
        dup = Topic.objects.create(batch=self.batch, title="living in dubai marina - a guide")
        ok = Topic.objects.create(batch=self.batch, title="Living in JVC")
        self.run_cmd(FakeLLM())
        dup.refresh_from_db(); ok.refresh_from_db()
        self.assertEqual(dup.status, "skipped")
        self.assertIn("/insights/living-in-dubai-marina-a-guide/", dup.error)
        self.assertEqual(ok.status, "done")        # still 1 blog for the day

    def test_ai_title_clash_falls_back_to_topic_title(self):
        BlogPost.objects.create(title=PLAN["title"], content="<p>x</p>")
        Topic.objects.create(batch=self.batch, title="JVC for first-time tenants")
        self.run_cmd(FakeLLM())
        gb = GeneratedBlog.objects.get()
        self.assertEqual(gb.title, "JVC for first-time tenants")
        self.assertEqual(gb.slug, "jvc-for-first-time-tenants")

    def test_article_is_about_1500_words_and_price_free(self):
        Topic.objects.create(batch=self.batch, title="Living in JVC")
        llm = FakeLLM(price_first=True)
        self.run_cmd(llm)
        gb = GeneratedBlog.objects.get()
        # word budget alone reaches the target: 2 halves + 2 pricing retries,
        # no length-fixing rewrite needed
        self.assertEqual(llm.calls, 4)
        self.assertTrue(writer.MIN_WORDS <= gb.word_count <= writer.MAX_WORDS,
                        gb.word_count)
        self.assertIsNone(writer.find_pricing(gb.content))
        # pricing headings, FAQs and keywords were dropped from the plan
        self.assertNotIn("Prices", gb.content)
        self.assertNotIn("How much is rent", gb.content)
        self.assertNotIn("jvc price per sqft", gb.secondary_keywords)

    def test_pricing_topic_fails_without_llm_call(self):
        t = Topic.objects.create(batch=self.batch, title="Cheapest apartments in JVC")
        llm = FakeLLM()
        self.run_cmd(llm)
        t.refresh_from_db()
        self.assertEqual(t.status, "failed")
        self.assertIn("Pricing topic", t.error)
        self.assertEqual(llm.calls, 0)


class Publishing(TestCase):
    def make(self, **kw):
        return GeneratedBlog.objects.create(
            title="Living in JVC", slug="living-in-jvc", subtitle="Sub",
            content="<h2>A</h2><p>Text</p>", meta_title="M" * 90,
            meta_description="D" * 200, primary_keyword="living in jvc", **kw)

    def test_publish_now_is_live(self):
        gb = self.make()
        gb.status = GeneratedBlog.STATUS_PUBLISHED
        post = sync_to_blog(gb)
        self.assertTrue(post.is_published)
        self.assertEqual(len(post.meta_title), 70)          # fits BlogPost field
        self.assertEqual(len(post.meta_description), 160)
        self.assertEqual(self.client.get("/insights/living-in-jvc/").status_code, 200)

    def test_scheduled_hidden_until_time(self):
        gb = self.make(planned_publish_at=timezone.now() + timedelta(days=1))
        gb.status = GeneratedBlog.STATUS_SCHEDULED
        post = sync_to_blog(gb)
        self.assertTrue(post.is_published)
        self.assertEqual(self.client.get("/insights/living-in-jvc/").status_code, 404)
        BlogPost.objects.filter(pk=post.pk).update(
            publish_date=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.client.get("/insights/living-in-jvc/").status_code, 200)

    def test_back_to_draft_takes_it_offline(self):
        gb = self.make()
        gb.status = GeneratedBlog.STATUS_PUBLISHED
        sync_to_blog(gb)
        gb.status = GeneratedBlog.STATUS_REJECTED
        post = sync_to_blog(gb)
        self.assertFalse(post.is_published)

    def test_existing_slug_is_not_overwritten_or_suffixed(self):
        BlogPost.objects.create(title="Old", slug="living-in-jvc", content="<p>x</p>")
        gb = self.make()
        gb.status = GeneratedBlog.STATUS_PUBLISHED
        with self.assertRaises(ValueError):
            sync_to_blog(gb)
        self.assertEqual(BlogPost.objects.count(), 1)


class DuplicateKeys(TestCase):
    def test_rejected_drafts_do_not_block(self):
        GeneratedBlog.objects.create(title="Off-plan in Dubai", content="x",
                                     status=GeneratedBlog.STATUS_REJECTED)
        self.assertIsNone(duplicates.find("Off-plan in Dubai"))
        GeneratedBlog.objects.create(title="Off-plan in Dubai", content="x")
        self.assertEqual(duplicates.find("off plan in dubai!"), "off-plan-in-dubai")


class AdminScreens(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        self.client.force_login(User.objects.create_superuser("a", "a@a.ae", "pw"))

    def test_bulk_topics_skip_existing_blogs_and_repeats(self):
        BlogPost.objects.create(title="Golden Visa Through Property", content="<p>x</p>")
        r = self.client.post("/admin/blog_automation/topicbatch/add/", {
            "name": "Jan", "daily_limit": 3, "is_active": "on",
            "bulk_topics": "golden visa through property\nLiving in JVC\nliving in JVC\n",
            "topics-TOTAL_FORMS": 0, "topics-INITIAL_FORMS": 0,
        }, follow=True)
        self.assertEqual(list(Topic.objects.values_list("title", flat=True)),
                         ["Living in JVC"])
        text = r.content.decode()
        self.assertIn("1 topic(s) added", text)
        self.assertIn("a blog with that title already exists", text)

    def test_pages_render(self):
        for url in ["/admin/blog_automation/generatedblog/",
                    "/admin/blog_automation/topic/",
                    "/admin/blog_automation/topicbatch/"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)
