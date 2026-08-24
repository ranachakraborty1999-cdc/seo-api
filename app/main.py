from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, StreamingResponse

from .config import settings
from .crawler import SiteCrawler
from .enrichment import ExternalAuditService
from .models import (
    AuditAnalysis,
    CompleteAuditReport,
    CrawlCreate,
    CrawlRecord,
    CrawlStatus,
    EnrichmentReport,
    EnrichmentRequest,
    Issue,
    PageResult,
    Recommendation,
    Severity,
)
from .recommendations import build_audit_analysis
from .security import UnsafeUrlError, validate_public_url
from .service import CrawlService
from .store import Store


store = Store(settings.database_path)
external_audits = ExternalAuditService(settings)
service = CrawlService(
    store,
    SiteCrawler(settings),
    settings.worker_count,
    external_audits,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await service.start()
    try:
        yield
    finally:
        await service.stop()


app = FastAPI(
    title="Compassly SEO API",
    version="0.3.0",
    description="Web-native technical SEO crawling and analysis service.",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.cors_origins),
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-User-ID"],
)


def authenticate(
    authorization: Annotated[str | None, Header()] = None,
    x_user_id: Annotated[str | None, Header()] = None,
) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer authentication is required",
        )
    if authorization.removeprefix("Bearer ").strip() != settings.api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key"
        )
    if not x_user_id or not x_user_id.strip() or len(x_user_id) > 200:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="X-User-ID is required",
        )
    return x_user_id.strip()


UserId = Annotated[str, Depends(authenticate)]


def owned_crawl(crawl_id: str, user_id: str) -> CrawlRecord:
    crawl = store.get_crawl(crawl_id, user_id)
    if not crawl:
        raise HTTPException(status_code=404, detail="Crawl not found")
    return crawl


def get_or_create_analysis(crawl: CrawlRecord) -> AuditAnalysis:
    analysis = store.get_analysis(crawl.id)
    if analysis:
        return analysis
    if crawl.status not in {CrawlStatus.COMPLETED, CrawlStatus.FINALIZING}:
        raise HTTPException(
            status_code=409,
            detail="Analysis is available after the crawl completes",
        )
    analysis = build_audit_analysis(
        crawl,
        store.calculate_summary(crawl.id),
        store.list_pages(crawl.id, 0, 100_000),
        store.list_issues(crawl.id, offset=0, limit=1_000_000),
    )
    store.save_analysis(analysis)
    return analysis


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "compassly-seo-api"}


