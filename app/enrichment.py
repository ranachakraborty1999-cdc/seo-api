from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Any, Awaitable, Callable
from urllib.parse import quote

import httpx

from .config import Settings
from .models import (
    CrawlRecord,
    DataSourceResult,
    EnrichmentReport,
    EnrichmentRequest,
    utc_now,
)
from .ai_readiness import score_site
from .models import PageResult


class ExternalAuditService:
    """Collect optional data from no-usage-fee Google and Bing APIs."""

    def __init__(self, settings: Settings):
        self.settings = settings

    @staticmethod
    def _result(
        source: str,
        status: str,
        *,
        data: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> DataSourceResult:
        return DataSourceResult(
            source=source,
            status=status,
            collected_at=utc_now(),
            data=data or {},
            error=error,
        )

    async def _safe_collect(
        self,
        source: str,
        enabled: bool,
        collector: Callable[[], Awaitable[dict[str, Any]]],
        unavailable_reason: str | None = None,
    ) -> DataSourceResult:
        if not enabled:
            return self._result(source, "skipped")
        if unavailable_reason:
            return self._result(source, "unavailable", error=unavailable_reason)
        try:
            return self._result(source, "completed", data=await collector())
        except Exception as exc:
            return self._result(source, "failed", error=str(exc)[:1000])

    async def collect(
        self, crawl: CrawlRecord, request: EnrichmentRequest, pages: list[PageResult] | None = None
    ) -> EnrichmentReport:
        keywords = request.target_keywords
        has_google_refresh = all(
            (
                self.settings.google_oauth_client_id,
                self.settings.google_oauth_client_secret,
                self.settings.google_oauth_refresh_token,
            )
        )
        has_gsc = bool(
            self.settings.gsc_access_token or has_google_refresh
        )
        has_google_ads = all(
            (
                self.settings.google_ads_developer_token,
                self.settings.google_ads_customer_id,
            )
        ) and bool(
            self.settings.google_ads_access_token or has_google_refresh
        )
        gsc_site_url = request.search_console_site_url or crawl.url
        pagespeed, search_console, backlinks, keyword_metrics, rankings = (
            await asyncio.gather(
                self._safe_collect(
                    "google_pagespeed_insights",
                    request.run_pagespeed,
                    lambda: self._pagespeed(
                        crawl.url, request.pagespeed_strategies
                    ),
                ),
                self._safe_collect(
                    "google_search_console",
                    request.collect_search_console,
                    lambda: self._search_console(gsc_site_url),
                    (
                        None
                        if has_gsc
                        else (
                            "Configure GSC_ACCESS_TOKEN or the "
                            "GOOGLE_OAUTH_* refresh credentials"
                        )
                    ),
                ),
                self._safe_collect(
                    "bing_webmaster_backlinks",
                    request.collect_backlinks,
                    lambda: self._bing_backlinks(crawl.url),
                    (
                        None
                        if self.settings.bing_webmaster_api_key
                        else "BING_WEBMASTER_API_KEY is not configured"
                    ),
                ),
                self._safe_collect(
                    "google_ads_keyword_planner",
                    request.collect_keyword_metrics and bool(keywords),
                    lambda: self._google_ads_keyword_metrics(
                        keywords,
                        request.location_code,
                        request.google_ads_language_constant,
                    ),
                    (
                        None
                        if has_google_ads
                        else (
                            "GOOGLE_ADS_ACCESS_TOKEN, "
                            "GOOGLE_ADS_DEVELOPER_TOKEN and "
                            "GOOGLE_ADS_CUSTOMER_ID are required"
                        )
                    ),
                ),
                self._safe_collect(
                    "google_search_console_rankings",
                    request.collect_rankings,
                    lambda: self._search_console_rankings(
                        gsc_site_url, keywords
                    ),
                    (
                        None
                        if has_gsc
                        else (
                            "Configure GSC_ACCESS_TOKEN or the "
                            "GOOGLE_OAUTH_* refresh credentials"
                        )
                    ),
                ),
            )
        )
        if request.collect_keyword_metrics and not keywords:
            keyword_metrics = self._result(
                "google_ads_keyword_planner",
                "unavailable",
                error="target_keywords is required",
            )
        ai_readiness = (
            await self._safe_collect(
                "compassly_ai_readiness_v1", True,
                lambda: score_site(crawl.url, pages or []),
            )
            if pages
            else self._result("compassly_ai_readiness_v1", "skipped")
        )
        return EnrichmentReport(
            crawl_id=crawl.id,
            generated_at=utc_now(),
            pagespeed=pagespeed,
            search_console=search_console,
            backlinks=backlinks,
            keyword_metrics=keyword_metrics,
            rankings=rankings,
            ai_readiness=ai_readiness,
        )

    async def _pagespeed(
        self, target_url: str, strategies: list[str]
    ) -> dict[str, Any]:
        endpoint = (
            "https://pagespeedonline.googleapis.com/pagespeedonline/v5/"
            "runPagespeed"
        )
        reports: dict[str, Any] = {}
        async with httpx.AsyncClient(
            timeout=self.settings.external_api_timeout_seconds
        ) as client:
            for strategy in strategies:
                params: list[tuple[str, str]] = [
                    ("url", target_url),
                    ("strategy", strategy),
                    ("category", "performance"),
                    ("category", "accessibility"),
                    ("category", "best-practices"),
                    ("category", "seo"),
                ]
                if self.settings.pagespeed_api_key:
                    params.append(("key", self.settings.pagespeed_api_key))
                response = await client.get(endpoint, params=params)
                response.raise_for_status()
                payload = response.json()
                lighthouse = payload.get("lighthouseResult") or {}
                audits = lighthouse.get("audits") or {}
                categories = lighthouse.get("categories") or {}
                loading = payload.get("loadingExperience") or {}
                field_metrics = {
                    key: {
                        "percentile": value.get("percentile"),
                        "category": value.get("category"),
                    }
                    for key, value in (loading.get("metrics") or {}).items()
                }
                lab_ids = {
                    "first-contentful-paint": "fcp",
                    "largest-contentful-paint": "lcp",
                    "total-blocking-time": "tbt",
                    "cumulative-layout-shift": "cls",
                    "speed-index": "speed_index",
                    "server-response-time": "server_response_time",
                }
                lab_metrics = {}
                for audit_id, name in lab_ids.items():
                    audit = audits.get(audit_id) or {}
                    lab_metrics[name] = {
                        "numeric_value": audit.get("numericValue"),
                        "numeric_unit": audit.get("numericUnit"),
                        "display_value": audit.get("displayValue"),
                        "score": audit.get("score"),
                    }
                opportunities = []
                for audit_id, audit in audits.items():
                    details = audit.get("details") or {}
                    if (
                        details.get("type") == "opportunity"
                        and audit.get("score") is not None
                        and audit.get("score") < 0.9
                    ):
                        opportunities.append(
                            {
                                "id": audit_id,
                                "title": audit.get("title"),
                                "score": audit.get("score"),
                                "display_value": audit.get("displayValue"),
                                "savings_ms": details.get("overallSavingsMs"),
                                "savings_bytes": details.get(
                                    "overallSavingsBytes"
                                ),
                            }
                        )
                reports[strategy] = {
                    "final_url": payload.get("id") or target_url,
                    "lighthouse_version": lighthouse.get("lighthouseVersion"),
                    "scores": {
                        key: (
                            round(float(value.get("score")) * 100)
                            if value.get("score") is not None
                            else None
                        )
                        for key, value in categories.items()
                    },
                    "lab_metrics": lab_metrics,
                    "field_metrics": field_metrics,
                    "field_overall_category": loading.get("overall_category"),
                    "opportunities": sorted(
                        opportunities,
                        key=lambda item: item.get("savings_ms") or 0,
                        reverse=True,
                    )[:25],
                }
        return {"strategies": reports}

    async def _gsc_query(
        self,
        site_url: str,
        *,
        dimensions: list[str],
        row_limit: int = 5000,
    ) -> dict[str, Any]:
        end_date = date.today() - timedelta(days=3)
        start_date = end_date - timedelta(days=27)
        encoded_site = quote(site_url, safe="")
        endpoint = (
            "https://www.googleapis.com/webmasters/v3/sites/"
            f"{encoded_site}/searchAnalytics/query"
        )
        body = {
            "startDate": start_date.isoformat(),
            "endDate": end_date.isoformat(),
            "dimensions": dimensions,
            "type": "web",
            "rowLimit": row_limit,
            "dataState": "final",
        }
        access_token = await self._google_access_token(
            self.settings.gsc_access_token
        )
        async with httpx.AsyncClient(
            timeout=self.settings.external_api_timeout_seconds
        ) as client:
            response = await client.post(
                endpoint,
                headers={
                    "Authorization": f"Bearer {access_token}"
                },
                json=body,
            )
            response.raise_for_status()
            payload = response.json()
        payload["_period"] = {
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
        }
        return payload

    async def _search_console(self, site_url: str) -> dict[str, Any]:
        payload = await self._gsc_query(
            site_url, dimensions=["query", "page"]
        )
        rows = []
        for row in payload.get("rows", []):
            keys = list(row.get("keys") or [])
            rows.append(
                {
                    "query": keys[0] if len(keys) > 0 else None,
                    "page": keys[1] if len(keys) > 1 else None,
                    "clicks": row.get("clicks", 0),
                    "impressions": row.get("impressions", 0),
                    "ctr": row.get("ctr", 0),
                    "position": row.get("position", 0),
                }
            )
        return {
            "site_url": site_url,
            **payload["_period"],
            "totals": {
                "clicks": round(sum(row["clicks"] for row in rows), 2),
                "impressions": round(
                    sum(row["impressions"] for row in rows), 2
                ),
            },
            "rows": rows,
            "response_aggregation_type": payload.get(
                "responseAggregationType"
            ),
        }

    async def _search_console_rankings(
        self, site_url: str, keywords: list[str]
    ) -> dict[str, Any]:
        payload = await self._gsc_query(
            site_url, dimensions=["query", "page"]
        )
        filters = {keyword.casefold() for keyword in keywords}
        rows = []
        for row in payload.get("rows", []):
            keys = list(row.get("keys") or [])
            query = keys[0] if keys else ""
            if filters and query.casefold() not in filters:
                continue
            rows.append(
                {
                    "query": query,
                    "page": keys[1] if len(keys) > 1 else None,
                    "average_position": row.get("position"),
                    "clicks": row.get("clicks", 0),
                    "impressions": row.get("impressions", 0),
                    "ctr": row.get("ctr", 0),
                }
            )
        rows.sort(
            key=lambda item: (
                -(item["impressions"] or 0),
                item["average_position"] or 999,
            )
        )
        return {
            "source_note": (
                "Observed Google Search Console average positions; "
                "these are not synthetic live SERP checks."
            ),
            "site_url": site_url,
            **payload["_period"],
            "requested_keywords": keywords,
            "rankings": rows,
        }

    async def _bing_get(
        self, method: str, **params: Any
    ) -> dict[str, Any]:
        endpoint = (
            f"https://ssl.bing.com/webmaster/api.svc/json/{method}"
        )
        request_params = {
            "apikey": self.settings.bing_webmaster_api_key,
            **params,
        }
        async with httpx.AsyncClient(
            timeout=self.settings.external_api_timeout_seconds
        ) as client:
            response = await client.get(endpoint, params=request_params)
            response.raise_for_status()
            payload = response.json()
        return payload.get("d") or {}

    async def _bing_backlinks(self, site_url: str) -> dict[str, Any]:
        page_number = 0
        target_pages: list[dict[str, Any]] = []
        total_pages = 1
        while page_number < min(total_pages, 10):
            page = await self._bing_get(
                "GetLinkCounts", siteUrl=site_url, page=page_number
            )
            target_pages.extend(page.get("Links") or [])
            total_pages = int(page.get("TotalPages") or 0)
            page_number += 1
        target_pages.sort(
            key=lambda item: int(item.get("Count") or 0), reverse=True
        )

        async def inbound_for(target: dict[str, Any]) -> dict[str, Any]:
            target_url = target.get("Url")
            details = await self._bing_get(
                "GetUrlLinks",
                siteUrl=site_url,
                link=target_url,
                page=0,
            )
            return {
                "target_url": target_url,
                "reported_link_count": target.get("Count", 0),
                "total_result_pages": details.get("TotalPages", 0),
                "inbound_links": [
                    {
                        "source_url": item.get("Url"),
                        "anchor_text": item.get("AnchorText"),
                    }
                    for item in (details.get("Details") or [])
                ],
            }

        details = await asyncio.gather(
            *(inbound_for(target) for target in target_pages[:20])
        )
        return {
            "source_note": (
                "Bing Webmaster data covers a verified owned site and is not "
                "a web-wide commercial backlink index."
            ),
            "site_url": site_url,
            "target_pages_returned": len(target_pages),
            "target_pages": target_pages,
            "link_details": details,
        }

    async def _google_ads_keyword_metrics(
        self,
        keywords: list[str],
        location_code: int,
        language_constant: int,
    ) -> dict[str, Any]:
        customer_id = (self.settings.google_ads_customer_id or "").replace(
            "-", ""
        )
        api_version = self.settings.google_ads_api_version
        endpoint = (
            f"https://googleads.googleapis.com/{api_version}/customers/"
            f"{customer_id}:generateKeywordHistoricalMetrics"
        )
        access_token = await self._google_access_token(
            self.settings.google_ads_access_token
        )
        headers = {
            "Authorization": (
                f"Bearer {access_token}"
            ),
            "developer-token": (
                self.settings.google_ads_developer_token or ""
            ),
        }
        if self.settings.google_ads_login_customer_id:
            headers["login-customer-id"] = (
                self.settings.google_ads_login_customer_id.replace("-", "")
            )
        body = {
            "keywords": keywords,
            "geoTargetConstants": [
                f"geoTargetConstants/{location_code}"
            ],
            "keywordPlanNetwork": "GOOGLE_SEARCH",
            "language": f"languageConstants/{language_constant}",
        }
        async with httpx.AsyncClient(
            timeout=self.settings.external_api_timeout_seconds
        ) as client:
            response = await client.post(
                endpoint, headers=headers, json=body
            )
            response.raise_for_status()
            payload = response.json()
        metrics = []
        for result in payload.get("results") or []:
            item = result.get("keywordMetrics") or {}
            metrics.append(
                {
                    "keyword": result.get("text"),
                    "close_variants": result.get("closeVariants") or [],
                    "average_monthly_searches": item.get(
                        "avgMonthlySearches"
                    ),
                    "competition": item.get("competition"),
                    "competition_index": item.get("competitionIndex"),
                    "low_top_of_page_bid_micros": item.get(
                        "lowTopOfPageBidMicros"
                    ),
                    "high_top_of_page_bid_micros": item.get(
                        "highTopOfPageBidMicros"
                    ),
                    "monthly_search_volumes": item.get(
                        "monthlySearchVolumes"
                    )
                    or [],
                }
            )
        return {
            "source_note": (
                "Google Ads Keyword Planner historical metrics. API usage "
                "has no per-request fee but requires an eligible Ads account."
            ),
            "location_code": location_code,
            "language_constant": language_constant,
            "keywords": metrics,
        }

    async def _google_access_token(
        self, configured_access_token: str | None
    ) -> str:
        if configured_access_token:
            return configured_access_token
        if not all(
            (
                self.settings.google_oauth_client_id,
                self.settings.google_oauth_client_secret,
                self.settings.google_oauth_refresh_token,
            )
        ):
            raise RuntimeError("Google OAuth refresh credentials are incomplete")
        async with httpx.AsyncClient(
            timeout=self.settings.external_api_timeout_seconds
        ) as client:
            response = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": self.settings.google_oauth_client_id,
                    "client_secret": self.settings.google_oauth_client_secret,
                    "refresh_token": self.settings.google_oauth_refresh_token,
                    "grant_type": "refresh_token",
                },
            )
            response.raise_for_status()
            access_token = response.json().get("access_token")
        if not access_token:
            raise RuntimeError("Google OAuth refresh returned no access token")
        return str(access_token)
