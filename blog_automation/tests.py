"""Tests for the company-standard writer plus Spacesmith's extras. The LLM and
Google are faked, so these run offline and cost no Groq tokens:
    python manage.py test blog_automation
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

MAIN = "Living in Dubai Marina"
SUPPORTING = ["Dubai Marina apartments", "Dubai Marina Walk"]


def words(n):
    return " ".join(["community"] * max(n, 0)) + ("." if n > 0 else "")


class FakeLLM:
    """Answers the company prompts: writes the number of words each step asks."""

    def __init__(self, title=None, price_first=False, india_first=False,
                 excerpt="Living in Dubai Marina explained: transport, homes, "
                         "family life and what to check before you move.",
                 stretch=1.0):
        self.title, self.price_first, self.india_first = title, price_first, india_first
        self.excerpt, self.stretch = excerpt, stretch
        self.calls = 0
        self.plan_prompt = ""

    def chat_json(self, prompt, **kw):
        self.plan_prompt = prompt
        topic = re.search(r"Main keyword: (.+)", prompt).group(1).strip()
        return {"title": self.title if self.title is not None else f"{topic}: A Guide",
                "meta_title": f"{topic} | Spacesmith",
                "meta_description": f"{topic}: what to know before you move.",
                "primary_keyword": "something else",
                "secondary_keywords": ["dubai marina walk", "marina apartments"],
                "intent": "informational",
                "excerpt": self.excerpt,
                "outline": [f"Why {topic}", "Transport", "Dining", "Families",
                            "Renting", "Buying"],
                "faqs": ["Is it family friendly?", "Is there a metro?",
                         "Can I rent short term?", "Is it freehold?"]}

    def chat(self, prompt, **kw):
        self.calls += 1
        m = re.search(r"Rewrite the HTML section below to about (\d+) words", prompt)
        if m:                                           # length fix: keep headings
            body = prompt.split("Return HTML only.\n\n", 1)[1]
            heads = "".join(re.findall(r"<h[23]>.*?</h[23]>", body))
            keep = MAIN if MAIN in body else ""
            n = int(m.group(1)) - len(keep.split())
            return f"{heads}<p>{keep} {words(n)}</p>"
        out = []
        st = self.stretch if self.calls <= 2 else 1.0   # first drafts may be long
        for line in prompt.splitlines():
            m = re.match(r"\d+\. A (\d+)-word introduction", line)
            if m:
                out.append(f"<p>{MAIN} {words(int(int(m.group(1)) * st) - 4)}</p>")
            m = re.match(r"\d+\. (<h2>.*?</h2>) followed by (?:about |at least |a )?"
                         r"(\d+)[- ]word", line)
            if m:
                h3 = "<h3>Key points</h3>" if "<h3> subheadings" in line else ""
                n = int(int(m.group(2)) * st) - (2 if h3 else 0)
                out.append(f"{m.group(1)}{h3}<p>{words(n)}</p>")
            if re.match(r"\d+\. <h2>Frequently Asked", line):
                out.append("<h2>Frequently Asked Questions</h2>")
                for q in re.findall(r"<h3>(.*?)</h3>", line):
                    out.append(f"<h3>{q}</h3><p>{words(int(50 * st))}</p>")
        if self.price_first and self.calls <= 2:
            out.append("<p>Apartments start from AED 850,000.</p>")
        if self.india_first and self.calls <= 2:
            out.append("<p>Popular with buyers from Mumbai.</p>")
        return "\n".join(out)


def fake_google(title):
    return {"candidates": ["dubai marina walk", "dubai marina apartments"],
            "trends_top": ["jbr beach"], "trends_rising": []}


@mock.patch("blog_automation.services.keywords.research", fake_google)
class CompanyWriter(TestCase):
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

    def test_company_structure(self):
        t = Topic.objects.create(batch=self.batch, title=MAIN)
        llm = FakeLLM()
        self.run_cmd(llm)
        t.refresh_from_db()
        self.assertEqual(t.status, "done", t.error)
        gb = GeneratedBlog.objects.get()
        html = gb.content
        self.assertEqual(llm.calls, 2)                       # 2 writing calls
        self.assertTrue(1200 <= gb.word_count <= 1500, gb.word_count)  # incl. FAQ
        self.assertEqual(gb.word_count, writer.count_words(html))
        self.assertTrue(gb.excerpt.startswith("Living in Dubai Marina explained"))
        # every H2 section except Conclusion and FAQ has an H3 subheading
        before_faq = html.split("<h2>Frequently Asked")[0]
        for sec in re.split(r"<h2>", before_faq)[1:]:
            if not sec.startswith("Conclusion"):
                self.assertIn("<h3>", sec, sec[:60])
        self.assertEqual(gb.primary_keyword, MAIN)           # topic = main keyword
        self.assertEqual(gb.title, f"{MAIN}: A Guide")
        h2 = re.findall(r"<h2>(.*?)</h2>", html)
        self.assertEqual(h2[-2:], ["Conclusion", "Frequently Asked Questions"])
        self.assertEqual(len(re.findall(r"<h3>", html.split("Frequently Asked")[1])), 4)
        self.assertIn("Google autocomplete suggestions", gb.research)
        self.assertNotIn("<h1", html)

    def test_too_long_draft_is_brought_into_range(self):
        Topic.objects.create(batch=self.batch, title=MAIN)
        self.run_cmd(FakeLLM(stretch=1.6))                  # ~2,100-word drafts
        gb = GeneratedBlog.objects.get()
        self.assertTrue(1200 <= gb.word_count <= 1500, gb.word_count)
        self.assertNotIn("NOTE:", gb.research)


    def test_missing_excerpt_built_from_intro(self):
        Topic.objects.create(batch=self.batch, title=MAIN)
        self.run_cmd(FakeLLM(excerpt=""))
        gb = GeneratedBlog.objects.get()
        self.assertTrue(gb.excerpt.startswith(MAIN), gb.excerpt)
        self.assertLessEqual(len(gb.excerpt), 300)

    def test_spacesmith_rules_are_in_the_prompt(self):
        base = writer.RULES + writer.SPACESMITH_RULES
        for phrase in ("NOT on Dubai Creek", "RERA Form F", "Oqood",
                       "only for renting", "NO INVENTED NAMES", "NO PRICING",
                       "never 'Persian Gulf'", "NEVER INVENT ORGANISATIONS",
                       "NO SPECIFIC FACILITY NAMES OR NUMBERS"):
            self.assertIn(phrase, base)

    def test_title_without_main_keyword_falls_back(self):
        Topic.objects.create(batch=self.batch, title=MAIN)
        self.run_cmd(FakeLLM(title="A Guide to Coastal Living"))
        gb = GeneratedBlog.objects.get()
        self.assertEqual(gb.title, MAIN)
        self.assertEqual(gb.slug, "living-in-dubai-marina")

    def test_marketing_keywords_offered_first(self):
        Topic.objects.create(batch=self.batch, title=MAIN,
                             supporting_keywords="family living in Dubai Marina")
        llm = FakeLLM()
        self.run_cmd(llm)
        self.assertIn("['family living in Dubai Marina', 'dubai marina walk'",
                      llm.plan_prompt)

    def test_price_is_rewritten(self):
        Topic.objects.create(batch=self.batch, title=MAIN)
        self.run_cmd(FakeLLM(price_first=True))
        gb = GeneratedBlog.objects.get()
        self.assertIsNone(writer.find_pricing(gb.content))

    def test_daily_limit_postpones_instead_of_failing(self):
        from blog_automation.services import llm
        t = Topic.objects.create(batch=self.batch, title=MAIN)
        fake = FakeLLM()
        def limited(prompt, **kw):
            raise llm.DailyLimitReached("Groq daily limit reached for 'big'.")
        fake.chat = limited
        self.run_cmd(fake)
        t.refresh_from_db()
        self.assertEqual(t.status, "pending")
        self.assertTrue(t.error.startswith("Waiting: Groq daily limit"))
        self.assertFalse(GeneratedBlog.objects.exists())

    def test_first_half_has_no_conclusion_instruction(self):
        Topic.objects.create(batch=self.batch, title=MAIN)
        prompts = []
        fake = FakeLLM()
        orig = fake.chat
        def spy(prompt, **kw):
            prompts.append((prompt, kw))
            return orig(prompt, **kw)
        fake.chat = spy
        self.run_cmd(fake)
        first = [p for p, _ in prompts if "-word introduction" in p][0]
        self.assertIn("Do NOT write any conclusion", first)
        # like the company script: no model forced, so the big model writes and
        # the small one takes over only if the big one's daily limit is used up
        writing = [kw for p, kw in prompts if "Write ONLY these parts" in p]
        self.assertTrue(all("model" not in kw for kw in writing))

    def test_india_content_is_rewritten(self):
        Topic.objects.create(batch=self.batch, title=MAIN)
        self.run_cmd(FakeLLM(india_first=True))
        self.assertNotIn("Mumbai", GeneratedBlog.objects.get().content)

    def test_duplicate_skipped_and_next_used(self):
        BlogPost.objects.create(title=MAIN, content="<p>x</p>", status="published")
        dup = Topic.objects.create(batch=self.batch, title=MAIN)
        ok = Topic.objects.create(batch=self.batch, title="Living in JVC")
        self.run_cmd(FakeLLM())
        dup.refresh_from_db(); ok.refresh_from_db()
        self.assertEqual((dup.status, ok.status), ("skipped", "done"))

    def test_ai_title_that_exists_falls_back_to_main_keyword(self):
        BlogPost.objects.create(title=f"{MAIN}: A Guide", content="<p>x</p>")
        Topic.objects.create(batch=self.batch, title=MAIN)
        self.run_cmd(FakeLLM())
        self.assertEqual(GeneratedBlog.objects.get().title, MAIN)


class FitLength(TestCase):
    def test_only_main_sections_are_resized(self):
        html = (f"<p>INTRO {words(300)}</p>"
                + "".join(f"<h2>S{i}</h2><h3>Sub</h3><p>{words(260)}</p>" for i in range(6))
                + f"<h2>Conclusion</h2><p>CLOSE {words(200)}</p>"
                + f"<h2>Frequently Asked Questions</h2><h3>Q?</h3><p>FAQ {words(60)}</p>")
        sent = []

        def fake_chat(prompt, **kw):
            body = prompt.split("Return HTML only.\n\n", 1)[1]
            sent.append(body)
            goal = int(re.search(r"to about (\d+) words", prompt).group(1))
            return "<h3>Sub</h3><p>" + words(goal) + "</p>"

        with mock.patch.object(writer, "chat", fake_chat):
            out = writer._fit_length(html, MAIN)
        self.assertTrue(sent)
        for body in sent:                       # intro, conclusion, FAQ untouched
            self.assertNotIn("INTRO", body)
            self.assertNotIn("CLOSE", body)
            self.assertNotIn("FAQ", body)
        self.assertIn("INTRO", out)
        self.assertTrue(1200 <= writer.count_words(out) <= 1500, writer.count_words(out))


class Helpers(TestCase):
    def test_pricing(self):
        for s in ["AED 1.2 million", "1,500,000 AED", "Dhs 90,000", "$400,000"]:
            self.assertTrue(writer.find_pricing(s), s)
        for s in ["Handover in 2027.", "a 60/40 payment plan", "30 parks"]:
            self.assertIsNone(writer.find_pricing(s), s)

    def test_parse_supporting(self):
        self.assertEqual(writer.parse_supporting(" a , b; a ,,c "), ["a", "b", "c"])


class Publishing(TestCase):
    def make(self, **kw):
        return GeneratedBlog.objects.create(
            title="Living in JVC", slug="living-in-jvc", excerpt="Short excerpt",
            content="<h2>A</h2><p>Text</p>", meta_title="M" * 90,
            meta_description="D" * 400, primary_keyword="living in jvc", **kw)

    def test_publish_now_is_live(self):
        gb = self.make()
        gb.status = GeneratedBlog.STATUS_PUBLISHED
        post = sync_to_blog(gb)
        self.assertTrue(post.is_published)
        self.assertEqual(len(post.meta_title), 70)
        self.assertEqual(len(post.meta_description), 320)     # widened field
        self.assertEqual(post.excerpt, "Short excerpt")
        self.assertEqual(self.client.get("/insights/living-in-jvc/").status_code, 200)

    def test_scheduled_hidden_until_time(self):
        gb = self.make(planned_publish_at=timezone.now() + timedelta(days=1))
        gb.status = GeneratedBlog.STATUS_SCHEDULED
        post = sync_to_blog(gb)
        self.assertEqual(self.client.get("/insights/living-in-jvc/").status_code, 404)
        BlogPost.objects.filter(pk=post.pk).update(
            publish_date=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.client.get("/insights/living-in-jvc/").status_code, 200)

    def test_existing_slug_is_not_overwritten(self):
        BlogPost.objects.create(title="Old", slug="living-in-jvc", content="<p>x</p>")
        gb = self.make()
        gb.status = GeneratedBlog.STATUS_PUBLISHED
        with self.assertRaises(ValueError):
            sync_to_blog(gb)


class AdminScreens(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        self.client.force_login(User.objects.create_superuser("a", "a@a.ae", "pw"))

    def test_bulk_lines_with_supporting_keywords(self):
        BlogPost.objects.create(title="Golden Visa Through Property", content="<p>x</p>")
        r = self.client.post("/admin/blog_automation/topicbatch/add/", {
            "name": "Jan", "daily_limit": 3, "is_active": "on",
            "bulk_topics": (f"{MAIN} | {', '.join(SUPPORTING)}\n"
                            "golden visa through property | a, b\n"
                            "Living in JVC\n"
                            "Dubai Hills guide | one, two\n"),
            "topics-TOTAL_FORMS": 0, "topics-INITIAL_FORMS": 0,
        }, follow=True)
        topics = {t.title: t.supporting_keywords for t in Topic.objects.all()}
        self.assertEqual(topics[MAIN], ", ".join(SUPPORTING))
        self.assertEqual(topics["Living in JVC"], "")
        self.assertNotIn("golden visa through property", topics)
        text = r.content.decode()
        self.assertIn("3 topic(s) added", text)

    def test_pages_render(self):
        gb = GeneratedBlog.objects.create(title="T", content="<p>x</p>",
                                          research="Source: test")
        for url in ["/admin/blog_automation/generatedblog/",
                    f"/admin/blog_automation/generatedblog/{gb.pk}/change/",
                    "/admin/blog_automation/topic/",
                    "/admin/blog_automation/topicbatch/"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)


class DuplicateKeys(TestCase):
    def test_rejected_drafts_do_not_block(self):
        GeneratedBlog.objects.create(title="Off-plan in Dubai", content="x",
                                     status=GeneratedBlog.STATUS_REJECTED)
        self.assertIsNone(duplicates.find("Off-plan in Dubai"))
        GeneratedBlog.objects.create(title="Off-plan in Dubai", content="x")
        self.assertEqual(duplicates.find("off plan in dubai!"), "off-plan-in-dubai")


class ResetTopics(TestCase):
    def test_rejected_draft_allows_regeneration(self):
        from django.contrib.auth.models import User
        self.client.force_login(User.objects.create_superuser("a", "a@a.ae", "pw"))
        b = TopicBatch.objects.create(name="B")
        t1 = Topic.objects.create(batch=b, title="One", status="done")
        t2 = Topic.objects.create(batch=b, title="Two", status="done")
        GeneratedBlog.objects.create(topic=t1, title="One", content="x",
                                     status=GeneratedBlog.STATUS_REJECTED)
        GeneratedBlog.objects.create(topic=t2, title="Two", content="x")   # draft
        self.client.post("/admin/blog_automation/topic/", {
            "action": "reset_topics", "_selected_action": [t1.pk, t2.pk]})
        t1.refresh_from_db(); t2.refresh_from_db()
        self.assertEqual((t1.status, t2.status), ("pending", "done"))
        self.assertEqual(GeneratedBlog.objects.count(), 2)   # nothing deleted