@app.post(
    "/api/v1/projects/{project_id}/crawls",
    response_model=CrawlRecord,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_crawl(
    project_id: str, payload: CrawlCreate, user_id: UserId
) -> CrawlRecord:
    if payload.max_pages > settings.max_pages_limit:
        raise HTTPException(
            status_code=422,
            detail=f"max_pages cannot exceed {settings.max_pages_limit}",
        )
    if payload.max_depth > settings.max_depth_limit:
        raise HTTPException(
            status_code=422,
            detail=f"max_depth cannot exceed {settings.max_depth_limit}",
        )
    try:
        normalized = await validate_public_url(
            payload.url, settings.allow_private_networks
        )
    except UnsafeUrlError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    payload.url = normalized
    return await service.submit(project_id, user_id, payload)


@app.get(
    "/api/v1/projects/{project_id}/crawls", response_model=list[CrawlRecord]
)
async def list_project_crawls(
    project_id: str,
    user_id: UserId,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> list[CrawlRecord]:
    return store.list_crawls(project_id, user_id, limit)


@app.get("/api/v1/crawls/{crawl_id}", response_model=CrawlRecord)
async def get_crawl(crawl_id: str, user_id: UserId) -> CrawlRecord:
    return owned_crawl(crawl_id, user_id)


@app.delete("/api/v1/crawls/{crawl_id}", response_model=CrawlRecord)
async def cancel_crawl(crawl_id: str, user_id: UserId) -> CrawlRecord:
    crawl = owned_crawl(crawl_id, user_id)
    if crawl.status in {
        CrawlStatus.COMPLETED,
        CrawlStatus.FAILED,
        CrawlStatus.CANCELLED,
        CrawlStatus.FINALIZING,  # do not cancel a crawl that is post-processing
    }:
        return crawl
    await service.cancel(crawl_id)
    return owned_crawl(crawl_id, user_id)


@app.get("/api/v1/crawls/{crawl_id}/pages", response_model=list[PageResult])
async def get_pages(
    crawl_id: str,
    user_id: UserId,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[PageResult]:
    owned_crawl(crawl_id, user_id)
    return store.list_pages(crawl_id, offset, limit)


@app.get("/api/v1/crawls/{crawl_id}/issues", response_model=list[Issue])
async def get_issues(
    crawl_id: str,
    user_id: UserId,
    severity: Severity | None = None,
    category: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> list[Issue]:
    owned_crawl(crawl_id, user_id)
    return store.list_issues(
        crawl_id,
        severity.value if severity else None,
        category,
        offset,
        limit,
    )


@app.get("/api/v1/crawls/{crawl_id}/summary")
async def get_summary(crawl_id: str, user_id: UserId):
    owned_crawl(crawl_id, user_id)
    return store.calculate_summary(crawl_id)


@app.get("/api/v1/crawls/{crawl_id}/issue-breakdown")
async def get_issue_breakdown(crawl_id: str, user_id: UserId):
    owned_crawl(crawl_id, user_id)
    return store.issue_breakdown(crawl_id)


@app.get("/api/v1/crawls/{crawl_id}/extracted-data")
async def get_extracted_data(crawl_id: str, user_id: UserId):
    owned_crawl(crawl_id, user_id)
    return store.get_extracted_data(crawl_id)


@app.get(
    "/api/v1/crawls/{crawl_id}/analysis",
    response_model=AuditAnalysis,
)
async def get_analysis(crawl_id: str, user_id: UserId) -> AuditAnalysis:
    return get_or_create_analysis(owned_crawl(crawl_id, user_id))


@app.get(
    "/api/v1/crawls/{crawl_id}/recommendations",
    response_model=list[Recommendation],
)
async def get_recommendations(
    crawl_id: str, user_id: UserId
) -> list[Recommendation]:
    return get_or_create_analysis(
        owned_crawl(crawl_id, user_id)
    ).recommendations


@app.get(
    "/api/v1/crawls/{crawl_id}/task-proposals",
    response_model=list[Recommendation],
)
async def get_task_proposals(
    crawl_id: str, user_id: UserId
) -> list[Recommendation]:
    return get_or_create_analysis(
        owned_crawl(crawl_id, user_id)
    ).recommendations


@app.get(
    "/api/v1/crawls/{crawl_id}/enrichment",
    response_model=EnrichmentReport,
)
async def get_enrichment(
    crawl_id: str, user_id: UserId
) -> EnrichmentReport:
    owned_crawl(crawl_id, user_id)
    report = store.get_enrichment(crawl_id)
    if not report:
        raise HTTPException(
            status_code=404,
            detail="No enrichment report exists for this crawl",
        )
    return report


@app.post(
    "/api/v1/crawls/{crawl_id}/enrichment",
    response_model=EnrichmentReport,
)
async def run_enrichment(
    crawl_id: str,
    payload: EnrichmentRequest,
    user_id: UserId,
) -> EnrichmentReport:
    crawl = owned_crawl(crawl_id, user_id)
    if crawl.status != CrawlStatus.COMPLETED:
        raise HTTPException(
            status_code=409,
            detail="External enrichment requires a completed crawl",
        )
    report = await external_audits.collect(crawl, payload, store.list_pages(crawl_id, 0, 100_000))
    store.save_enrichment(report)
    return report


@app.get(
    "/api/v1/crawls/{crawl_id}/complete-report",
    response_model=CompleteAuditReport,
)
async def get_complete_report(
    crawl_id: str, user_id: UserId
) -> CompleteAuditReport:
    crawl = owned_crawl(crawl_id, user_id)
    return CompleteAuditReport(
        crawl=crawl,
        summary=store.calculate_summary(crawl_id),
        analysis=get_or_create_analysis(crawl),
        enrichment=store.get_enrichment(crawl_id),
    )


@app.get("/api/v1/crawls/{crawl_id}/report.csv")
async def download_csv(crawl_id: str, user_id: UserId) -> PlainTextResponse:
    owned_crawl(crawl_id, user_id)
    return PlainTextResponse(
        store.csv_report(crawl_id),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="crawl-{crawl_id}.csv"'
        },
    )


@app.get("/api/v1/crawls/{crawl_id}/events")
async def crawl_events(
    request: Request, crawl_id: str, user_id: UserId
) -> StreamingResponse:
    owned_crawl(crawl_id, user_id)

    async def stream():
        previous = ""
        while True:
            if await request.is_disconnected():
                return
            crawl = owned_crawl(crawl_id, user_id)
            serialized = crawl.model_dump_json()
            if serialized != previous:
                yield f"event: crawl\ndata: {serialized}\n\n"
                previous = serialized
            # Stream closes only on terminal states.
            # FINALIZING is NOT terminal — keep the stream open so the client
            # can display "Finalizing results…" until COMPLETED arrives.
            if crawl.status in {
                CrawlStatus.COMPLETED,
                CrawlStatus.FAILED,
                CrawlStatus.CANCELLED,
            }:
                return
            await service.wait_for_change(crawl_id)
            await asyncio.sleep(0)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
