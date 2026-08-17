from dataclasses import replace

from app.config import settings
from app.enrichment import ExternalAuditService
from app.models import CrawlRecord, CrawlStatus, EnrichmentRequest


def completed_crawl() -> CrawlRecord:
    return CrawlRecord(
        id="enrichment-crawl",
        project_id="project-1",
        user_id="user-1",
        url="https://example.com/",
        status=CrawlStatus.COMPLETED,
        options={},
        created_at="2026-01-01T00:00:00+00:00",
        completed_at="2026-01-01T00:01:00+00:00",
    )


async def test_enrichment_runs_enabled_sources_and_skips_disabled(monkeypatch):
    service = ExternalAuditService(settings)

    async def fake_pagespeed(url, strategies):
        return {"url": url, "strategies": strategies}

    monkeypatch.setattr(service, "_pagespeed", fake_pagespeed)
    report = await service.collect(
        completed_crawl(),
        EnrichmentRequest(
            run_pagespeed=True,
            pagespeed_strategies=["mobile"],
        ),
    )
    assert report.pagespeed.status == "completed"
    assert report.pagespeed.data["strategies"] == ["mobile"]
    assert report.search_console.status == "skipped"
    assert report.backlinks.status == "skipped"


async def test_missing_credentials_are_reported_without_failing_audit():
    no_credentials = replace(
        settings,
        gsc_access_token=None,
        google_oauth_client_id=None,
        google_oauth_client_secret=None,
        google_oauth_refresh_token=None,
        bing_webmaster_api_key=None,
        google_ads_access_token=None,
        google_ads_developer_token=None,
        google_ads_customer_id=None,
        google_ads_login_customer_id=None,
    )
    service = ExternalAuditService(no_credentials)
    report = await service.collect(
        completed_crawl(),
        EnrichmentRequest(
            run_pagespeed=False,
            collect_search_console=True,
            collect_backlinks=True,
            collect_keyword_metrics=True,
            collect_rankings=True,
            target_keywords=["example keyword"],
        ),
    )
    assert report.search_console.status == "unavailable"
    assert report.backlinks.status == "unavailable"
    assert report.keyword_metrics.status == "unavailable"
    assert report.rankings.status == "unavailable"


async def test_bing_backlink_adapter_normalizes_link_data(monkeypatch):
    configured = replace(settings, bing_webmaster_api_key="test-key")
    service = ExternalAuditService(configured)

    async def fake_bing_get(method, **params):
        if method == "GetLinkCounts":
            return {
                "Links": [{"Url": "https://example.com/page", "Count": 3}],
                "TotalPages": 1,
            }
        assert params["link"] == "https://example.com/page"
        return {
            "Details": [
                {
                    "Url": "https://source.example/article",
                    "AnchorText": "Example",
                }
            ],
            "TotalPages": 1,
        }

    monkeypatch.setattr(service, "_bing_get", fake_bing_get)
    result = await service._bing_backlinks("https://example.com/")
    assert result["target_pages_returned"] == 1
    assert (
        result["link_details"][0]["inbound_links"][0]["source_url"]
        == "https://source.example/article"
    )


async def test_search_console_rankings_use_observed_positions(monkeypatch):
    service = ExternalAuditService(settings)

    async def fake_gsc_query(site_url, **kwargs):
        return {
            "_period": {
                "start_date": "2026-01-01",
                "end_date": "2026-01-28",
            },
            "rows": [
                {
                    "keys": ["wanted keyword", "https://example.com/page"],
                    "clicks": 5,
                    "impressions": 100,
                    "ctr": 0.05,
                    "position": 4.2,
                },
                {
                    "keys": ["other keyword", "https://example.com/other"],
                    "clicks": 1,
                    "impressions": 10,
                    "ctr": 0.1,
                    "position": 20,
                },
            ],
        }

    monkeypatch.setattr(service, "_gsc_query", fake_gsc_query)
    result = await service._search_console_rankings(
        "sc-domain:example.com", ["wanted keyword"]
    )
    assert len(result["rankings"]) == 1
    assert result["rankings"][0]["average_position"] == 4.2


async def test_google_ads_keyword_metrics_are_normalized(monkeypatch):
    configured = replace(
        settings,
        google_ads_access_token="access-token",
        google_ads_developer_token="developer-token",
        google_ads_customer_id="123-456-7890",
    )
    service = ExternalAuditService(configured)

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "results": [
                    {
                        "text": "example keyword",
                        "closeVariants": ["example keywords"],
                        "keywordMetrics": {
                            "avgMonthlySearches": "1000",
                            "competition": "MEDIUM",
                            "competitionIndex": "50",
                            "lowTopOfPageBidMicros": "1000000",
                            "highTopOfPageBidMicros": "2500000",
                            "monthlySearchVolumes": [],
                        },
                    }
                ]
            }

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, *, headers, json):
            assert "/v25/customers/1234567890:" in url
            assert headers["developer-token"] == "developer-token"
            assert json["geoTargetConstants"] == ["geoTargetConstants/2840"]
            return FakeResponse()

    monkeypatch.setattr("app.enrichment.httpx.AsyncClient", FakeClient)
    result = await service._google_ads_keyword_metrics(
        ["example keyword"], 2840, 1000
    )
    assert result["keywords"][0]["average_monthly_searches"] == "1000"
    assert result["keywords"][0]["competition"] == "MEDIUM"
