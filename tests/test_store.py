from datetime import datetime, timezone
from pathlib import Path

from app.models import (
    AuditAnalysis,
    CrawlRecord,
    CrawlStatus,
    DataSourceResult,
    EnrichmentReport,
    Issue,
    PageResult,
    Severity,
)
from app.store import Store


def test_store_round_trip_and_summary(tmp_path: Path):
    store = Store(tmp_path / "test.db")
    crawl = CrawlRecord(
        id="crawl-1",
        project_id="project-1",
        user_id="user-1",
        url="https://example.com/",
        status=CrawlStatus.RUNNING,
        options={"url": "https://example.com/"},
        created_at="2026-01-01T00:00:00+00:00",
    )
    store.create_crawl(crawl)
    store.save_page(
        crawl.id,
        PageResult(
            url="https://example.com/",
            final_url="https://example.com/",
            depth=0,
            status_code=200,
            content_type="text/html",
            response_ms=100,
            size_bytes=100,
            issues=[
                Issue(
                    code="title_missing",
                    severity=Severity.HIGH,
                    category="metadata",
                    title="Missing title",
                    description="Missing",
                    recommendation="Add one",
                    url="https://example.com/",
                )
            ],
        ),
    )
    store.save_page(
        crawl.id,
        PageResult(
            url="https://example.com/orphan",
            final_url="https://example.com/orphan",
            depth=0,
            status_code=200,
            content_type="text/html",
            response_ms=100,
            size_bytes=100,
            title="Repeated title",
            meta_description="Repeated description",
        ),
    )
    store.save_page(
        crawl.id,
        PageResult(
            url="https://example.com/other",
            final_url="https://example.com/other",
            depth=0,
            status_code=200,
            content_type="text/html",
            response_ms=100,
            size_bytes=100,
            title="Repeated title",
            meta_description="Repeated description",
            internal_links=["https://example.com/orphan"],
        ),
    )

    assert store.get_crawl("crawl-1", "user-1") is not None
    assert store.get_crawl("crawl-1", "other-user") is None
    assert len(store.list_pages("crawl-1")) == 3
    assert len(store.list_issues("crawl-1")) == 1
    assert store.add_sitewide_issues("crawl-1", "https://example.com/") == 5
    summary = store.calculate_summary("crawl-1")
    assert summary.pages_crawled == 3
    assert summary.issues_total == 6
    assert summary.score == 91
    assert "title_missing" in store.csv_report("crawl-1")


def test_redirected_start_page_is_not_marked_orphan(tmp_path: Path):
    store = Store(tmp_path / "redirect.db")
    crawl = CrawlRecord(
        id="redirect-crawl",
        project_id="project-1",
        user_id="user-1",
        url="https://blogspot.com/",
        status=CrawlStatus.RUNNING,
        options={"url": "https://blogspot.com/"},
        created_at="2026-01-01T00:00:00+00:00",
    )
    store.create_crawl(crawl)
    store.save_page(
        crawl.id,
        PageResult(
            url="https://blogspot.com/",
            final_url="https://www.blogger.com/about/",
            depth=0,
            status_code=200,
            content_type="text/html",
            response_ms=100,
            size_bytes=100,
        ),
    )
    store.add_sitewide_issues(crawl.id, crawl.url)
    assert "orphan_page" not in {
        issue.code for issue in store.list_issues(crawl.id)
    }


def test_linked_internal_url_redirecting_off_site_is_not_marked_orphan(tmp_path: Path):
    store = Store(tmp_path / "external-redirect.db")
    crawl = CrawlRecord(
        id="external-redirect-crawl",
        project_id="project-1",
        user_id="user-1",
        url="https://example.com/",
        status=CrawlStatus.RUNNING,
        options={"url": "https://example.com/"},
        created_at="2026-01-01T00:00:00+00:00",
    )
    store.create_crawl(crawl)
    store.save_page(
        crawl.id,
        PageResult(
            url="https://example.com/",
            final_url="https://example.com/",
            depth=0,
            status_code=200,
            content_type="text/html",
            response_ms=100,
            size_bytes=100,
            internal_links=["https://example.com/sign-in"],
        ),
    )
    store.save_page(
        crawl.id,
        PageResult(
            url="https://example.com/sign-in",
            final_url="https://accounts.google.com/o/oauth2/auth",
            depth=1,
            status_code=200,
            content_type="text/html",
            response_ms=100,
            size_bytes=100,
        ),
    )

    store.add_sitewide_issues(crawl.id, crawl.url)
    assert "orphan_page" not in {
        issue.code for issue in store.list_issues(crawl.id)
    }


