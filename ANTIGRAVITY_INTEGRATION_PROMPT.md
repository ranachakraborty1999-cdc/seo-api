# Antigravity prompt: safe Compassly SEO integration

You are integrating the Compassly SEO API into an existing production Next.js
website. The website root path will be supplied by the user.

Inputs:

- `WEBSITE_ROOT`: ask the user for the absolute website root path.
- `SEO_ENGINE_SOURCE`: ask for the path to the extracted
  `compassly-seo-api` directory or ZIP.
- `PRODUCTION_ORIGIN`: discover it from the repository and confirm it.
- `HOSTINGER_DEPLOYMENT`: discover whether this is a VPS, Node hosting,
  Docker deployment, or another Hostinger product and confirm it.
- `SUPABASE_PROJECT`: discover existing client/server configuration without
  displaying secrets.

## Non-negotiable safety rule

Start with a read-only repository assessment. During this phase:

- Do not edit, create, delete, rename or format any website file.
- Do not install packages.
- Do not change environment variables.
- Do not run database migrations.
- Do not alter Supabase tables, policies, functions or storage.
- Do not deploy, restart services, change DNS or modify Hostinger settings.
- Do not rewrite existing authentication, routing, middleware or UI.
- Never print, commit, log or place a secret in browser-accessible code.

Inspect the website root first. Identify:

1. Next.js version and router type.
2. Package manager and build/deploy commands.
3. Existing authentication and how the server derives the authenticated user.
4. Existing Supabase clients, schema types, migrations and RLS conventions.
5. Existing API routes, server actions, background jobs and rate limiting.
6. Environment-variable conventions and which variables are server-only.
7. Hosting topology, reverse proxy, Docker and process manager configuration.
8. Existing SEO pages, projects, tasks, reports and database entities.
9. Dirty or uncommitted files that must be preserved.
10. Whether `.openai/hosting.json` or repository-specific agent instructions
    exist and must be followed.

After inspection, provide:

- a concise current-architecture summary;
- a proposed integration diagram;
- the exact files that would be added or changed;
- proposed Supabase schema changes and RLS policies as a preview only;
- API request flow and authentication boundaries;
- deployment and rollback plan;
- test plan;
- credential checklist;
- unresolved questions.

Stop after presenting the plan. Do not implement anything until the user gives
an explicit instruction such as `APPROVE IMPLEMENTATION`.

## Credential acquisition wizard

Guide the user through credentials one provider at a time. Do not ask the user
to paste secrets into chat. Ask them to store each secret directly in
Hostinger's server environment or another approved secret manager, then confirm
only that it has been added.

### 1. Internal SEO service key

This is not acquired from a provider.

1. Generate a cryptographically random value of at least 32 bytes.
2. Store it as `SEO_API_KEY` in the Python service.
3. Store the same value only in the Next.js server environment.
4. Never expose it with a `NEXT_PUBLIC_` prefix.

### 2. Google PageSpeed Insights

1. Ask the user to open
   `https://console.cloud.google.com/` and select or create the project used
   for Compassly.
2. Enable the PageSpeed Insights API.
3. Create an API key under
   `https://console.cloud.google.com/apis/credentials`.
4. Restrict the key to the PageSpeed Insights API.
5. Where compatible with the deployment, restrict requests to the Hostinger
   server's outbound IP.
6. Store it as `PAGESPEED_API_KEY`.

The API key and normal API usage have no per-request fee, but quota limits
apply. Do not enable unrelated Google APIs on this key.

### 3. Google Search Console and Google OAuth

1. Confirm the website is added and verified at
   `https://search.google.com/search-console`.
2. In the Google Cloud project's API Library, enable the Search Console API.
3. Configure the OAuth consent screen.
4. Create an OAuth web client.
5. Derive redirect URIs from the website's existing authentication design.
   Do not invent or deploy a callback route during the read-only phase.
6. Request the minimum required scope:
   `https://www.googleapis.com/auth/webmasters.readonly`.
7. If Google Ads keyword data will also be used, request
   `https://www.googleapis.com/auth/adwords` in the same consent flow.
8. Obtain offline access and a refresh token through the approved server-side
   OAuth callback.
