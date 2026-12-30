import os
import subprocess
import sys

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.shortcuts import redirect
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html
from django.views.decorators.http import require_POST

from .models import TopicBatch, Topic, GeneratedBlog
from .services import duplicates
from .services.publisher import sync_to_blog
from .services.slots import is_running, local, log_tail, next_free_slot
from .services.writer import count_words, find_pricing, parse_supporting


# ---------- Topic batches and topics ----------

class BatchForm(forms.ModelForm):
    bulk_topics = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 15}), required=False,
        help_text="One blog per line: the main keyword, e.g. "
                  "<code>Living in Dubai Marina</code>. Optionally add | and preferred "
                  "related keywords, e.g. <code>Living in Dubai Marina | Dubai Marina "
                  "apartments, Dubai Marina Walk</code>; the AI picks the secondary "
                  "keywords, giving these priority. Main keywords that already exist "
                  "as a blog or a topic are left out.")

    class Meta:
        model = TopicBatch
        fields = "__all__"


class TopicInline(admin.TabularInline):
    model = Topic
    extra = 0
    fields = ("title", "supporting_keywords", "status", "planned_publish_at", "error")
    readonly_fields = ("status", "planned_publish_at", "error")


@admin.register(TopicBatch)
class TopicBatchAdmin(admin.ModelAdmin):
    form = BatchForm
    list_display = ("name", "daily_limit", "is_active")
    inlines = [TopicInline]

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        lines = [l.strip() for l in form.cleaned_data["bulk_topics"].splitlines() if l.strip()]
        if not lines:
            return
        blog_keys = duplicates.existing_keys()
        topic_keys = {duplicates.key(t) for t in Topic.objects
                      .exclude(status__in=["failed", "skipped"])
                      .values_list("title", flat=True)}
        new, dup_blog, dup_topic, short = [], [], [], []
        for line in lines:
            title, _, rest = line.partition("|")
            title = " ".join(title.split())
            supporting = parse_supporting(rest)
            k = duplicates.key(title)
            if not k:
                continue
            if k in blog_keys:
                dup_blog.append(title)
            elif k in topic_keys:
                dup_topic.append(title)
            else:
                topic_keys.add(k)
                new.append(Topic(batch=obj, title=title[:255],
                                 supporting_keywords=", ".join(supporting)))
        Topic.objects.bulk_create(new)
        messages.success(request, f"{len(new)} topic(s) added.")

        if dup_blog:
            messages.warning(request, f"{len(dup_blog)} left out, a blog with that "
                             "title already exists: " + "; ".join(dup_blog[:10]))
        if dup_topic:
            messages.warning(request, f"{len(dup_topic)} left out, already a topic: "
                             + "; ".join(dup_topic[:10]))


@admin.action(description="Reset selected topics to pending (regenerate)")
def reset_topics(modeladmin, request, qs):
    # a topic whose draft was REJECTED can be generated again: the rejected
    # draft is kept for reference but unlinked from the topic. Topics with a
    # draft that is not rejected are left alone to avoid duplicates.
    GeneratedBlog.objects.filter(topic__in=qs,
                                 status=GeneratedBlog.STATUS_REJECTED).update(topic=None)
    n = qs.filter(generated__isnull=True).update(
        status="pending", error="", planned_publish_at=None)
    kept = qs.count() - n
    if kept:
        messages.warning(request, f"{kept} topic(s) not reset: they have a draft "
                         "that is not rejected. Reject the draft first.")
    messages.success(request, f"{n} topic(s) reset.")


@admin.register(Topic)
class TopicAdmin(admin.ModelAdmin):
    list_display = ("title", "supporting_keywords", "batch", "status",
                    "planned_publish_at", "has_review_item", "error_short")
    list_filter = ("status", "batch")
    search_fields = ("title", "supporting_keywords")
    actions = [reset_topics]

    @admin.display(boolean=True, description="Generated")
    def has_review_item(self, obj):
        return hasattr(obj, "generated")

    @admin.display(description="Note")
    def error_short(self, obj):
        return (obj.error[:90] + "…") if len(obj.error) > 90 else obj.error


# ---------- Review queue ----------
# Generated blogs arrive here as "Draft". The admin reviews/edits one, changes
# Status to "Published" (or "Scheduled") and saves: the website Blog is then
# created or updated to match. Moving it back to Draft/Rejected takes it off
# the website again.

def _set_status(request, qs, status):
    ok = 0
    for gb in qs:
        gb.status = status
        gb.save(update_fields=["status"])
        try:
            sync_to_blog(gb)
            ok += 1
        except Exception as e:
            gb.status = GeneratedBlog.STATUS_DRAFT
            gb.save(update_fields=["status"])
            messages.error(request, f"{gb.title}: {e}")
    if ok:
        messages.success(request, f"{ok} blog(s) set to '{status}'.")


@admin.action(description="Publish selected on the website now")
def publish_now(modeladmin, request, qs):
    _set_status(request, qs, GeneratedBlog.STATUS_PUBLISHED)


@admin.action(description="Schedule selected for their planned time")
def schedule_selected(modeladmin, request, qs):
    _set_status(request, qs, GeneratedBlog.STATUS_SCHEDULED)


