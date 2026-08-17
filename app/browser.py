from __future__ import annotations

import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .config import Settings
from .security import UnsafeUrlError, validate_public_url


@dataclass(slots=True)
class RenderedPage:
    requested_url: str
    final_url: str
    status_code: int
    content_type: str
    elapsed_ms: int
    body: bytes
    browser_metrics: dict[str, float] = field(default_factory=dict)


METRICS_INIT_SCRIPT = """
(() => {
  window.__compasslyVitals = { lcp_ms: 0, cls: 0 };
  try {
    new PerformanceObserver((list) => {
      const entries = list.getEntries();
      const last = entries[entries.length - 1];
      if (last) window.__compasslyVitals.lcp_ms = last.startTime;
    }).observe({type: 'largest-contentful-paint', buffered: true});
  } catch (_) {}
  try {
    let cls = 0;
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        if (!entry.hadRecentInput) cls += entry.value;
      }
      window.__compasslyVitals.cls = cls;
    }).observe({type: 'layout-shift', buffered: true});
  } catch (_) {}
})();
"""


class BrowserRenderer:
    """Optional Chromium renderer with per-request public-network validation."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._playwright = None
        self._browser = None
        self._context = None

    async def __aenter__(self) -> "BrowserRenderer":
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError(
                "JavaScript rendering requires the browser extra and Chromium: "
                "pip install -e '.[browser]' && playwright install chromium"
            ) from exc

        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(
            headless=True,
            args=["--disable-dev-shm-usage"],
        )
        self._context = await self._browser.new_context(
            user_agent=self.settings.user_agent,
            ignore_https_errors=False,
        )
        await self._context.add_init_script(METRICS_INIT_SCRIPT)

        async def guard_route(route) -> None:
            resource_url = route.request.url
            scheme = urlsplit(resource_url).scheme
            if scheme in {"data", "blob", "about"}:
                await route.continue_()
                return
            try:
                await validate_public_url(
                    resource_url, self.settings.allow_private_networks
                )
            except (UnsafeUrlError, ValueError):
                await route.abort("blockedbyclient")
                return
            await route.continue_()

        await self._context.route("**/*", guard_route)
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._context:
            await self._context.close()
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()

    async def fetch(self, url: str) -> RenderedPage:
        if not self._context:
            raise RuntimeError("Browser renderer has not been started")
        requested_url = await validate_public_url(
            url, self.settings.allow_private_networks
        )
        page = await self._context.new_page()
        started = time.perf_counter()
        try:
            response = await page.goto(
                requested_url,
                wait_until="domcontentloaded",
                timeout=round(
                    self.settings.browser_navigation_timeout_seconds * 1000
                ),
            )
            try:
                await page.wait_for_load_state("networkidle", timeout=5_000)
            except Exception:
                pass
            await page.wait_for_timeout(500)
            html = await page.content()
            metrics = await page.evaluate(
                """() => {
                  const nav = performance.getEntriesByType('navigation')[0] || {};
                  const paints = Object.fromEntries(
                    performance.getEntriesByType('paint').map(
                      (entry) => [entry.name, entry.startTime]
                    )
                  );
                  const vitals = window.__compasslyVitals || {};
                  return {
                    ttfb_ms: Number(nav.responseStart || 0),
                    dom_content_loaded_ms: Number(nav.domContentLoadedEventEnd || 0),
                    load_ms: Number(nav.loadEventEnd || 0),
                    fcp_ms: Number(paints['first-contentful-paint'] || 0),
                    lcp_ms: Number(vitals.lcp_ms || 0),
                    cls: Number(vitals.cls || 0)
                  };
                }"""
            )
            headers = await response.all_headers() if response else {}
            return RenderedPage(
                requested_url=requested_url,
                final_url=page.url,
                status_code=response.status if response else 200,
                content_type=headers.get("content-type", "text/html"),
                elapsed_ms=round((time.perf_counter() - started) * 1000),
                body=html.encode("utf-8"),
                browser_metrics={
                    key: round(float(value), 3)
                    for key, value in metrics.items()
                    if isinstance(value, (int, float))
                },
            )
        finally:
            await page.close()
