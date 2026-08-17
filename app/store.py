from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import threading
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .models import (
    AuditAnalysis,
    CrawlRecord,
    CrawlStatus,
    CrawlSummary,
    EnrichmentReport,
    Issue,
    PageResult,
    Severity,
)

# Heartbeat considered stale after this many seconds of silence.
_HEARTBEAT_STALE_SECONDS = 300  # 5 minutes


class Store:
    def __init__(self, database_path: Path):
        self.database_path = database_path
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        return connection

    # ------------------------------------------------------------------
    # Schema initialisation + conditional column additions (PRAGMA-guarded)
    # ------------------------------------------------------------------

    def _add_column_if_missing(
        self,
        connection: sqlite3.Connection,
        table: str,
        column: str,
        definition: str,
    ) -> None:
        """Add *column* to *table* only if it does not already exist.

        Uses PRAGMA table_info rather than ``ALTER TABLE … ADD COLUMN IF NOT
        EXISTS`` (which is SQLite ≥ 3.37 only) for maximum portability.
        """
        existing = {
            row["name"]
            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column not in existing:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def initialize(self) -> None:
        with self._lock, self._connect() as connection:
            # Core tables ---------------------------------------------------
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS crawls (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    url TEXT NOT NULL,
                    status TEXT NOT NULL,
                    options_json TEXT NOT NULL,
                    pages_discovered INTEGER NOT NULL DEFAULT 0,
                    pages_crawled INTEGER NOT NULL DEFAULT 0,
                    issues_found INTEGER NOT NULL DEFAULT 0,
                    score INTEGER,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    completed_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_crawls_project
                    ON crawls(user_id, project_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS pages (
                    crawl_id TEXT NOT NULL REFERENCES crawls(id) ON DELETE CASCADE,
                    url TEXT NOT NULL,
                    final_url TEXT NOT NULL,
                    depth INTEGER NOT NULL,
                    status_code INTEGER NOT NULL,
                    result_json TEXT NOT NULL,
                    PRIMARY KEY (crawl_id, url)
                );
                CREATE INDEX IF NOT EXISTS idx_pages_crawl
                    ON pages(crawl_id, status_code);

                CREATE TABLE IF NOT EXISTS issues (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    crawl_id TEXT NOT NULL REFERENCES crawls(id) ON DELETE CASCADE,
                    page_url TEXT NOT NULL,
                    code TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    category TEXT NOT NULL,
                    issue_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_issues_crawl
                    ON issues(crawl_id, severity, category);

                CREATE TABLE IF NOT EXISTS audit_analyses (
                    crawl_id TEXT PRIMARY KEY REFERENCES crawls(id) ON DELETE CASCADE,
                    analysis_json TEXT NOT NULL,
                    generated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS enrichment_reports (
                    crawl_id TEXT PRIMARY KEY REFERENCES crawls(id) ON DELETE CASCADE,
                    report_json TEXT NOT NULL,
                    generated_at TEXT NOT NULL
                );
                """
            )

            # Phase 1/2 columns added conditionally via PRAGMA table_info ---
            self._add_column_if_missing(
                connection,
                "crawls",
                "finalized_at",
                "TEXT",
            )
            self._add_column_if_missing(
                connection,
                "crawls",
                "heartbeat_at",
                "TEXT",
            )
            self._add_column_if_missing(
                connection,
                "crawls",
                "finalization_step",
                "TEXT NOT NULL DEFAULT 'none'",
            )

            # ------------------------------------------------------------------
            # Startup reconciliation
            # ------------------------------------------------------------------
            # 1. Crawls stuck in FINALIZING: finalization was interrupted.
            #    Mark failed — the sync action will surface the error.
            connection.execute(
                """
                UPDATE crawls
                SET status = ?, error = COALESCE(error, ?),
                    completed_at = COALESCE(completed_at, created_at)
                WHERE status = ?
                """,
                (
                    CrawlStatus.FAILED.value,
                    "Finalization interrupted — re-run audit to generate a fresh report.",
                    CrawlStatus.FINALIZING.value,
                ),
            )

            # 2. RUNNING crawls with stale/missing heartbeat → FAILED
            connection.execute(
                f"""
                UPDATE crawls
                SET status = ?, error = COALESCE(error, ?),
                    completed_at = COALESCE(completed_at, created_at)
                WHERE status = ?
                  AND (heartbeat_at IS NULL
                       OR heartbeat_at < datetime('now', '-{_HEARTBEAT_STALE_SECONDS} seconds'))
                """,
                (
                    CrawlStatus.FAILED.value,
                    "Service restarted while crawl was running (stale heartbeat).",
                    CrawlStatus.RUNNING.value,
                ),
            )
            # 3. Ancient QUEUED crawls (> 1 hour old) → FAILED
            connection.execute(
                """
                UPDATE crawls
                SET status = ?, error = COALESCE(error, ?),
                    completed_at = COALESCE(completed_at, created_at)
                WHERE status = ?
                  AND created_at < datetime('now', '-3600 seconds')
                """,
                (
                    CrawlStatus.FAILED.value,
                    "Crawl queued for too long without being processed.",
                    CrawlStatus.QUEUED.value,
                ),
            )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_crawl(row: sqlite3.Row) -> CrawlRecord:
        return CrawlRecord(
            id=row["id"],
            project_id=row["project_id"],
            user_id=row["user_id"],
            url=row["url"],
            status=row["status"],
            options=json.loads(row["options_json"]),
            pages_discovered=row["pages_discovered"],
            pages_crawled=row["pages_crawled"],
            issues_found=row["issues_found"],
            score=row["score"],
            error=row["error"],
            created_at=row["created_at"],
            started_at=row["started_at"],
            completed_at=row["completed_at"],
        )

    # ------------------------------------------------------------------
    # Crawl CRUD
    # ------------------------------------------------------------------

    def create_crawl(self, crawl: CrawlRecord) -> CrawlRecord:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO crawls (
                    id, project_id, user_id, url, status, options_json,
                    pages_discovered, pages_crawled, issues_found, score,
                    error, created_at, started_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    crawl.id,
                    crawl.project_id,
                    crawl.user_id,
                    crawl.url,
                    crawl.status.value,
                    json.dumps(crawl.options),
                    crawl.pages_discovered,
                    crawl.pages_crawled,
                    crawl.issues_found,
                    crawl.score,
                    crawl.error,
                    crawl.created_at,
                    crawl.started_at,
                    crawl.completed_at,
                ),
            )
        return crawl

    def get_crawl(
        self, crawl_id: str, user_id: str | None = None
    ) -> CrawlRecord | None:
        query = "SELECT * FROM crawls WHERE id = ?"
        params: tuple[Any, ...] = (crawl_id,)
        if user_id is not None:
            query += " AND user_id = ?"
            params += (user_id,)
        with self._lock, self._connect() as connection:
            row = connection.execute(query, params).fetchone()
        return self._row_to_crawl(row) if row else None

    def list_crawls(
        self, project_id: str, user_id: str, limit: int = 25
    ) -> list[CrawlRecord]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM crawls
                WHERE project_id = ? AND user_id = ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (project_id, user_id, limit),
            ).fetchall()
        return [self._row_to_crawl(row) for row in rows]

    def list_recoverable_crawl_ids(self) -> list[str]:
        """Return IDs of crawls interrupted before the service stopped.

        Only includes *queued* crawls here; genuinely stale crawls are handled
        during :meth:`initialize` startup reconciliation.
        """
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id FROM crawls
                WHERE status = 'queued'
                ORDER BY created_at
                """
            ).fetchall()
        return [str(row["id"]) for row in rows]

    def update_crawl(self, crawl_id: str, **values: Any) -> None:
        allowed = {
            "status",
            "pages_discovered",
            "pages_crawled",
            "issues_found",
            "score",
            "error",
            "started_at",
            "completed_at",
            "finalized_at",
            "heartbeat_at",
            "finalization_step",
        }
        updates = {key: value for key, value in values.items() if key in allowed}
        if not updates:
            return
        assignments = ", ".join(f"{key} = ?" for key in updates)
        params = [
            value.value if isinstance(value, CrawlStatus) else value
            for value in updates.values()
        ]
        params.append(crawl_id)
        with self._lock, self._connect() as connection:
            connection.execute(
                f"UPDATE crawls SET {assignments} WHERE id = ?", params
            )

    def write_heartbeat(self, crawl_id: str) -> None:
        """Persist a heartbeat timestamp so startup reconciliation can detect stale crawls."""
        self.update_crawl(
            crawl_id,
            heartbeat_at=datetime.now(timezone.utc).isoformat(),
        )

    def is_finalized(self, crawl_id: str) -> bool:
        """Return True if this crawl has already been finalized (idempotency guard)."""
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT finalized_at FROM crawls WHERE id = ?", (crawl_id,)
            ).fetchone()
        return bool(row and row["finalized_at"])

    def set_finalization_step(self, crawl_id: str, step: str) -> None:
        """Record which finalization step completed for resumability."""
        self.update_crawl(crawl_id, finalization_step=step)

    def get_finalization_step(self, crawl_id: str) -> str:
        """Return the last completed finalization step (default 'none')."""
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT finalization_step FROM crawls WHERE id = ?", (crawl_id,)
            ).fetchone()
        if not row:
            return "none"
        return row["finalization_step"] or "none"

    # ------------------------------------------------------------------
    # Page / Issue storage
    # ------------------------------------------------------------------

    def save_page(self, crawl_id: str, page: PageResult) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO pages
                    (crawl_id, url, final_url, depth, status_code, result_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    crawl_id,
                    page.url,
                    page.final_url,
                    page.depth,
                    page.status_code,
                    page.model_dump_json(),
                ),
            )
            connection.execute(
                "DELETE FROM issues WHERE crawl_id = ? AND page_url = ?",
                (crawl_id, page.url),
            )
            connection.executemany(
                """
                INSERT INTO issues
                    (crawl_id, page_url, code, severity, category, issue_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        crawl_id,
                        page.url,
                        issue.code,
                        issue.severity.value,
                        issue.category,
                        issue.model_dump_json(),
                    )
                    for issue in page.issues
                ],
            )

    def add_issue(self, crawl_id: str, page_url: str, issue: Issue) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO issues
                    (crawl_id, page_url, code, severity, category, issue_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    crawl_id,
                    page_url,
                    issue.code,
                    issue.severity.value,
                    issue.category,
                    issue.model_dump_json(),
                ),
            )

    def add_sitewide_issues(self, crawl_id: str, start_url: str) -> int:
        pages = self.list_pages(crawl_id, 0, 100_000)
        title_groups: dict[str, list[PageResult]] = {}
        description_groups: dict[str, list[PageResult]] = {}
        incoming: Counter[str] = Counter()

        for page in pages:
            if page.status_code >= 400 or page.status_code == 0:
                continue
            if page.robots and "noindex" in page.robots.casefold():
                continue
            if page.title:
                title_groups.setdefault(page.title.casefold(), []).append(page)
            if page.meta_description:
                description_groups.setdefault(
                    page.meta_description.casefold(), []
                ).append(page)
            for link in page.internal_links:
                incoming[link.rstrip("/")] += 1

        added = 0
        for group in title_groups.values():
            if len(group) < 2:
                continue
            urls = sorted(page.final_url for page in group)
            for page in group:
                self.add_issue(
                    crawl_id,
                    page.url,
                    Issue(
                        code="duplicate_title",
                        severity=Severity.HIGH,
                        category="metadata",
                        title="Duplicate page title",
                        description="The same title is used by multiple crawled pages.",
                        recommendation="Give each indexable page a unique, descriptive title.",
                        url=page.final_url,
                        details={"matching_urls": urls},
                    ),
                )
                added += 1

        for group in description_groups.values():
            if len(group) < 2:
                continue
            urls = sorted(page.final_url for page in group)
            for page in group:
                self.add_issue(
                    crawl_id,
                    page.url,
                    Issue(
                        code="duplicate_meta_description",
                        severity=Severity.MEDIUM,
                        category="metadata",
                        title="Duplicate meta description",
                        description=(
                            "The same meta description is used by multiple crawled pages."
                        ),
                        recommendation=(
                            "Write a distinct description for each important indexable page."
                        ),
                        url=page.final_url,
                        details={"matching_urls": urls},
                    ),
                )
                added += 1

        start_normalized = start_url.rstrip("/")
        start_host = (urlsplit(start_url).hostname or "").casefold().removeprefix("www.")
        for page in pages:
            normalized = page.final_url.rstrip("/")
            final_host = (urlsplit(page.final_url).hostname or "").casefold().removeprefix("www.")
            if (
                normalized != start_normalized
                and page.url.rstrip("/") != start_normalized
                and final_host == start_host
                and incoming[normalized] == 0
                and incoming[page.url.rstrip("/")] == 0
                and page.status_code < 400
            ):
                self.add_issue(
                    crawl_id,
                    page.url,
                    Issue(
                        code="orphan_page",
                        severity=Severity.MEDIUM,
                        category="internal-linking",
                        title="Page has no discovered internal links",
                        description=(
                            "The page was found through a sitemap or seed but no crawled "
                            "page links to it."
                        ),
                        recommendation=(
                            "Link to this page from relevant navigation or contextual content, "
                            "or remove it from the sitemap if it should not be indexed."
                        ),
                        url=page.final_url,
                    ),
                )
                added += 1

        # Duplicate location page content detection
        location_pages = [
            page for page in pages
            if any(
                pattern in page.url.lower()
                for pattern in [
                    "/location", "/locations/", "/city/",
                    "/cities/", "/area/", "/near-me/",
                ]
            )
        ]
        if len(location_pages) >= 2:
            for i in range(len(location_pages)):
                for j in range(i + 1, len(location_pages)):
                    p1 = location_pages[i]
                    p2 = location_pages[j]
                    t1 = set(
                        re.findall(r"\b\w+\b", f"{p1.title or ''} {' '.join(p1.h1)}".lower())
                    )
                    t2 = set(
                        re.findall(r"\b\w+\b", f"{p2.title or ''} {' '.join(p2.h1)}".lower())
                    )
                    if t1 and t2:
                        similarity = len(t1.intersection(t2)) / len(t1.union(t2))
                        if similarity >= 0.85:
                            self.add_issue(
                                crawl_id,
                                p1.url,
                                Issue(
                                    code="duplicate_location_content",
                                    severity=Severity.HIGH,
                                    category="content",
                                    title="Duplicate location page content",
                                    description=(
                                        f"Location page content is "
                                        f"{round(similarity * 100)}% identical to {p2.url}."
                                    ),
                                    recommendation=(
                                        "Provide unique, localized content, local customer "
                                        "reviews, and distinct service details for each "
                                        "location page."
                                    ),
                                    url=p1.final_url,
                                    details={
                                        "competing_url": p2.final_url,
                                        "similarity": round(similarity, 2),
                                    },
                                ),
                            )
                            added += 1
        return added

    # ------------------------------------------------------------------
    # Page / Issue reads
    # ------------------------------------------------------------------

    def list_pages(
        self, crawl_id: str, offset: int = 0, limit: int = 100
    ) -> list[PageResult]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                """
                SELECT result_json FROM pages WHERE crawl_id = ?
                ORDER BY depth, url LIMIT ? OFFSET ?
                """,
                (crawl_id, limit, offset),
            ).fetchall()
        return [PageResult.model_validate_json(row["result_json"]) for row in rows]

    def list_issues(
        self,
        crawl_id: str,
        severity: str | None = None,
        category: str | None = None,
        offset: int = 0,
        limit: int = 200,
    ) -> list[Issue]:
        clauses = ["crawl_id = ?"]
        params: list[Any] = [crawl_id]
        if severity:
            clauses.append("severity = ?")
            params.append(severity)
        if category:
            clauses.append("category = ?")
            params.append(category)
        params.extend([limit, offset])
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT issue_json FROM issues
                WHERE {' AND '.join(clauses)}
                ORDER BY
                    CASE severity
                        WHEN 'critical' THEN 1 WHEN 'high' THEN 2
                        WHEN 'medium' THEN 3 WHEN 'low' THEN 4 ELSE 5
                    END,
                    page_url
                LIMIT ? OFFSET ?
                """,
                params,
            ).fetchall()
        return [Issue.model_validate_json(row["issue_json"]) for row in rows]

    def issue_breakdown(self, crawl_id: str) -> list[dict]:
        """Per-issue-code aggregation for scoring: code, severity, category, pages_affected, total_instances."""
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                """
                SELECT code, severity, category,
                       COUNT(DISTINCT page_url) AS pages_affected,
                       COUNT(*) AS total_instances
                FROM issues WHERE crawl_id = ?
                GROUP BY code
                ORDER BY pages_affected DESC
                """,
                (crawl_id,),
            ).fetchall()
        return [dict(row) for row in rows]  # ← was missing return + conversion

    # ------------------------------------------------------------------
    # Analysis / Enrichment / Summary
    # ------------------------------------------------------------------

    def calculate_summary(self, crawl_id: str) -> CrawlSummary:
        pages = self.list_pages(crawl_id, 0, 100_000)
        issues = self.list_issues(crawl_id, offset=0, limit=1_000_000)
        severity_counts = Counter(issue.severity.value for issue in issues)
        category_counts = Counter(issue.category for issue in issues)
        status_counts = Counter(str(page.status_code) for page in pages)
        weights = {"critical": 12, "high": 6, "medium": 3, "low": 1, "info": 0}
        scoreable_pages = [
            page for page in pages if "text/html" in page.content_type.casefold()
        ]
        denominator = max(1, len(scoreable_pages))
        penalty = sum(weights[issue.severity.value] for issue in issues) / denominator
        score = max(0, min(100, round(100 - penalty)))
        return CrawlSummary(
            crawl_id=crawl_id,
            score=score,
            pages_crawled=len(pages),
            issues_total=len(issues),
            severity_counts=dict(severity_counts),
            category_counts=dict(category_counts),
            status_counts=dict(status_counts),
        )

    def save_analysis(self, analysis: AuditAnalysis) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO audit_analyses
                    (crawl_id, analysis_json, generated_at)
                VALUES (?, ?, ?)
                """,
                (
                    analysis.crawl_id,
                    analysis.model_dump_json(),
                    analysis.generated_at,
                ),
            )

    def get_analysis(self, crawl_id: str) -> AuditAnalysis | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                """
                SELECT analysis_json FROM audit_analyses WHERE crawl_id = ?
                """,
                (crawl_id,),
            ).fetchone()
        if not row:
            return None
        return AuditAnalysis.model_validate_json(row["analysis_json"])

    def save_enrichment(self, report: EnrichmentReport) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO enrichment_reports
                    (crawl_id, report_json, generated_at)
                VALUES (?, ?, ?)
                """,
                (
                    report.crawl_id,
                    report.model_dump_json(),
                    report.generated_at,
                ),
            )

    def get_enrichment(self, crawl_id: str) -> EnrichmentReport | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                """
                SELECT report_json FROM enrichment_reports WHERE crawl_id = ?
                """,
                (crawl_id,),
            ).fetchone()
        if not row:
            return None  # ← was missing return statement
        return EnrichmentReport.model_validate_json(row["report_json"])

    # ------------------------------------------------------------------
    # Extracted contact / social data aggregation
    # ------------------------------------------------------------------

    def get_extracted_data(self, crawl_id: str) -> dict:
        """Aggregate contact, social media, phone, email, address data across all pages."""
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT final_url, result_json FROM pages WHERE crawl_id = ?",
                (crawl_id,),
            ).fetchall()

        social_links: dict[str, list[dict[str, str]]] = {}
        phones: list[dict[str, str]] = []
        emails: list[dict[str, str]] = []
        addresses: list[dict[str, str]] = []

        seen_phones: set[str] = set()
        seen_emails: set[str] = set()
        seen_social: set[str] = set()
        seen_addresses: set[str] = set()

        for row in rows:
            url = row["final_url"]
            try:
                data = json.loads(row["result_json"]).get("extracted_data", {})
            except Exception:
                continue

            for platform, links in data.get("social_links", {}).items():
                if platform not in social_links:
                    social_links[platform] = []
                for link in links:
                    if link not in seen_social:
                        seen_social.add(link)
                        social_links[platform].append({"url": link, "found_on": url})

            for p in data.get("phones", []):
                if p not in seen_phones:
                    seen_phones.add(p)
                    phones.append({"phone": p, "found_on": url})

            for e in data.get("emails", []):
                if e not in seen_emails:
                    seen_emails.add(e)
                    emails.append({"email": e, "found_on": url})

            for a in data.get("addresses", []):
                if a not in seen_addresses:
                    seen_addresses.add(a)
                    addresses.append({"address": a, "found_on": url})

        return {
            "crawl_id": crawl_id,
            "social_links": social_links,
            "phones": phones,
            "emails": emails,
            "addresses": addresses,
            "total_social_profiles": sum(len(v) for v in social_links.values()),
            "total_phones": len(phones),
            "total_emails": len(emails),
            "total_addresses": len(addresses),
        }

    # ------------------------------------------------------------------
    # CSV export
    # ------------------------------------------------------------------

    def csv_report(self, crawl_id: str) -> str:
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "URL",
                "Final URL",
                "Status",
                "Title",
                "Title Length",
                "Meta Description",
                "Meta Description Length",
                "H1 Count",
                "Word Count",
                "Images",
                "Images Missing Alt",
                "Internal Links",
                "External Links",
                "Canonical",
                "Response Time (ms)",
                "JavaScript Rendered",
                "Structured Data Types",
                "Browser Metrics",
                "Issues",
            ]
        )
        for page in self.list_pages(crawl_id, 0, 100_000):
            writer.writerow(
                [
                    page.url,
                    page.final_url,
                    page.status_code,
                    page.title or "",
                    page.title_length,
                    page.meta_description or "",
                    page.meta_description_length,
                    len(page.h1),
                    page.word_count,
                    page.images_total,
                    page.images_missing_alt,
                    len(page.internal_links),
                    len(page.external_links),
                    page.canonical or "",
                    page.response_ms,
                    page.rendered_javascript,
                    "; ".join(page.structured_data_types),
                    json.dumps(page.browser_metrics, sort_keys=True),
                    "; ".join(issue.code for issue in page.issues),
                ]
            )
        return output.getvalue()
