import "server-only";

const SEO_API_URL = process.env.SEO_API_URL!;
const SEO_API_KEY = process.env.SEO_API_KEY!;

export type CreateCrawlInput = {
  url: string;
  max_pages?: number;
  max_depth?: number;
  concurrency?: number;
  respect_robots_txt?: boolean;
  include_subdomains?: boolean;
  discover_sitemap?: boolean;
  render_javascript?: boolean;
  run_pagespeed?: boolean;
  collect_search_console?: boolean;
  collect_backlinks?: boolean;
  collect_keyword_metrics?: boolean;
  collect_rankings?: boolean;
  target_keywords?: string[];
  search_console_site_url?: string;
  location_code?: number;
  google_ads_language_constant?: number;
};

export type EnrichmentInput = {
  run_pagespeed?: boolean;
  collect_search_console?: boolean;
  collect_backlinks?: boolean;
  collect_keyword_metrics?: boolean;
  collect_rankings?: boolean;
  target_keywords?: string[];
  search_console_site_url?: string;
  location_code?: number;
  google_ads_language_constant?: number;
  pagespeed_strategies?: Array<"mobile" | "desktop">;
};

async function seoRequest<T>(
  path: string,
  userId: string,
  init?: RequestInit,
): Promise<T> {
  const response = await fetch(`${SEO_API_URL}${path}`, {
    ...init,
    cache: "no-store",
    headers: {
      Authorization: `Bearer ${SEO_API_KEY}`,
      "Content-Type": "application/json",
      "X-User-ID": userId,
      ...init?.headers,
    },
  });

  if (!response.ok) {
    const message = await response.text();
    throw new Error(`SEO API ${response.status}: ${message}`);
  }
  return response.json() as Promise<T>;
}

export function createCrawl(
  projectId: string,
  userId: string,
  input: CreateCrawlInput,
) {
  return seoRequest(`/api/v1/projects/${projectId}/crawls`, userId, {
    method: "POST",
    body: JSON.stringify(input),
  });
}

export function getCrawl(crawlId: string, userId: string) {
  return seoRequest(`/api/v1/crawls/${crawlId}`, userId);
}

export function getCrawlSummary(crawlId: string, userId: string) {
  return seoRequest(`/api/v1/crawls/${crawlId}/summary`, userId);
}

export function getCrawlIssues(crawlId: string, userId: string) {
  return seoRequest(`/api/v1/crawls/${crawlId}/issues`, userId);
}

export function getCrawlAnalysis(crawlId: string, userId: string) {
  return seoRequest(`/api/v1/crawls/${crawlId}/analysis`, userId);
}

export function getCrawlRecommendations(crawlId: string, userId: string) {
  return seoRequest(`/api/v1/crawls/${crawlId}/recommendations`, userId);
}

export function getTaskProposals(crawlId: string, userId: string) {
  return seoRequest(`/api/v1/crawls/${crawlId}/task-proposals`, userId);
}

export function runCrawlEnrichment(
  crawlId: string,
  userId: string,
  input: EnrichmentInput,
) {
  return seoRequest(`/api/v1/crawls/${crawlId}/enrichment`, userId, {
    method: "POST",
    body: JSON.stringify(input),
  });
}

export function getCrawlEnrichment(crawlId: string, userId: string) {
  return seoRequest(`/api/v1/crawls/${crawlId}/enrichment`, userId);
}

export function getCompleteCrawlReport(crawlId: string, userId: string) {
  return seoRequest(`/api/v1/crawls/${crawlId}/complete-report`, userId);
}
