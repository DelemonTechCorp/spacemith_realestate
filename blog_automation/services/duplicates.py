"""Duplicate check: never generate a blog whose title or slug already exists.

Two titles count as the same when they give the same slug, so
"Living in JVC: A Guide" and "living in jvc - a guide" match.
Checked against:
  - every website BlogPost (any status: published, draft, scheduled, archived)
  - every GeneratedBlog that has not been rejected
"""
from django.utils.text import slugify

from blogs.models import BlogPost
from blog_automation.models import GeneratedBlog


def key(text):
    return slugify(text or "")


def existing_keys():
    """Slugs, and slugified titles, of everything already written."""
    keys = set()
    for title, slug in BlogPost.objects.values_list("title", "slug"):
        keys.update((key(title), slug))
    for title, slug in (GeneratedBlog.objects
                        .exclude(status=GeneratedBlog.STATUS_REJECTED)
                        .values_list("title", "slug")):
        keys.update((key(title), slug))
    keys.discard("")
    return keys


def find(text, keys=None):
    """Return the matching slug if `text` duplicates an existing blog, else None."""
    k = key(text)
    if not k:
        return None
    return k if k in (keys if keys is not None else existing_keys()) else None
