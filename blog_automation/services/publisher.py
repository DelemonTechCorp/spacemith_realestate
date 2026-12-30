"""Copy a reviewed GeneratedBlog into the website model blogs.BlogPost.

BlogPost status mapping (blogs/models.py syncs is_published from status):
  Published  -> status=published, publish_date=now          (live now)
  Scheduled  -> status=published, publish_date=planned time (the list, sitemap
                and detail page only show posts with publish_date <= now)
  Draft / Rejected -> status=draft                          (off the site)
"""
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from django.utils.text import slugify

from blogs.models import BlogAuthor, BlogPost
from blog_automation.models import GeneratedBlog

# cache keys used by blogs/views.py
BLOG_CACHE_KEYS = ["spacesmith_blog_featured", "spacesmith_blog_sidebar",
                   "spacesmith_blog_recent"]


def default_author():
    """Author named in settings.BLOG_AUTOMATION_AUTHOR, else the first active one."""
    name = getattr(settings, "BLOG_AUTOMATION_AUTHOR", "")
    qs = BlogAuthor.objects.filter(is_active=True)
    return (name and qs.filter(name__iexact=name).first()) or qs.first()


def new_slug(gb):
    """Slug for a new BlogPost. Never auto-suffixes (-2, -3): a clash means the
    blog already exists, which the duplicate rule forbids."""
    slug = slugify(gb.slug or gb.title)[:220]
    if not slug:
        raise ValueError("Title gives an empty slug; edit the title.")
    if BlogPost.objects.filter(slug=slug).exists():
        raise ValueError(f"A website blog with the slug '{slug}' already exists "
                         "(/insights/{slug}/). Change the title or slug of this "
                         "draft, or reject it.".replace("{slug}", slug))
    return slug


def sync_to_blog(gb):
    """Make the website BlogPost match gb.status. Returns the BlogPost or None."""
    post = gb.published_blog
    goes_live = gb.status in (GeneratedBlog.STATUS_PUBLISHED,
                              GeneratedBlog.STATUS_SCHEDULED)

    if post is None and not goes_live:
        return None

    if post is None:
        post = BlogPost(slug=new_slug(gb), author=default_author())

    post.title = gb.title[:200]
    post.content = gb.content
    post.meta_title = (gb.meta_title or gb.title)[:70]
    # BlogPost.meta_description must allow 320 characters (see README)
    limit = BlogPost._meta.get_field("meta_description").max_length or 320
    post.meta_description = (gb.meta_description or "")[:limit]
    keywords = [gb.primary_keyword, *gb.secondary_keywords]
    post.meta_keywords = ", ".join(k for k in keywords if k)[:200]
    post.subtitle = gb.subtitle[:200]
    post.excerpt = (gb.excerpt or "")[:500]
    if gb.image:
        post.featured_image = gb.image.name

    now = timezone.now()
    if gb.status == GeneratedBlog.STATUS_PUBLISHED:
        post.status = BlogPost.PostStatus.PUBLISHED
        # keep the original date when an already-live post is just edited
        if not (post.pk and post.is_published and post.publish_date <= now):
            post.publish_date = now
    elif gb.status == GeneratedBlog.STATUS_SCHEDULED:
        when = gb.planned_publish_at
        if not when or when <= now:
            when = now + timedelta(minutes=5)
        gb.planned_publish_at = when
        post.status = BlogPost.PostStatus.PUBLISHED
        post.publish_date = when
    else:
        post.status = BlogPost.PostStatus.DRAFT

    post.save()           # BlogPost.save cleans HTML, sets excerpt, reading time
    cache.delete_many(BLOG_CACHE_KEYS)

    if gb.published_blog_id != post.pk or gb.status == GeneratedBlog.STATUS_SCHEDULED:
        gb.published_blog = post
        gb.save(update_fields=["published_blog", "planned_publish_at"])
    return post
