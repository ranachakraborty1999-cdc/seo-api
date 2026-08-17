from __future__ import annotations

import asyncio
import uuid
from collections import defaultdict
from datetime import datetime, timezone

from .crawler import SiteCrawler
from .enrichment import ExternalAuditService
from .models import (
    CrawlCreate,
    CrawlRecord,
    CrawlStatus,
    EnrichmentRequest,
    utc_now,
)
from .recommendations import build_audit_analysis
from .store import Store

# Heartbeat interval while a crawl is in RUNNING state.
_HEARTBEAT_INTERVAL = 30  # seconds


class CrawlService:
    def __init__(
        self,
        store: Store,
        crawler: SiteCrawler,
        worker_count: int,
        external_audits: ExternalAuditService | None = None,
    ):
        self.store = store
        self.crawler = crawler
        self.worker_count = worker_count
        self.external_audits = external_audits
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.workers: list[asyncio.Task[None]] = []
        self.cancelled: set[str] = set()
        self.events: dict[str, asyncio.Condition] = defaultdict(asyncio.Condition)

    async def start(self) -> None:
        if self.workers:
            return
        # Re-queue crawls that survived a service restart with a fresh heartbeat.
        for crawl_id in self.store.list_recoverable_crawl_ids():
            self.store.update_crawl(crawl_id, status=CrawlStatus.QUEUED)
            await self.queue.put(crawl_id)
        self.workers = [
            asyncio.create_task(self._worker(), name=f"crawl-worker-{index}")
            for index in range(self.worker_count)
        ]

    async def stop(self) -> None:
        for worker in self.workers:
            worker.cancel()
        await asyncio.gather(*self.workers, return_exceptions=True)
        self.workers.clear()

    async def submit(
        self, project_id: str, user_id: str, request: CrawlCreate
    ) -> CrawlRecord:
        crawl = CrawlRecord(
            id=str(uuid.uuid4()),
            project_id=project_id,
            user_id=user_id,
            url=request.url,
            status=CrawlStatus.QUEUED,
            options=request.model_dump(),
            created_at=utc_now(),
        )
        self.store.create_crawl(crawl)
        await self.queue.put(crawl.id)
        await self._notify(crawl.id)
        return crawl

    async def cancel(self, crawl_id: str) -> None:
        self.cancelled.add(crawl_id)
        crawl = self.store.get_crawl(crawl_id)
        # Do not cancel a crawl that is already in FINALIZING — let it finish.
        if crawl and crawl.status in {CrawlStatus.QUEUED, CrawlStatus.RUNNING}:
            self.store.update_crawl(
                crawl_id,
                status=CrawlStatus.CANCELLED,
                completed_at=utc_now(),
            )
        await self._notify(crawl_id)

    async def wait_for_change(self, crawl_id: str, timeout: float = 15.0) -> None:
        condition = self.events[crawl_id]
        async with condition:
            try:
                await asyncio.wait_for(condition.wait(), timeout)
            except TimeoutError:
                pass

    async def _notify(self, crawl_id: str) -> None:
        condition = self.events[crawl_id]
        async with condition:
            condition.notify_all()

    async def _worker(self) -> None:
        while True:
            crawl_id = await self.queue.get()
            try:
                await self._execute(crawl_id)
            finally:
                self.queue.task_done()

    async def _heartbeat_loop(self, crawl_id: str, stop_event: asyncio.Event) -> None:
        """Write a heartbeat every _HEARTBEAT_INTERVAL seconds until stop_event is set."""
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(
                    asyncio.shield(stop_event.wait()), timeout=_HEARTBEAT_INTERVAL
                )
            except asyncio.TimeoutError:
                pass
            if not stop_event.is_set():
                self.store.write_heartbeat(crawl_id)

    async def _execute(self, crawl_id: str) -> None:
        crawl = self.store.get_crawl(crawl_id)
        if not crawl or crawl_id in self.cancelled:
            return

        # ----------------------------------------------------------------
        # Guard: if already finalized, skip (idempotency)
        # ----------------------------------------------------------------
        if self.store.is_finalized(crawl_id):
            return

        self.store.update_crawl(
            crawl_id,
            status=CrawlStatus.RUNNING,
            started_at=utc_now(),
            error=None,
            heartbeat_at=utc_now(),
        )
        await self._notify(crawl_id)

        request = CrawlCreate.model_validate(crawl.options)

        async def on_page(page) -> None:
            self.store.save_page(crawl_id, page)

        async def on_progress(discovered: int, crawled: int, issues: int) -> None:
            self.store.update_crawl(
                crawl_id,
                pages_discovered=discovered,
                pages_crawled=crawled,
                issues_found=issues,
            )
            await self._notify(crawl_id)

        stop_heartbeat = asyncio.Event()
        heartbeat_task = asyncio.create_task(
            self._heartbeat_loop(crawl_id, stop_heartbeat),
            name=f"heartbeat-{crawl_id[:8]}",
        )

        try:
            await self.crawler.crawl(
                request,
                on_page=on_page,
                on_progress=on_progress,
                is_cancelled=lambda: crawl_id in self.cancelled,
            )

            if crawl_id in self.cancelled:
                self.store.update_crawl(
                    crawl_id,
                    status=CrawlStatus.CANCELLED,
                    completed_at=utc_now(),
                )
                return

            # ----------------------------------------------------------------
            # Transition to FINALIZING so SSE clients can show "Finalizing…"
            # without closing the stream.
            # ----------------------------------------------------------------
            self.store.update_crawl(crawl_id, status=CrawlStatus.FINALIZING)
            await self._notify(crawl_id)

            await self._finalize(crawl_id, crawl, request)

        except Exception as exc:
            self.store.update_crawl(
                crawl_id,
                status=CrawlStatus.FAILED,
                error=str(exc)[:1000],
                completed_at=utc_now(),
            )
        finally:
            stop_heartbeat.set()
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except asyncio.CancelledError:
                pass
            await self._notify(crawl_id)

    async def _finalize(
        self, crawl_id: str, crawl: CrawlRecord, request: CrawlCreate
    ) -> None:
        """
        Resumable, idempotent finalization pipeline.

        Each step is guarded by :meth:`Store.get_finalization_step` so that
        if the service crashes mid-finalization and the crawl is re-queued,
        completed steps are not repeated.

        Steps (in order):
            none       → sitewide_issues
            sitewide_issues → analysis_built
            analysis_built  → enrichment_done  (or skipped if not applicable)
            enrichment_done → completed
        """
        step = self.store.get_finalization_step(crawl_id)

        if step == "none":
            self.store.add_sitewide_issues(crawl_id, crawl.url)
            self.store.set_finalization_step(crawl_id, "sitewide_issues")
            step = "sitewide_issues"

        summary = self.store.calculate_summary(crawl_id)

        if step == "sitewide_issues":
            analysis = build_audit_analysis(
                crawl,
                summary,
                self.store.list_pages(crawl_id, 0, 100_000),
                self.store.list_issues(crawl_id, offset=0, limit=1_000_000),
            )
            self.store.save_analysis(analysis)
            self.store.set_finalization_step(crawl_id, "analysis_built")
            step = "analysis_built"

        if step == "analysis_built":
            needs_enrichment = self.external_audits and any(
                (
                    request.run_pagespeed,
                    request.collect_search_console,
                    request.collect_backlinks,
                    request.collect_keyword_metrics,
                    request.collect_rankings,
                )
            )
            if needs_enrichment:
                enrichment = await self.external_audits.collect(  # type: ignore[union-attr]
                    crawl,
                    EnrichmentRequest(
                        run_pagespeed=request.run_pagespeed,
                        collect_search_console=request.collect_search_console,
                        collect_backlinks=request.collect_backlinks,
                        collect_keyword_metrics=request.collect_keyword_metrics,
                        collect_rankings=request.collect_rankings,
                        target_keywords=request.target_keywords,
                        search_console_site_url=request.search_console_site_url,
                        location_code=request.location_code,
                        google_ads_language_constant=request.google_ads_language_constant,
                    ),
                )
                self.store.save_enrichment(enrichment)
            self.store.set_finalization_step(crawl_id, "enrichment_done")
            step = "enrichment_done"

        if step == "enrichment_done":
            now = utc_now()
            self.store.update_crawl(
                crawl_id,
                status=CrawlStatus.COMPLETED,
                pages_crawled=summary.pages_crawled,
                issues_found=summary.issues_total,
                score=summary.score,
                completed_at=now,
                finalized_at=now,
                finalization_step="completed",
            )
