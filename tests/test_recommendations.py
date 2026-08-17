from app.models import (
    CrawlRecord,
    CrawlStatus,
    CrawlSummary,
    Issue,
    PageResult,
    Severity,
)
from app.recommendations import build_audit_analysis


def make_issue(code: str, severity: Severity, url: str) -> Issue:
    titles = {
        "canonical_http": "HTTPS page declares an HTTP canonical",
        "title_short": "Page title is short",
    }
    return Issue(
        code=code,
        severity=severity,
        category="indexability" if code == "canonical_http" else "metadata",
        title=titles[code],
        description="Detected issue",
        recommendation="Fix it",
        url=url,
    )


def test_analysis_groups_prioritizes_and_projects_score():
    crawl = CrawlRecord(
        id="crawl-1",
        project_id="project-1",
        user_id="user-1",
        url="https://example.com/",
        status=CrawlStatus.COMPLETED,
        options={},
        created_at="2026-01-01T00:00:00+00:00",
    )
    pages = [
        PageResult(
            url="https://example.com/",
            final_url="https://example.com/",
            depth=0,
            status_code=200,
            content_type="text/html",
            response_ms=100,
            size_bytes=100,
        ),
        PageResult(
            url="https://example.com/about",
            final_url="https://example.com/about",
            depth=1,
            status_code=200,
            content_type="text/html",
            response_ms=100,
            size_bytes=100,
        ),
    ]
    issues = [
        make_issue("canonical_http", Severity.HIGH, pages[0].url),
        make_issue("canonical_http", Severity.HIGH, pages[1].url),
        make_issue("title_short", Severity.MEDIUM, pages[0].url),
    ]
    summary = CrawlSummary(
        crawl_id=crawl.id,
        score=92,
        pages_crawled=2,
        issues_total=3,
        severity_counts={"high": 2, "medium": 1},
        category_counts={"indexability": 2, "metadata": 1},
        status_counts={"200": 2},
    )

    analysis = build_audit_analysis(crawl, summary, pages, issues)

    assert analysis.projected_score == 100
    assert analysis.quick_wins == 1
    assert len(analysis.recommendations) == 2
    canonical = analysis.recommendations[0]
    assert canonical.code == "canonical_http"
    assert canonical.affected_pages == 2
    assert canonical.estimated_score_gain == 6
    assert canonical.quick_win
    assert canonical.task_key.startswith("seo:canonical_http:")
    assert canonical.evidence_urls == [
        "https://example.com/",
        "https://example.com/about",
    ]


def test_task_keys_are_stable():
    crawl = CrawlRecord(
        id="crawl-1",
        project_id="project-1",
        user_id="user-1",
        url="https://example.com/",
        status=CrawlStatus.COMPLETED,
        options={},
        created_at="2026-01-01T00:00:00+00:00",
    )
    page = PageResult(
        url="https://example.com/",
        final_url="https://example.com/",
        depth=0,
        status_code=200,
        content_type="text/html",
        response_ms=100,
        size_bytes=100,
    )
    issue = make_issue("title_short", Severity.MEDIUM, page.url)
    summary = CrawlSummary(
        crawl_id=crawl.id,
        score=97,
        pages_crawled=1,
        issues_total=1,
        severity_counts={"medium": 1},
        category_counts={"metadata": 1},
        status_counts={"200": 1},
    )
    first = build_audit_analysis(crawl, summary, [page], [issue])
    second = build_audit_analysis(crawl, summary, [page], [issue])
    assert (
        first.recommendations[0].task_key
        == second.recommendations[0].task_key
    )
