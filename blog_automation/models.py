from django.db import models
from django_ckeditor_5.fields import CKEditor5Field


class TopicBatch(models.Model):
    name = models.CharField(max_length=120)
    daily_limit = models.PositiveSmallIntegerField(default=3)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class Topic(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending"
        PROCESSING = "processing"
        DONE = "done"
        FAILED = "failed"
        SKIPPED = "skipped", "Skipped (duplicate)"

    batch = models.ForeignKey(TopicBatch, on_delete=models.CASCADE, related_name="topics")
    title = models.CharField("Main keyword", max_length=255)
    supporting_keywords = models.TextField(
        blank=True,
        help_text="5 supporting keywords, separated by commas. Leave empty to let "
                  "the automation choose them from Google research.")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    error = models.TextField(blank=True)
    planned_publish_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return self.title


class GeneratedBlog(models.Model):
    # The status the admin picks here is mirrored onto the website BlogPost on save:
    #   draft     -> not on the website (generated items start here)
    #   published -> live on the website now
    #   scheduled -> goes live at planned_publish_at
    #   rejected  -> not on the website
    STATUS_DRAFT = "draft"
    STATUS_PUBLISHED = "published"
    STATUS_SCHEDULED = "scheduled"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_DRAFT, "Draft (awaiting review)"),
        (STATUS_PUBLISHED, "Published (live on website)"),
        (STATUS_SCHEDULED, "Scheduled (goes live at planned time)"),
        (STATUS_REJECTED, "Rejected"),
    ]

    topic = models.OneToOneField(Topic, null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="generated")
    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, blank=True,
                            help_text="URL of the post: /insights/<slug>/. "
                                      "Leave empty to generate from the title.")
    subtitle = models.CharField(max_length=200, blank=True,
                                help_text="Shown under the title on the blog page.")
    excerpt = models.TextField(blank=True, help_text="Short SEO excerpt shown on "
                                                     "the blog list.")
    research = models.TextField("SEO research", blank=True,
                                help_text="Google research and keyword checks done "
                                          "before writing.")
    content = CKEditor5Field("Content", config_name="default")
    image = models.ImageField(upload_to="blog/posts/", blank=True, null=True)
    meta_title = models.TextField(blank=True)
    meta_description = models.TextField(blank=True)

    primary_keyword = models.CharField(max_length=120, blank=True)
    secondary_keywords = models.JSONField(default=list, blank=True)
    keyword_data = models.JSONField(default=dict, blank=True)
    word_count = models.PositiveIntegerField(default=0)

    status = models.CharField(max_length=10, choices=STATUS_CHOICES,
                              default=STATUS_DRAFT, db_index=True,
                              help_text="Change to 'Published' and save to put this "
                                        "blog on the website.")
    planned_publish_at = models.DateTimeField(null=True, blank=True,
                                              help_text="Used only when status is 'Scheduled'.")
    published_blog = models.OneToOneField("blogs.BlogPost", null=True, blank=True,
                                          on_delete=models.SET_NULL, related_name="generated_source")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title
