from __future__ import annotations

import asyncio
import time
import urllib.robotparser
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from .analyzer import analyze_page, canonicalize_link
from .browser import BrowserRenderer
from .config import Settings
from .models import CrawlCreate, Issue, PageResult, Severity
from .security import UnsafeUrlError, validate_public_url


ProgressCallback = Callable[[int, int, int], Awaitable[None]]
PageCallback = Callable[[PageResult], Awaitable[None]]


@dataclass(slots=True)
class FetchResult:
    requested_url: str
    final_url: str
    status_code: int
    content_type: str
    elapsed_ms: int
    body: bytes
    response_headers: dict[str, str] | None = None
    fetch_source: str = "direct"
    external_credits: int = 0
    rendered_javascript: bool = False
    browser_metrics: dict[str, float] | None = None
    redirect_chain: list[dict[str, object]] = field(default_factory=list)


@dataclass(slots=True)
class FallbackBudget:
    limit: int
    used: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def claim(self) -> bool:
        async with self.lock:
            if self.used >= self.limit:
                return False
            self.used += 1
            return True


class SiteCrawler:
    def __init__(self, settings: Settings):
        self.settings = settings

    async def _fetch(self, client: httpx.AsyncClient, url: str) -> FetchResult:
        requested_url = url
        current_url = url
        started = time.perf_counter()
        redirect_chain: list[dict[str, object]] = []
        for _ in range(6):
            current_url = await validate_public_url(
                current_url, self.settings.allow_private_networks
            )
            async with client.stream("GET", current_url, follow_redirects=False) as response:
                redirect_chain.append({
                    "url": current_url,
                    "status_code": response.status_code
                })
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        break
                    current_url = urljoin(current_url, location)
                    continue

                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > self.settings.max_response_bytes:
                        raise ValueError(
                            f"Response exceeds {self.settings.max_response_bytes} bytes"
                        )
                    chunks.append(chunk)
                return FetchResult(
                    requested_url=requested_url,
                    final_url=str(response.url),
                    status_code=response.status_code,
                    content_type=response.headers.get("content-type", ""),
                    elapsed_ms=round((time.perf_counter() - started) * 1000),
                    body=b"".join(chunks),
                    response_headers=dict(response.headers),
                    redirect_chain=redirect_chain,
                )
        raise ValueError("Too many redirects")

    async def _fetch_via_scrapingant(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        render_javascript: bool,
    ) -> FetchResult:
        if not self.settings.scrapingant_api_key:
            raise RuntimeError("ScrapingAnt is not configured")
        started = time.perf_counter()
        scraping_params = {
            "url": url,
            "x-api-key": self.settings.scrapingant_api_key,
            "browser": "true",
        }
        if not render_javascript:
            # ScrapingAnt's browser=false mode currently returns HTTP 500 for
            # valid requests. Page-source mode uses a browser transport without
            # executing JS (2 credits per the provider's published table).
            scraping_params["return_page_source"] = "true"
        response = await client.get(
            "https://api.scrapingant.com/v2/general",
            params=scraping_params,
            headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"},
        )
        if response.is_error:
            # Do not raise HTTPStatusError here: its message contains the
            # complete query URL, including ScrapingAnt's query-string token.
            raise RuntimeError(
                f"ScrapingAnt request failed with HTTP {response.status_code}"
            )
        target_headers = {
            name.removeprefix("ant-original-header-"): value
            for name, value in response.headers.items()
            if name.casefold().startswith("ant-original-header-")
        }
        target_status = int(
            response.headers.get("ant-page-status-code", "200")
        )
        credits = int(response.headers.get("ant-credits-cost", "0"))
        return FetchResult(
            requested_url=url,
            final_url=url,
            status_code=target_status,
            content_type=target_headers.get(
                "content-type", response.headers.get("content-type", "text/html")
            ),
            elapsed_ms=round((time.perf_counter() - started) * 1000),
            body=response.content,
            response_headers=target_headers,
            fetch_source="scrapingant",
            external_credits=credits,
            rendered_javascript=render_javascript,
        )

    async def _robots_parser(
        self, client: httpx.AsyncClient, root_url: str
    ) -> urllib.robotparser.RobotFileParser:
        parsed_url = urlsplit(root_url)
        robots_url = urlunsplit(
            (parsed_url.scheme, parsed_url.netloc, "/robots.txt", "", "")
        )
        parser = urllib.robotparser.RobotFileParser()
        parser.set_url(robots_url)
        raw_text = ""
        try:
            result = await self._fetch(client, robots_url)
            if result.status_code < 400:
                raw_text = result.body.decode("utf-8", errors="replace")
                parser.parse(raw_text.splitlines())
            else:
                parser.parse([])
        except Exception:
            parser.parse([])

        # Parse AI crawler bot rules (Item 12)
        ai_rules = {
            "gptbot": True,
            "claudebot": True,
            "perplexitybot": True,
            "google_extended": True,
            "bingbot": True,
        }
        current_agent = None
        for line in raw_text.splitlines():
            clean = line.split("#", 1)[0].strip()
            if not clean or ":" not in clean:
                continue
            k, v = clean.split(":", 1)
            key_name = k.strip().casefold()
            val_str = v.strip()
            if key_name == "user-agent":
                current_agent = val_str.casefold()
            elif key_name == "disallow" and current_agent and val_str == "/":
                if "gptbot" in current_agent:
                    ai_rules["gptbot"] = False
                elif "claudebot" in current_agent:
                    ai_rules["claudebot"] = False
                elif "perplexitybot" in current_agent:
                    ai_rules["perplexitybot"] = False
                elif "google-extended" in current_agent:
                    ai_rules["google_extended"] = False
                elif "bingbot" in current_agent:
                    ai_rules["bingbot"] = False

        setattr(parser, "ai_bot_rules", ai_rules)
        return parser

    async def _sitemap_urls(
        self,
        client: httpx.AsyncClient,
        root_url: str,
        limit: int,
        declared_sitemaps: list[str] | None = None,
    ) -> list[str]:
        candidates = list(
            dict.fromkeys(
                (declared_sitemaps or []) + [urljoin(root_url, "/sitemap.xml")]
            )
        )
        discovered: list[str] = []
        visited_sitemaps: set[str] = set()
        while candidates and len(visited_sitemaps) < 100 and len(discovered) < limit:
            sitemap_url = candidates.pop(0)
            if sitemap_url in visited_sitemaps:
                continue
            visited_sitemaps.add(sitemap_url)
            try:
                result = await self._fetch(client, sitemap_url)
                if result.status_code >= 400:
                    continue
                root = ET.fromstring(result.body)
            except (ValueError, ET.ParseError, httpx.HTTPError, UnsafeUrlError):
                continue
            locations = [
                element.text.strip()
                for element in root.iter()
                if element.tag.rsplit("}", 1)[-1] == "loc" and element.text
            ]
            if root.tag.rsplit("}", 1)[-1] == "sitemapindex":
                candidates.extend(locations)
            else:
                discovered.extend(locations[: max(0, limit - len(discovered))])
        return discovered[:limit]

    @staticmethod
    def _in_scope(url: str, start_host: str, include_subdomains: bool) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        if (
            host == start_host
            or host == f"www.{start_host}"
            or start_host == f"www.{host}"
        ):
            return True
        return include_subdomains and host.endswith(f".{start_host}")

    async def crawl(
        self,
        request: CrawlCreate,
        *,
        on_page: PageCallback,
        on_progress: ProgressCallback,
        is_cancelled: Callable[[], bool],
    ) -> None:
        start_url = await validate_public_url(
            request.url, self.settings.allow_private_networks
        )
        start_host = (urlsplit(start_url).hostname or "").lower()
        headers = {
            "User-Agent": self.settings.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        timeout = httpx.Timeout(self.settings.request_timeout_seconds)
        limits = httpx.Limits(
            max_connections=request.concurrency,
            max_keepalive_connections=request.concurrency,
        )

        async with AsyncExitStack() as stack:
            client = await stack.enter_async_context(
                httpx.AsyncClient(headers=headers, timeout=timeout, limits=limits)
            )
            renderer = None
            if request.render_javascript:
                try:
                    renderer = await stack.enter_async_context(BrowserRenderer(self.settings))
                except Exception as exc:
                    print(f"[SiteCrawler] Browser rendering unavailable, using HTTP crawler: {exc}")
                    renderer = None
            robots = (
                await self._robots_parser(client, start_url)
                if request.respect_robots_txt
                else None
            )

            seeds = [start_url]
            if request.discover_sitemap:
                seeds.extend(
                    await self._sitemap_urls(
                        client,
                        start_url,
                        request.max_pages,
                        robots.site_maps() if robots else None,
                    )
                )

            queue: asyncio.Queue[tuple[str, int]] = asyncio.Queue()
            seen: set[str] = set()
            crawled = 0
            issue_count = 0
            counter_lock = asyncio.Lock()
            fallback_budget = FallbackBudget(
                self.settings.scrapingant_max_requests_per_crawl
            )

            async def fetch_page(url: str) -> FetchResult:
                direct_error: Exception | None = None
                direct_result: FetchResult | None = None
                try:
                    direct_result = await self._fetch(client, url)
                    if direct_result.status_code not in {403, 429, 503}:
                        return direct_result
                except (httpx.HTTPError, UnsafeUrlError, ValueError) as exc:
                    direct_error = exc

                if (
                    not self.settings.scrapingant_api_key
                    or self.settings.scrapingant_max_requests_per_crawl == 0
                ):
                    if direct_result is not None:
                        return direct_result
                    assert direct_error is not None
                    raise direct_error

                if not await fallback_budget.claim():
                    if direct_result is not None:
                        return direct_result
                    assert direct_error is not None
                    raise direct_error

                try:
                    return await self._fetch_via_scrapingant(
                        client,
                        url,
                        render_javascript=request.render_javascript,
                    )
                except Exception:
                    if direct_result is not None:
                        return direct_result
                    assert direct_error is not None
                    raise direct_error

            async def enqueue(url: str, depth: int) -> None:
                normalized = canonicalize_link(start_url, url)
                if (
                    not normalized
                    or normalized in seen
                    or depth > request.max_depth
                    or len(seen) >= request.max_pages
                    or not self._in_scope(
                        normalized, start_host, request.include_subdomains
                    )
                ):
                    return
                seen.add(normalized)
                await queue.put((normalized, depth))

            for seed in seeds:
                await enqueue(seed, 0)

            async def worker() -> None:
                nonlocal crawled, issue_count
                while True:
                    url, depth = await queue.get()
                    try:
                        if is_cancelled():
                            continue
                        if robots and not robots.can_fetch(self.settings.user_agent, url):
                            page = PageResult(
                                url=url,
                                final_url=url,
                                depth=depth,
                                status_code=0,
                                content_type="robots/blocked",
                                response_ms=0,
                                size_bytes=0,
                                robots="blocked by robots.txt",
                                issues=[
                                    Issue(
                                        code="robots_blocked",
                                        severity=Severity.INFO,
                                        category="indexability",
                                        title="URL is blocked by robots.txt",
                                        description=(
                                            "The URL was discovered but the configured crawler "
                                            "is not permitted to fetch it."
                                        ),
                                        recommendation=(
                                            "Confirm the robots.txt rule is intentional. Allow "
                                            "the URL only if it should be crawled and indexed."
                                        ),
                                        url=url,
                                    )
                                ],
                            )
                            async with counter_lock:
                                crawled += 1
                                issue_count += 1
                                current_crawled = crawled
                                current_issues = issue_count
                            await on_page(page)
                            await on_progress(
                                len(seen), current_crawled, current_issues
                            )
                            continue
                        try:
                            # Probe with the HTTP client first. Browser navigation is
                            # only valid for HTML; PDFs and other downloads otherwise
                            # raise Playwright's "Download is starting" exception and
                            # were incorrectly reported as broken pages.
                            probed = await fetch_page(url)
                            if (
                                renderer
                                and probed.fetch_source == "direct"
                                and "text/html" in probed.content_type.lower()
                            ):
                                rendered = await renderer.fetch(probed.final_url)
                                fetched = FetchResult(
                                    requested_url=url,
                                    final_url=rendered.final_url,
                                    status_code=rendered.status_code,
                                    content_type=rendered.content_type,
                                    elapsed_ms=rendered.elapsed_ms,
                                    body=rendered.body,
                                    response_headers=probed.response_headers,
                                    fetch_source=probed.fetch_source,
                                    external_credits=probed.external_credits,
                                    rendered_javascript=True,
                                    browser_metrics=rendered.browser_metrics,
                                )
                            else:
                                fetched = probed
                            page = analyze_page(
                                requested_url=fetched.requested_url,
                                final_url=fetched.final_url,
                                depth=depth,
                                status_code=fetched.status_code,
                                content_type=fetched.content_type,
                                response_ms=fetched.elapsed_ms,
                                body=fetched.body,
                                rendered_javascript=fetched.rendered_javascript,
                                browser_metrics=fetched.browser_metrics,
                                response_headers=fetched.response_headers,
                                fetch_source=fetched.fetch_source,
                                external_credits=fetched.external_credits,
                                redirect_chain=fetched.redirect_chain,
                            )
                        except Exception as exc:
                            print(f"[SiteCrawler] Crawl error for {url}: {type(exc).__name__} - {exc}")
                            page = analyze_page(
                                requested_url=url,
                                final_url=url,
                                depth=depth,
                                status_code=0,
                                content_type="",
                                response_ms=0,
                                body=b"",
                            )
                            page.issues.append(
                                Issue(
                                    code="fetch_failed",
                                    severity=Severity.HIGH,
                                    category="crawlability",
                                    title="Page could not be fetched",
                                    description=str(exc)[:500],
                                    recommendation=(
                                        "Check the URL, DNS, TLS certificate and "
                                        "server availability."
                                    ),
                                    url=url,
                                )
                            )
                        async with counter_lock:
                            crawled += 1
                            issue_count += len(page.issues)
                            current_crawled = crawled
                            current_issues = issue_count
                        await on_page(page)
                        if (
                            "text/html" in page.content_type.lower()
                            and depth < request.max_depth
                        ):
                            for link in page.internal_links:
                                await enqueue(link, depth + 1)
                        await on_progress(len(seen), current_crawled, current_issues)
                    finally:
                        queue.task_done()

            workers = [
                asyncio.create_task(worker())
                for _ in range(min(request.concurrency, request.max_pages))
            ]
            await queue.join()
            for worker_task in workers:
                worker_task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