@admin.action(description="Reject selected (removes them from the website)")
def reject(modeladmin, request, qs):
    _set_status(request, qs, GeneratedBlog.STATUS_REJECTED)


def start_generation_in_background():
    """Run `daily_generate --next-free-day` as its own process: one run takes
    minutes, far longer than a web request may last. Its output goes to the
    server log (gunicorn / DigitalOcean) and to logs/blog_generate.log."""
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = (subprocess.CREATE_NEW_PROCESS_GROUP
                                   | subprocess.CREATE_NO_WINDOW)
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(
        [sys.executable, "-u", str(settings.BASE_DIR / "manage.py"),
         "daily_generate", "--next-free-day"],
        cwd=settings.BASE_DIR, stdin=subprocess.DEVNULL,
        env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"},
        **kwargs)


@admin.register(GeneratedBlog)
class GeneratedBlogAdmin(admin.ModelAdmin):
    change_list_template = "admin/blog_automation/generatedblog/change_list.html"
    list_display = ("title", "primary_keyword", "word_count", "status", "created_at",
                    "planned_publish_at", "blog_status")
    list_filter = ("status",)
    search_fields = ("title", "primary_keyword", "content")
    readonly_fields = ("topic", "published_blog", "word_count", "created_at",
                       "keyword_data", "research_report")
    actions = [publish_now, schedule_selected, reject]
    # research first (marketing: present the research before the blog)
    fieldsets = (
        ("SEO research (done before writing)", {
            "fields": ("research_report",)}),
        ("Publishing", {
            "fields": ("status", "planned_publish_at", "published_blog")}),
        ("SEO", {
            "fields": ("title", "slug", "meta_title", "meta_description", "excerpt",
                       "subtitle", "primary_keyword", "secondary_keywords")}),
        ("Article", {
            "fields": ("image", "content", "word_count")}),
        ("Technical", {
            "classes": ("collapse",),
            "fields": ("topic", "created_at", "keyword_data")}),
    )

    @admin.display(description="Research and keyword checks")
    def research_report(self, obj):
        if not obj.research:
            return "-"
        return format_html('<pre style="white-space:pre-wrap;max-height:28rem;'
                           'overflow:auto;font-size:12px;margin:0">{}</pre>',
                           obj.research)

    def get_urls(self):
        return [
            path("generate-next/",
                 self.admin_site.admin_view(require_POST(self.generate_next_view)),
                 name="blog_automation_generatedblog_generate_next"),
        ] + super().get_urls()

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context["generation_running"] = is_running()
        if request.user.is_superuser:
            extra_context["generation_log"] = log_tail()
        return super().changelist_view(request, extra_context)

    def generate_next_view(self, request):
        back = reverse("admin:blog_automation_generatedblog_changelist")
        if not self.has_add_permission(request):
            messages.error(request, "You don't have permission to generate blogs.")
            return redirect(back)
        if is_running():
            messages.warning(request, "A blog generation is already running. "
                                      "Refresh this page in a few minutes.")
            return redirect(back)

        plans = []
        for batch in TopicBatch.objects.filter(is_active=True):
            pending = batch.topics.filter(status="pending").count()
            if pending:
                slot = local(next_free_slot(batch))
                plans.append(f"{batch.name}: {min(pending, batch.daily_limit)} "
                             f"blog(s) for {slot:%d %b %Y}")
        if not plans:
            messages.warning(request, "No pending topics in any active topic batch. "
                                      "Add topics to a Topic batch first.")
            return redirect(back)

        try:
            proc = start_generation_in_background()
        except Exception as e:
            messages.error(request, f"Could not start generation: {e}")
            return redirect(back)
        messages.success(request, f"Generation started, process {proc.pid} ("
                         + "; ".join(plans) + "). About 15-60 seconds per blog; "
                         "refresh this page to follow the log below.")
        return redirect(back)

    @admin.display(description="Website Blog")
    def blog_status(self, obj):
        post = obj.published_blog
        if not post:
            return "-"
        if not post.is_published:
            return "Draft"
        if post.publish_date > timezone.now():
            return f"Scheduled {local(post.publish_date):%d %b %H:%M}"
        return "Published"

    def save_model(self, request, obj, form, change):
        obj.word_count = count_words(obj.content or "")
        super().save_model(request, obj, form, change)

        price = find_pricing(obj.content or "")
        if price:
            messages.warning(request, f"The content contains a price figure "
                             f"('{price}'). Spacesmith blogs should not quote prices.")

        try:
            blog = sync_to_blog(obj)
        except Exception as e:
            obj.status = GeneratedBlog.STATUS_DRAFT
            obj.save(update_fields=["status"])
            messages.error(request, f"Could not update the website Blog: {e}")
            return

        if blog is None:
            return

        if obj.status == GeneratedBlog.STATUS_SCHEDULED:
            note = (
                f"scheduled for {local(obj.planned_publish_at):%d %b %Y %H:%M} (Dubai)"
            )
        elif obj.status == GeneratedBlog.STATUS_PUBLISHED:
            note = "published on the website"
        else:
            note = "taken off the website (Draft)"

        messages.success(request, f"Blog #{blog.pk} (/insights/{blog.slug}/) is {note}.")