def test_non_html_pages_do_not_dilute_score(tmp_path: Path):
    store = Store(tmp_path / "feeds.db")
    crawl = CrawlRecord(
        id="feed-crawl",
        project_id="project-1",
        user_id="user-1",
        url="https://example.com/",
        status=CrawlStatus.RUNNING,
        options={"url": "https://example.com/"},
        created_at="2026-01-01T00:00:00+00:00",
    )
    store.create_crawl(crawl)
    store.save_page(
        crawl.id,
        PageResult(
            url="https://example.com/",
            final_url="https://example.com/",
            depth=0,
            status_code=200,
            content_type="text/html",
            response_ms=100,
            size_bytes=100,
            issues=[
                Issue(
                    code="title_missing",
                    severity=Severity.HIGH,
                    category="metadata",
                    title="Missing title",
                    description="Missing",
                    recommendation="Add one",
                    url="https://example.com/",
                )
            ],
        ),
    )
    store.save_page(
        crawl.id,
        PageResult(
            url="https://example.com/feed.xml",
            final_url="https://example.com/feed.xml",
            depth=1,
            status_code=200,
            content_type="application/atom+xml",
            response_ms=100,
            size_bytes=100,
        ),
    )
    assert store.calculate_summary(crawl.id).score == 94


def test_analysis_persistence(tmp_path: Path):
    store = Store(tmp_path / "analysis.db")
    crawl = CrawlRecord(
        id="analysis-crawl",
        project_id="project-1",
        user_id="user-1",
        url="https://example.com/",
        status=CrawlStatus.COMPLETED,
        options={},
        created_at="2026-01-01T00:00:00+00:00",
    )
    store.create_crawl(crawl)
    analysis = AuditAnalysis(
        crawl_id=crawl.id,
        project_id=crawl.project_id,
        generated_at="2026-01-01T00:01:00+00:00",
        score=100,
        projected_score=100,
        health="excellent",
        pages_crawled=1,
        html_pages_analyzed=1,
        issues_total=0,
        executive_summary="No issues.",
        severity_counts={},
        category_counts={},
        quick_wins=0,
        recommendations=[],
    )
    store.save_analysis(analysis)
    assert store.get_analysis(crawl.id) == analysis

    source = DataSourceResult(
        source="test",
        status="completed",
        collected_at="2026-01-01T00:02:00+00:00",
        data={"ok": True},
    )
    enrichment = EnrichmentReport(
        crawl_id=crawl.id,
        generated_at="2026-01-01T00:02:00+00:00",
        pagespeed=source,
        search_console=source,
        backlinks=source,
        keyword_metrics=source,
        rankings=source,
    )
    store.save_enrichment(enrichment)
    assert store.get_enrichment(crawl.id) == enrichment


def test_recoverable_jobs_include_only_queued(tmp_path: Path):
    """RUNNING crawls with no heartbeat are marked FAILED by startup reconciliation.
    Only QUEUED crawls survive as re-queuable jobs.

    Simulate a service restart by:
    1. Creating a store and inserting crawls directly via SQL.
    2. Opening a *new* Store instance against the same database file.
       This triggers initialize() / startup reconciliation against pre-existing data.
    """
    db_path = tmp_path / "recovery.db"

    # Step 1: seed the database with raw crawls in various states
    import sqlite3 as _sqlite3
    con = _sqlite3.connect(db_path)
    con.execute("""
        CREATE TABLE IF NOT EXISTS crawls (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL, user_id TEXT NOT NULL,
            url TEXT NOT NULL, status TEXT NOT NULL, options_json TEXT NOT NULL,
            pages_discovered INTEGER NOT NULL DEFAULT 0,
            pages_crawled INTEGER NOT NULL DEFAULT 0,
            issues_found INTEGER NOT NULL DEFAULT 0,
            score INTEGER, error TEXT, created_at TEXT NOT NULL,
            started_at TEXT, completed_at TEXT
        )
    """)
    now_iso = datetime.now(timezone.utc).isoformat()
    for s in ("queued", "running", "completed"):
        con.execute(
            "INSERT INTO crawls (id, project_id, user_id, url, status, options_json, created_at) "
            "VALUES (?, 'p1', 'u1', 'https://example.com/', ?, '{}', ?)",
            (f"crawl-{s}", s, now_iso),
        )
    con.commit()
    con.close()

    # Step 2: open a new Store — this triggers initialize() / startup reconciliation
    store = Store(db_path)

    # RUNNING with no heartbeat_at → startup reconciliation marks it FAILED.
    # Only crawl-queued survives as recoverable.
    recoverable = store.list_recoverable_crawl_ids()
    assert recoverable == ["crawl-queued"], (
        f"Expected only queued crawl to be recoverable; got {recoverable}"
    )
    # Verify the RUNNING crawl was correctly promoted to FAILED
    recovered_running = store.get_crawl("crawl-running")
    assert recovered_running is not None
    assert recovered_running.status == CrawlStatus.FAILED
