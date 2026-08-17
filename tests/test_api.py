import uuid

from fastapi.testclient import TestClient

from app.main import app, store
from app.models import CrawlRecord, CrawlStatus, Issue, PageResult, Severity


def test_health_and_authentication():
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        unauthenticated = client.get("/api/v1/crawls/unknown")
        assert unauthenticated.status_code == 401


from app.config import settings

def test_create_crawl_rejects_internal_network():
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/projects/project-1/crawls",
            headers={
                "Authorization": f"Bearer {settings.api_key}",
                "X-User-ID": "user-1",
            },
            json={"url": "http://127.0.0.1/"},
        )
        assert response.status_code == 422
        assert "internal" in response.json()["detail"].lower()


def test_completed_crawl_exposes_analysis_and_task_proposals():
    crawl_id = f"api-analysis-{uuid.uuid4()}"
    crawl = CrawlRecord(
        id=crawl_id,
        project_id="project-analysis",
        user_id="analysis-user",
        url="https://example.com/",
        status=CrawlStatus.COMPLETED,
        options={},
        created_at="2026-01-01T00:00:00+00:00",
        completed_at="2026-01-01T00:01:00+00:00",
    )
    store.create_crawl(crawl)
    store.save_page(
        crawl_id,
        PageResult(
            url=crawl.url,
            final_url=crawl.url,
            depth=0,
            status_code=200,
            content_type="text/html",
            response_ms=100,
            size_bytes=100,
            issues=[
                Issue(
                    code="title_short",
                    severity=Severity.MEDIUM,
                    category="metadata",
                    title="Page title is short",
                    description="Short",
                    recommendation="Expand it",
                    url=crawl.url,
                )
            ],
        ),
    )
    headers = {
        "Authorization": f"Bearer {settings.api_key}",
        "X-User-ID": crawl.user_id,
    }
    with TestClient(app) as client:
        analysis = client.get(
            f"/api/v1/crawls/{crawl_id}/analysis", headers=headers
        )
        tasks = client.get(
            f"/api/v1/crawls/{crawl_id}/task-proposals", headers=headers
        )
        enrichment = client.post(
            f"/api/v1/crawls/{crawl_id}/enrichment",
            headers=headers,
            json={
                "run_pagespeed": False,
                "collect_keyword_metrics": True,
                "target_keywords": [],
            },
        )
        complete = client.get(
            f"/api/v1/crawls/{crawl_id}/complete-report", headers=headers
        )
    assert analysis.status_code == 200
    assert analysis.json()["recommendations"][0]["code"] == "title_short"
    assert tasks.status_code == 200
    assert tasks.json()[0]["task_key"].startswith("seo:title_short:")
    assert enrichment.status_code == 200
    assert enrichment.json()["keyword_metrics"]["status"] == "unavailable"
    assert complete.status_code == 200
    assert complete.json()["enrichment"]["crawl_id"] == crawl_id