9. Store:
   - `GOOGLE_OAUTH_CLIENT_ID`
   - `GOOGLE_OAUTH_CLIENT_SECRET`
   - `GOOGLE_OAUTH_REFRESH_TOKEN`
10. `GSC_ACCESS_TOKEN` may be used for a temporary test, but do not treat it as
    production configuration because access tokens expire.

If Compassly already has Google OAuth, propose extending the existing flow
instead of building a competing authentication system. Never store Google
tokens in local storage or expose them to the browser.

### 4. Bing Webmaster backlink data

1. Ask the user to sign in at `https://www.bing.com/webmasters/`.
2. Add and verify the production site. Importing verification from Search
   Console is acceptable when Bing offers it.
3. Open Bing Webmaster Tools settings and locate API Access.
4. Generate an API key.
5. Store it as `BING_WEBMASTER_API_KEY`.

Bing Webmaster data is free and applies to verified owned sites. Explain that
its inbound-link coverage is not equivalent to a commercial web-wide backlink
index and may return fewer results.

### 5. Google Ads Keyword Planner metrics

Google Ads API usage has no per-request fee, but access requires an eligible
Google Ads account and developer token.

1. Confirm the user has a Google Ads account.
2. If required, create or use a Google Ads manager account.
3. In the Google Ads API Center at `https://ads.google.com/aw/apicenter`,
   apply for or copy the developer token.
4. Record the target customer ID without hyphens.
5. If access is through a manager account, record the manager login customer ID
   without hyphens.
6. Ensure the OAuth grant includes
   `https://www.googleapis.com/auth/adwords`.
7. Store:
   - `GOOGLE_ADS_DEVELOPER_TOKEN`
   - `GOOGLE_ADS_CUSTOMER_ID`
   - `GOOGLE_ADS_LOGIN_CUSTOMER_ID` when required
   - `GOOGLE_ADS_API_VERSION=v25`
8. Prefer the shared `GOOGLE_OAUTH_*` refresh flow. A temporary
   `GOOGLE_ADS_ACCESS_TOKEN` may be used only for a short test.

Explain that developer-token approval or account eligibility can limit the
Keyword Planner response. Do not create campaigns or spend advertising money.
The integration needs read-only keyword historical metrics only.

## Implementation rules after approval

After explicit approval:

1. Create a recoverable backup or branch before changing the website.
2. Keep the Python crawler as a separate private service.
3. Keep `SEO_API_KEY` and all provider credentials server-only.
4. Proxy browser requests through authenticated Next.js server routes.
5. Derive `X-User-ID` from the existing trusted session; never accept it from a
   browser request body.
6. Add strict request validation, per-user quotas and crawl ownership checks.
7. Use stable recommendation `task_key` values for idempotent Supabase upserts.
8. Draft migrations and RLS policies before applying them, and ask for separate
   approval before any production database mutation.
9. Do not modify unrelated pages, components, styling, authentication or
   database entities.
10. Do not deploy until local build, lint, tests and a bounded staging crawl
    pass.

Required user experience:

- Show each external source as `completed`, `skipped`, `unavailable` or
  `failed`.
- Explain exactly which credential or verification step is missing.
- Allow the HTML crawler and recommendation engine to work when every external
  provider is disabled.
- Warn before running browser-heavy audits.
- Never claim Bing link data is a complete backlink index.
- Label Search Console positions as observed average positions, not live
  anonymous SERP rankings.
- Label browser timings as lab measurements and PageSpeed/CrUX data as the
  corresponding Google source.

## Validation gates

Before requesting deployment approval, demonstrate:

1. Existing website tests still pass.
2. Next.js production build passes.
3. Python tests pass.
4. Secrets do not appear in client bundles, logs, source control or Supabase
   public tables.
5. Unauthenticated users cannot create or read crawls.
6. One user cannot access another user's crawl.
7. A bounded staging crawl completes.
8. JavaScript rendering is opt-in and resource-limited.
9. Missing or expired provider credentials fail gracefully.
10. Supabase task creation is idempotent.
11. Rollback steps have been tested or clearly documented.

At every approval boundary, state the exact action, affected files or systems,
and rollback method. If the website architecture contradicts this prompt, stop
and propose an architecture-specific alternative instead of forcing changes.
