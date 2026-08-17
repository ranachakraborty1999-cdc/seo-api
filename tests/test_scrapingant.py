import asyncio
from dataclasses import replace

import httpx
import pytest

from app.config import settings
from app.crawler import FallbackBudget, SiteCrawler


def test_scrapingant_response_preserves_target_evidence_without_leaking_key():
    seen_request: httpx.Request | None = None

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal seen_request
        seen_request = request
        return httpx.Response(
            200,
            content=b"<html><head><title>Rendered</title></head></html>",
            headers={
                "Ant-page-status-code": "200",
                "Ant-credits-cost": "10",
                "Ant-original-header-content-type": "text/html; charset=utf-8",
                "Ant-original-header-strict-transport-security": "max-age=31536000",
            },
            request=request,
        )

    configured = replace(settings, scrapingant_api_key="private-test-token")
    crawler = SiteCrawler(configured)

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            return await crawler._fetch_via_scrapingant(
                client,
                "https://example.com/",
                render_javascript=True,
            )

    result = asyncio.run(exercise())
    assert result.fetch_source == "scrapingant"
    assert result.external_credits == 10
    assert result.status_code == 200
    assert result.rendered_javascript is True
    assert result.response_headers == {
        "content-type": "text/html; charset=utf-8",
        "strict-transport-security": "max-age=31536000",
    }
    assert seen_request is not None
    assert seen_request.url.params["x-api-key"] == "private-test-token"
    assert seen_request.url.params["browser"] == "true"
    assert b"private-test-token" not in result.body


def test_non_javascript_fallback_uses_low_credit_page_source_mode():
    seen_request: httpx.Request | None = None

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal seen_request
        seen_request = request
        return httpx.Response(
            200,
            content=b"<html></html>",
            headers={"Ant-page-status-code": "200", "Ant-credits-cost": "2"},
            request=request,
        )

    crawler = SiteCrawler(
        replace(settings, scrapingant_api_key="private-test-token")
    )

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            return await crawler._fetch_via_scrapingant(
                client, "https://example.com/", render_javascript=False
            )

    result = asyncio.run(exercise())
    assert seen_request is not None
    assert seen_request.url.params["browser"] == "true"
    assert seen_request.url.params["return_page_source"] == "true"
    assert result.rendered_javascript is False
    assert result.external_credits == 2


def test_fallback_budget_is_atomic_and_never_exceeds_limit():
    budget = FallbackBudget(limit=3)

    async def exercise():
        return await asyncio.gather(*(budget.claim() for _ in range(20)))

    claims = asyncio.run(exercise())
    assert sum(claims) == 3
    assert budget.used == 3


def test_scrapingant_errors_never_expose_query_string_token():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"detail": "temporary"}, request=request)

    configured = replace(settings, scrapingant_api_key="must-stay-secret")
    crawler = SiteCrawler(configured)

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            await crawler._fetch_via_scrapingant(
                client,
                "https://example.com/",
                render_javascript=False,
            )

    with pytest.raises(RuntimeError) as captured:
        asyncio.run(exercise())
    assert str(captured.value) == "ScrapingAnt request failed with HTTP 500"
    assert "must-stay-secret" not in str(captured.value)
