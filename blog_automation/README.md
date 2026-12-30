# Blog Automation: Spacesmith Real Estate

Every day this app writes new SEO articles with AI (Groq) and saves them as
**Drafts** under *Admin → Blog automation → Generated blogs*. Nothing reaches
`/insights/` until an admin sets a draft to **Published** (or **Scheduled**)
and saves it. The draft is then copied into `blogs.BlogPost`.

## House rules (enforced in code)

| Rule | Where | What happens |
|---|---|---|
| **No duplicate title or slug** | `services/duplicates.py` | Checked against every `BlogPost` (any status) and every non-rejected generated blog. Titles count as the same when they give the same slug (`"Living in JVC: A Guide"` = `"living in jvc - a guide"`). Applied three times: (1) when topics are pasted into a batch, duplicates are left out; (2) before generation, a duplicate topic is marked **Skipped** (no AI call) and the next pending topic takes its place in the daily limit; (3) if the AI rewrites the title into an existing one, the topic title is used instead. When publishing, an existing slug is an error, never `-2`. |
| **No pricing** | `services/writer.py` (`RULES`, `PRICE`, `PRICE_TOPIC`), `services/keywords.py` (`PRICEY`) | The prompts forbid prices, rents, price per sq ft, fee amounts and yield or ROI percentages. Price-type Google suggestions are dropped. Headings, FAQs and keywords about prices are removed from the plan. Any draft section that still contains a figure is rewritten (up to 3 tries). A topic that is about prices ("Cheapest apartments in JVC") fails with a clear message and costs no tokens. When an admin saves a draft that contains a price, a warning is shown. |
| **~1,500 words** | `services/writer.py` (`TARGET_WORDS`, `MIN_WORDS`, `MAX_WORDS`) | The word budget is split across intro, 7 sections, conclusion and FAQs so the first draft lands near 1,500. If it falls outside 1,400–1,650, the article is rewritten to fit. The count appears in the *Word count* column. |
| UAE only | `services/keywords.py` (`BANNED`) | India-specific terms are rejected, as before. |

## Install

1. Copy the `blog_automation` folder next to `blogs`, `main` and `properties`.
2. Apply the two small edits in `blogs_changes/` (see below).
3. `settings.py`:

   ```python
   INSTALLED_APPS = [
       # ...
       'blogs',
       'blog_automation',
   ]

   # Blog automation
   GROQ_API_KEY      = config('GROQ_API_KEY', default='')
   GROQ_WRITER_MODEL = config('GROQ_WRITER_MODEL', default='openai/gpt-oss-120b')
   GROQ_FAST_MODEL   = config('GROQ_FAST_MODEL',   default='openai/gpt-oss-20b')
   BLOG_AUTOMATION_AUTHOR = 'Spacesmith Team'   # a BlogAuthor name; else first active author
   BLOG_PUBLISH_TIMEZONE  = 'Asia/Dubai'        # TIME_ZONE is UTC, slots use Dubai time
   BLOG_PUBLISH_TIME      = (9, 0)              # planned publish time for drafts
   ```

   Add `GROQ_API_KEY=gsk_...` to `.env`.
4. Packages: `pip install openai requests pytrends` (`nh3` is already used by
   `blogs`; `pytrends` is optional).
5. `python manage.py makemigrations blog_automation && python manage.py migrate`
6. `python manage.py test blog_automation` should report 14 tests OK. They
   use a fake LLM, so they cost no Groq tokens.

### blogs_changes/

Scheduled posts are saved as `status=published` with a future `publish_date`.
The list page and sitemap already hide those, but the detail page and
"related posts" did not, so a scheduled post would be reachable early by URL.

- `blogs/views.py`: `blog_detail` now also filters `publish_date__lte=now`
  (post and *Next* link).
- `blogs/models.py`: `get_related_posts` now also filters `publish_date__lte=now`.

The full patched files are included. Compare them with yours before copying.

## Running it every day

The app has no scheduler of its own. Use cron on the server (as the user that
runs the site):

```
CRON_TZ=Asia/Dubai
0 7 * * * cd /path/to/space_smith && venv/bin/python manage.py daily_generate >> logs/blog_generate.log 2>&1
```

This fills tomorrow's 09:00 slot up to each batch's daily limit. The
**"Generate next day's blogs"** button in the admin runs
`daily_generate --next-free-day` in the background for the first day that
still has room. A lock file (`logs/blog_generate.lock`) prevents two runs at
once. The web user needs write access to `logs/`.

## Daily admin workflow

1. **Once a month:** *Topic batches → Add*, set the daily limit, paste one
   topic per line. Duplicates and pricing topics are reported or failed as
   described above.
2. **Every day:** *Generated blogs*, filter *Status = Draft*, open one, check
   the facts (the AI can still invent rules or names), add a featured image,
   set **Published** or **Scheduled** and save.
3. *Topics* with status **Skipped** are duplicates; **Failed** shows the
   reason. Use *Reset selected topics to pending* after editing a topic.

## Notes

- The site uses `LocMemCache`, so clearing the blog caches on publish only
  clears the worker that handled the save. Other workers catch up within
  30 minutes (`CACHE_TTL`).
- One article costs roughly 8,000–12,000 Groq tokens (more if a rewrite is
  needed). On the free tier that is about 15–20 articles per model per day.
