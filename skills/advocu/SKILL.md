---
name: advocu
description: >-
  Companion playbooks for logging, updating, summarizing, and troubleshooting
  Advocu community activities via advocu-mcp or the advocu CLI, and for filing
  sanitized bug reports, API-drift reports, or feature requests on
  lukwam/advocu. Activate when the user mentions Advocu, GDE activity logging,
  impact or renewal summaries, or issues with advocu / advocu-mcp.
---

# Advocu Companion Skill

Use these playbooks alongside the `advocu-mcp` MCP server (preferred when
connected) or the `advocu` CLI. Never ask the user to paste `ADVOCU_TOKEN` into
chat—if authentication status is uncertain, call `account_status` (or run
`advocu auth status`) first.

In hosts that support MCP Apps (such as Antigravity, Claude, and ChatGPT),
`create_activity_draft` / `update_activity` open the **Draft & Update Review
Card**, `activity_stats` opens the **Activity Stats & History Explorer** (also
available in Antigravity's left sidebar and side pane), and
`prepare_batch_drafts` opens the **Batch Draft Triage Queue**. CLI and non-UI
hosts receive the same structured JSON and text output unchanged.

## 1. Activity Classification & Logging Playbook

### Choose the right activity type (GDE)

| User's contribution | Writable type | Key fields & metrics |
| --- | --- | --- |
| Blog post, article, book, newsletter, podcast, demo, video, or manual OSS contribution | `content-creation` | `contentType`, `activityDate`, `activityUrl`, `metrics.readers` |
| Conference talk, meetup talk, keynote, panel, or webinar | `public-speaking` | `eventFormat`, `country`/`city` (In-Person/Hybrid), `inPersonAttendees` (Hybrid), `activityDate`, `activityUrl`, `metrics.attendees` |
| Hands-on lab, codelab, study jam, or technical workshop | `workshop` | Same event/location rules as `public-speaking`, `metrics.attendees` |
| Office hours, 1:1/group mentoring, startup/hackathon advising | `mentoring` | Same event/location rules as `public-speaking`, `metrics.attendees` |
| Survey, user study, focus group, feedback session/summit with Googlers | `interaction-with-googlers` | `format`, `interactionType`, `additionalLinks`, `activityDate`, `metrics.timeSpent` |
| Early access program (EAP) or structured product feedback | `product-feedback-given` | `contentType`, `productDescription` (≤ 500 chars), `activityDate`, `metrics.timeSpent` |
| Impact story (D&I, helping business, social impact, community leading, OSS) | `stories` | `significanceType`, `whyIsSignificant`, `activityUrl`, `metrics.impact` (no `activityDate`) |

- **Read-only auto-synced types (`github-repository`, `youtube-video`):**
  Synced automatically by Advocu; the Personal API rejects drafts and PATCHes
  for both. To log a video or code contribution manually, use
  `content-creation` with `contentType: "Videos"` or `"Code contribution"`.
- **Non-GDE communities (`ADVOCU_COMMUNITY != "gde"`):** Custom activity type
  slugs (for example Docker Captains' `resources` or `amplification`) and tags
  are passed through without GDE schema validation and return an `"unvalidated"`
  warning.

### Step-by-step draft workflow

1. **Check for duplicates first:** Call `find_duplicate_activities` with the
   candidate `title`, `activity_url`, and/or `activity_date` (or inspect
   `advocu://activities/recent` for recent style/entries). Remind the user that
   unsubmitted drafts cannot be read through the Advocu Personal API, so this
   checks submitted activities only.
2. **Verify schema and enums:** Call `activity_schema(activity_type)` (or read
   `advocu://enums` / `advocu://schemas/{activity_type}`). Do not guess enum
   spellings or conditional fields (`country`/`city`/`cityState`/`cityPlaceId`
   apply only to `In-Person` or `Hybrid`; `inPersonAttendees` applies only to
   `Hybrid`).
3. **Pick exact valid GDE tags:** Call `list_tags(scope="draft", query=...)`
   (or read `advocu://tags/draft`). Only use exact strings from the 86-tag draft
   vocabulary for GDE drafts.
4. **Never fabricate facts:** Extract **only** details the user explicitly
   provided. Never invent attendee/reader counts, time spent, dates, countries,
   cities, URLs, or `private`. Omit unknown optional fields or ask concise
   follow-up questions before drafting.
5. **Dry-run and confirm:** Always call
   `create_activity_draft(..., dry_run=true)` first. Show the user the
   validated payload, any possible duplicates, and any `warnings`, and wait for
   explicit confirmation. **Never write to Advocu on your own.**
6. **Create and remind about submission:** After confirmation, call
   `create_activity_draft(..., dry_run=false)`. Always state clearly that the
   entry was created as a **draft** and is **not submitted automatically**—the
   user must review and submit it in the Advocu web portal.

### Batch drafting workflow (`prepare_batch_drafts`)

When the user supplies multiple activities at once (conference notes, quarterly
recaps, or a list of links):

1. Extract up to 25 candidate drafts using only facts the user explicitly
   provided (never fabricate metrics, dates, locations, or URLs). Check
   `activity_schema` and `list_tags(scope="draft")` as needed.
2. Call `prepare_batch_drafts(drafts=[...])` (read-only). It validates every
   item locally and scans up to 500 submitted activities for possible duplicates
   in one bounded pass. Always inspect `duplicates_checked`,
   `duplicate_check_error`, and `duplicates_truncated` so a skipped, failed, or
   capped scan is not mistaken for zero duplicates.
3. In MCP Apps hosts, the **Batch Draft Triage Queue** opens so the user can
   review duplicate badges (flagged possible-duplicate drafts are unchecked by
   default so they require explicit opt-in), edit fields inline, and submit
   selected drafts directly with rate-limit pacing and no automatic retries on
   uncertain network/server errors. In non-UI hosts, summarize the valid items,
   errors, and possible duplicates and wait for explicit confirmation before
   calling `create_activity_draft(..., dry_run=false)` for each approved draft.

## 2. Safe Update (PATCH) Playbook

1. Locate the activity via `list_activities(query=...)` and fetch its full
   record with `get_activity(activity_id)` (or `advocu://activities/{activity_id}`).
2. Confirm the type is writable (refuse `github-repository` and `youtube-video`).
3. Inspect `rich_text_fields`, raw HTML fields, and existing `tags`/`metrics`:
   - **HTML safety:** Sending `description`, `additionalInfo`,
     `whyIsSignificant`, `productDescription`, or `additionalLinks` replaces the
     stored HTML. Preserve existing HTML tags when editing; replacing stored
     HTML with plain text is blocked unless the user explicitly approves
     `allow_html_downgrade=true`.
   - **Tags & metrics replace:** Treat `tags` and `metrics` as replacing
     existing values rather than merging—fetch existing values and send the full
     updated tag list (validated against `list_tags(scope="all")`).
4. Show a clear before/after diff, run `update_activity(..., dry_run=true)` to
   check validation and `warnings`, and apply (`dry_run=false`) only after
   explicit user confirmation.

## 3. Impact & Renewal Reporting Workflow

When preparing quarterly, annual, or GDE renewal summaries:

1. Call `activity_stats(from_date=..., to_date=...)` for totals by type, year,
   tag, and summed reach metrics (`readers`, `attendees`, `timeSpent`, `views`,
   `stars`, `impact`).
2. Call `list_activities(from_date=..., to_date=...)` to inspect individual
   entries. Check `truncated` and `next_page`—if `truncated` is `true`, resume
   with `page=next_page` or narrow the date range before reporting final totals.
3. Present:
   - Headline counts and reach metrics by activity type
   - Top technology/topic tags and notable talks, articles, workshops, mentoring,
     and stories
   - **Data-quality gaps to clean up:** flag submitted entries missing reach
     metrics, missing URLs, empty tags, or unexpected `private`/`archived`
     status so the user can decide whether to patch them.

## 4. Advocu API Quirks & Troubleshooting

| Symptom / Quirk | Upstream API vs. `advocu` | What to do |
| --- | --- | --- |
| Cannot list, edit, submit, or delete unsubmitted drafts | Upstream Advocu API constraint | Drafts can only be created via API; manage them in the Advocu web portal. |
| `github-repository` / `youtube-video` refused on create/PATCH | Upstream Advocu API constraint | Auto-synced and read-only; log manual videos/code under `content-creation`. |
| `get_activity` scans multiple pages | Upstream Advocu API constraint | Advocu has no `GET /activities/{id}` endpoint; pass `from_date`/`to_date` when known to save requests. |
| `city` doesn't auto-link to Google Places in web UI | Upstream Advocu web UI behavior | Drafts accept plain `city` text, but users may still select the Google Places match when submitting in Advocu. |
| Description rejected for length even under 2,000 plain chars | Upstream Advocu validation | Rich-text limits (2,000 chars; 500 for `productDescription`) count **rendered HTML markup**, not just plain text. |
| Trailing spaces on `"Cloud - BigQuery "` / `"Cloud - Conversational Data Analytics "` | Upstream Advocu tag quirk | `advocu` normalizes trimmed input automatically; keep exact strings from `list_tags`. |
| HTTP `429` rate limit | Upstream Advocu limit (30 req/min/IP) | Stop calling Advocu for the rest of this turn and wait ~1 minute. Keep `--max-instances=1` on Cloud Run. |
| `401 Unauthorized` on Advocu API | Config / expired token | Run `account_status` / `advocu auth status`, then `advocu auth login` (or rotate `advocu-token` in Secret Manager). |
| HTML downgrade error on PATCH | Intentional `advocu` safety guard | Preserve HTML markup from `get_activity`, or pass `allow_html_downgrade=true` if the user intentionally wants plain text. |
| Remote OAuth `redirect_uri_mismatch` or `421` wrong `Host` | Remote server config | Check `ADVOCU_MCP_BASE_URL` matches the public URL and `<base>/oauth/google/callback` is registered in Google Cloud Console. |

## 5. Reporting Bugs, API Drift & Feature Requests (`lukwam/advocu`)

### Step 1: Classify the issue first

- **Upstream Advocu API constraint** (from Section 4 above): explain the
  limitation to the user—do **not** file a bug on `lukwam/advocu`.
- **Advocu API / Tag Drift** (Advocu added/renamed a GDE tag, enum, field, or
  validation rule): file with label `api-drift` (template `api_drift.yml`).
- **Bug in `advocu`** (library, CLI, or `advocu-mcp` crash, bad schema, wrong
  validation): file with label `bug` (template `bug_report.yml`).
- **Feature request**: file with label `enhancement` (template
  `feature_request.yml`).

### Step 2: Mandatory privacy & redaction checklist

Before drafting or submitting any issue:

- **NEVER** include `ADVOCU_TOKEN`, `Authorization` headers, OAuth cookies,
  JWTs, `ADVOCU_MCP_SIGNING_KEY`, or Google OAuth client secrets.
- **Confirm explicitly with the user** before sharing titles, descriptions,
  URLs, or metrics from any **private** (or sensitive) activity—replace real
  content with short placeholders whenever possible.
- **Show the full drafted title and body** to the user and get explicit
  confirmation before creating the issue.

### Step 3: Include useful diagnostic context

- `advocu --version` (or `/health` version) and Python version
- Component & transport (`library`, `cli`, `mcp stdio`, or `mcp streamable-http`)
- Activity type and community slug (`gde` or custom)
- HTTP status code, redacted error message, and sanitized payload shape

### Step 4: File the issue

If the GitHub CLI (`gh`) is installed and authenticated:

```bash
gh issue create --repo lukwam/advocu \
  --label "<bug|api-drift|enhancement>" \
  --title "<concise title>" \
  --body "<sanitized body>"
```

If `gh` is unavailable, give the user a clickable pre-filled URL (URL-encoding
`title` and a concise `body`):

```text
https://github.com/lukwam/advocu/issues/new?template=bug_report.yml&title=...&body=...
```

Use `template=api_drift.yml` for API/tag drift and `template=feature_request.yml`
for feature requests.
