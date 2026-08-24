from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class CrawlStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    FINALIZING = "finalizing"  # post-processing: sitewide issues, analysis, enrichment
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class Priority(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Impact(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Effort(StrEnum):
    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"


class CrawlCreate(BaseModel):
    url: str = Field(min_length=4, max_length=2048)
    max_pages: int = Field(default=25, ge=1, le=600)
    max_depth: int = Field(default=3, ge=0, le=10)
    concurrency: int = Field(default=4, ge=1, le=12)
    respect_robots_txt: bool = True
    include_subdomains: bool = False
    discover_sitemap: bool = True
    render_javascript: bool = False
    run_pagespeed: bool = False
    collect_search_console: bool = False
    collect_backlinks: bool = False
    collect_keyword_metrics: bool = False
    collect_rankings: bool = False
    target_keywords: list[str] = Field(default_factory=list, max_length=100)
    search_console_site_url: str | None = Field(default=None, max_length=2048)
    location_code: int = Field(default=2840, ge=1)
    google_ads_language_constant: int = Field(default=1000, ge=1)

    @field_validator("url")
    @classmethod
    def strip_url(cls, value: str) -> str:
        return value.strip()

    @field_validator("target_keywords")
    @classmethod
    def normalize_keywords(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(value.strip() for value in values if value.strip()))


class CrawlRecord(BaseModel):
    id: str
    project_id: str
    user_id: str
    url: str
    status: CrawlStatus
    options: dict[str, Any]
    pages_discovered: int = 0
    pages_crawled: int = 0
    issues_found: int = 0
    score: int | None = None
    error: str | None = None
    created_at: str
    started_at: str | None = None
    completed_at: str | None = None


class Issue(BaseModel):
    code: str
    severity: Severity
    category: str
    title: str
    description: str
    recommendation: str
    url: str
    details: dict[str, Any] = Field(default_factory=dict)


class ExtractedContactData(BaseModel):
    phones: list[str] = Field(default_factory=list)
    emails: list[str] = Field(default_factory=list)
    social_links: dict[str, list[str]] = Field(default_factory=dict)
    addresses: list[str] = Field(default_factory=list)


class PageResult(BaseModel):
    url: str
    final_url: str
    depth: int
    status_code: int
    content_type: str
    response_ms: int
    size_bytes: int
    title: str | None = None
    title_length: int = 0
    meta_description: str | None = None
    meta_description_length: int = 0
    canonical: str | None = None
    robots: str | None = None
    language: str | None = None
    viewport: bool = False
    h1: list[str] = Field(default_factory=list)
    h2: list[str] = Field(default_factory=list)
    word_count: int = 0
    images_total: int = 0
    images_missing_alt: int = 0
    internal_links: list[str] = Field(default_factory=list)
    external_links: list[str] = Field(default_factory=list)
    structured_data_count: int = 0
    structured_data_invalid: int = 0
    structured_data_types: list[str] = Field(default_factory=list)
    ai_readiness: dict[str, Any] = Field(default_factory=dict)
    open_graph: bool = False
    open_graph_complete: bool = False
    twitter_card: bool = False
    favicon: bool = False
    charset: bool = False
    fetch_source: str = "direct"
    external_credits: int = 0
    rendered_javascript: bool = False
    browser_metrics: dict[str, float] = Field(default_factory=dict)
    redirect_chain: list[dict[str, Any]] = Field(default_factory=list)
    extracted_data: ExtractedContactData = Field(default_factory=ExtractedContactData)
    issues: list[Issue] = Field(default_factory=list)


class CrawlSummary(BaseModel):
    crawl_id: str
    score: int
    pages_crawled: int
    issues_total: int
    severity_counts: dict[str, int]
    category_counts: dict[str, int]
    status_counts: dict[str, int]


class Recommendation(BaseModel):
    code: str
    task_key: str
    title: str
    priority: Priority
    category: str
    severity: Severity
    impact: Impact
    effort: Effort
    confidence: float = Field(ge=0, le=1)
    affected_pages: int
    evidence_urls: list[str]
    evidence_truncated: bool = False
    why_it_matters: str
    how_to_fix: list[str]
    verification: str
    estimated_score_gain: float = Field(ge=0)
    quick_win: bool = False


class AuditAnalysis(BaseModel):
    crawl_id: str
    project_id: str
    generated_at: str
    score: int
    projected_score: int
    health: str
    pages_crawled: int
    html_pages_analyzed: int
    issues_total: int
    executive_summary: str
    severity_counts: dict[str, int]
    category_counts: dict[str, int]
    quick_wins: int
    recommendations: list[Recommendation]


class EnrichmentRequest(BaseModel):
    run_pagespeed: bool = True
    collect_search_console: bool = False
    collect_backlinks: bool = False
    collect_keyword_metrics: bool = False
    collect_rankings: bool = False
    target_keywords: list[str] = Field(default_factory=list, max_length=100)
    search_console_site_url: str | None = Field(default=None, max_length=2048)
    location_code: int = Field(default=2840, ge=1)
    google_ads_language_constant: int = Field(default=1000, ge=1)
    pagespeed_strategies: list[Literal["mobile", "desktop"]] = Field(
        default_factory=lambda: ["mobile", "desktop"],
        min_length=1,
        max_length=2,
    )

    @field_validator("target_keywords")
    @classmethod
    def normalize_enrichment_keywords(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(value.strip() for value in values if value.strip()))


class DataSourceResult(BaseModel):
    source: str
    status: Literal["completed", "skipped", "unavailable", "failed"]
    collected_at: str
    data: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class EnrichmentReport(BaseModel):
    crawl_id: str
    generated_at: str
    pagespeed: DataSourceResult
    search_console: DataSourceResult
    backlinks: DataSourceResult
    keyword_metrics: DataSourceResult
    rankings: DataSourceResult
    ai_readiness: DataSourceResult = Field(default_factory=lambda: DataSourceResult(
        source="compassly_ai_readiness_v1", status="skipped", collected_at=utc_now()
    ))


class CompleteAuditReport(BaseModel):
    crawl: CrawlRecord
    summary: CrawlSummary
    analysis: AuditAnalysis
    enrichment: EnrichmentReport | None = None
