# Compassly SEO API

A web-native Python SEO crawler for the Compassly Next.js application. It does
not import or copy RustySEO code.

## Included

- FastAPI endpoints for crawl creation, status, cancellation, pages, issues,
  summaries, prioritized recommendations, task proposals and CSV reports
- Asynchronous, bounded same-site crawling
- Sitemap discovery and `robots.txt` support
- Redirect handling with destination validation
- SSRF protection for private, loopback, link-local and metadata addresses
- Tracking-parameter and common crawl-trap normalization
- Canonical-page deduplication and HTTP/HTTPS canonical diagnostics
- Persistent SQLite crawl history
- Server-Sent Events for live crawl progress
- Technical and on-page checks for status codes, titles, descriptions,
  headings, canonicals, indexability, mobile viewport, language, thin content,
  image alt attributes, insecure references, structured data, response time
  and HTML size
- Optional Playwright/Chromium rendering for JavaScript-driven pages, including
  browser-observed TTFB, FCP, LCP, CLS, DOM-ready and load timings
- Correctly separated active mixed content, insecure form actions and ordinary
  HTTP hyperlinks
- Google PageSpeed Insights/Lighthouse audits for mobile and desktop, including
  performance, accessibility, best-practices and SEO scores
- Google Search Console query/page performance import
- Bing Webmaster verified-site inbound-link counts and representative links
- Google Ads Keyword Planner search volume, competition and bid-range metrics
- Google Search Console observed rankings for supplied target keywords
- Automatic deterministic analysis that groups repeated issues into actionable
  fixes, ranks them by priority, estimates score gains and identifies quick wins
- Stable task keys so Compassly can sync recommendations into Supabase without
  creating duplicate tasks after a re-fetch
- Container configuration for a single Hostinger VPS
- A server-only Next.js client example

## Local setup

Python 3.12 or newer is required.

```bash
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"
copy .env.example .env
.venv/Scripts/uvicorn app.main:app --reload
```

On Linux/macOS, use `.venv/bin/...` instead of `.venv/Scripts/...`.

Open `http://localhost:8000/docs` for the generated API documentation.

## Create a crawl

The API key must stay on the Compassly server. Never put it in a browser bundle.
Compassly should derive `X-User-ID` from its authenticated server session.

```bash
curl -X POST http://localhost:8000/api/v1/projects/project-123/crawls \
  -H "Authorization: Bearer development-only-change-me" \
  -H "X-User-ID: user-123" \
  -H "Content-Type: application/json" \
  -d '{"url":"https://example.com","max_pages":25,"max_depth":3}'
```

The response contains a crawl ID. Use it with:

```text
GET    /api/v1/crawls/{crawl_id}
DELETE /api/v1/crawls/{crawl_id}
GET    /api/v1/crawls/{crawl_id}/events
GET    /api/v1/crawls/{crawl_id}/pages
GET    /api/v1/crawls/{crawl_id}/issues
GET    /api/v1/crawls/{crawl_id}/summary
GET    /api/v1/crawls/{crawl_id}/analysis
GET    /api/v1/crawls/{crawl_id}/recommendations
GET    /api/v1/crawls/{crawl_id}/task-proposals
GET    /api/v1/crawls/{crawl_id}/enrichment
POST   /api/v1/crawls/{crawl_id}/enrichment
GET    /api/v1/crawls/{crawl_id}/complete-report
GET    /api/v1/crawls/{crawl_id}/report.csv
```

## Full multi-source crawl

All expensive or credentialed providers are opt-in. A crawl can request every
available source in one operation:

```json
{
  "url": "https://example.com",
  "max_pages": 100,
  "max_depth": 5,
  "render_javascript": true,
  "run_pagespeed": true,
  "collect_search_console": true,
  "search_console_site_url": "sc-domain:example.com",
  "collect_backlinks": true,
  "collect_keyword_metrics": true,
  "collect_rankings": true,
  "target_keywords": ["example product", "example service"],
  "location_code": 2840,
  "google_ads_language_constant": 1000
}
```

`render_javascript` uses Chromium and records lab observations for each rendered
page. PageSpeed provides Lighthouse lab results and, when Google has enough
samples, Chrome UX field data including metrics such as LCP, CLS and INP.

PageSpeed can run without a key at a lower quota. Search Console requires a
Google OAuth token with `webmasters.readonly` access to a property the user can
access. Compassly must refresh that token through its own OAuth connection.
Observed rankings come from Search Console average-position data. Keyword
metrics come from Google Ads Keyword Planner, which has no per-request fee but
requires an eligible Ads account, OAuth access and a developer token. Backlink
data comes from Bing Webmaster Tools for a verified owned site. Bing is useful
as a free source but is not equivalent to a commercial web-wide backlink index.

You can also enrich an existing completed crawl by posting the same provider
options to `/enrichment`. Missing credentials are returned as `unavailable`
source statuses; they do not destroy or invalidate the HTML crawl.

No paid SEO data provider is included. The optional sources are Google
PageSpeed, Google Search Console, Google Ads Keyword Planner and Bing Webmaster
Tools. They do not charge per request, although account eligibility, provider
quotas and verified-site ownership requirements apply.

## Credential setup and safe website integration

Use `ANTIGRAVITY_INTEGRATION_PROMPT.md` with the website integration agent. It
requires a read-only website assessment before any change and walks the user
through obtaining each credential without pasting secrets into chat or exposing
them to the browser.

Production Google access should use:

```text
GOOGLE_OAUTH_CLIENT_ID=
GOOGLE_OAUTH_CLIENT_SECRET=
GOOGLE_OAUTH_REFRESH_TOKEN=
```

The refresh grant must include `webmasters.readonly` for Search Console and
`adwords` when Keyword Planner metrics are enabled. Temporary access-token
variables remain available for short tests, but they expire and should not be
the production design.

## Recommendation and task layer

Every completed crawl automatically receives a persisted analysis. The
`analysis` endpoint returns the current and projected SEO scores, an executive
summary, severity and category totals, quick wins, and the full prioritized
recommendation list.

Each recommendation includes:

- priority, severity, impact, effort and confidence;
- affected-page counts and representative evidence URLs;
- a plain-language explanation, implementation steps and verification steps;
- an estimated score gain and a quick-win flag;
- a stable `task_key` suitable for an idempotent Supabase upsert.

`recommendations` returns only the ranked action list. `task-proposals` returns
the same actions in a task-oriented response for Compassly's agentic workflow.
These endpoints propose work but do not edit the audited website or write to
Supabase themselves.

## Next.js integration

`examples/compassly-client.ts` is intended to run only in Route Handlers,
Server Actions or server components. It includes helpers for all three analysis
endpoints. Add these to the Next.js environment:

```text
SEO_API_URL=http://127.0.0.1:8000
SEO_API_KEY=the-same-secret-used-by-the-python-service
```

Do not call the Python service directly from the browser. Proxy requests through
authenticated Compassly server routes so a visitor cannot forge `X-User-ID`.

## Hostinger VPS deployment

1. Install Docker on the VPS.
2. Copy this directory to the server.
3. Copy `.env.example` to `.env` and set a long random `SEO_API_KEY`.
4. Set `CORS_ORIGINS` to the Compassly production origin.
5. Start the service with `docker compose up -d --build`.
6. Reverse-proxy `/seo-api/` or a private API subdomain to
   `http://127.0.0.1:8000`.
7. Keep port 8000 bound to localhost as shown in `compose.yaml`.

Chromium is included in the container image. Because browser rendering and
provider calls consume substantially more resources and may incur API charges,
enforce plan quotas before exposing their flags to users.

## Production boundaries

This is a single-VPS MVP. The queue is in-process, so a deployment marks active
crawls as failed and users can retry them. Before running multiple API replicas:

- move crawl jobs to Celery/Redis or another durable queue;
- migrate SQLite to PostgreSQL;
- run dedicated crawl workers separately from the API;
- add per-plan quotas and request rate limiting;
- add URL ownership verification if users should crawl only their own domains;
- add object storage for large reports;
- split Playwright into isolated browser workers at larger scale;
- add OAuth token encryption and automatic refresh;
- add per-provider spend limits and daily keyword/ranking quotas.
