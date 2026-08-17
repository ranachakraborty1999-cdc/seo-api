from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True, slots=True)
class Settings:
    database_path: Path
    api_key: str
    cors_origins: tuple[str, ...]
    worker_count: int
    max_pages_limit: int
    max_depth_limit: int
    request_timeout_seconds: float
    max_response_bytes: int
    user_agent: str
    allow_private_networks: bool
    browser_navigation_timeout_seconds: float
    pagespeed_api_key: str | None
    gsc_access_token: str | None
    google_oauth_client_id: str | None
    google_oauth_client_secret: str | None
    google_oauth_refresh_token: str | None
    bing_webmaster_api_key: str | None
    google_ads_access_token: str | None
    google_ads_developer_token: str | None
    google_ads_customer_id: str | None
    google_ads_login_customer_id: str | None
    google_ads_api_version: str
    external_api_timeout_seconds: float
    scrapingant_api_key: str | None
    scrapingant_max_requests_per_crawl: int

    @classmethod
    def from_env(cls) -> "Settings":
        for env_path in [Path(".env"), Path(".env.local"), Path("../.env"), Path("../.env.local")]:
            if env_path.exists():
                for line in env_path.read_text(encoding="utf-8").splitlines():
                    if "=" in line and not line.lstrip().startswith("#"):
                        k, v = line.split("=", 1)
                        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

        origins = os.getenv("CORS_ORIGINS", "http://localhost:3000")
        return cls(
            database_path=Path(os.getenv("DATABASE_PATH", "./data/compassly_seo.db")),
            api_key=os.getenv("SEO_API_KEY", "development-only-change-me"),
            cors_origins=tuple(
                origin.strip() for origin in origins.split(",") if origin.strip()
            ),
            worker_count=max(1, int(os.getenv("CRAWL_WORKERS", "2"))),
            max_pages_limit=max(1, int(os.getenv("MAX_PAGES_LIMIT", "600"))),
            max_depth_limit=max(0, int(os.getenv("MAX_DEPTH_LIMIT", "10"))),
            request_timeout_seconds=max(
                1.0, float(os.getenv("REQUEST_TIMEOUT_SECONDS", "20"))
            ),
            max_response_bytes=max(
                1024, int(os.getenv("MAX_RESPONSE_BYTES", "5242880"))
            ),
            user_agent=os.getenv(
                "CRAWLER_USER_AGENT",
                "CompasslyBot/0.1 (+https://compassly.example/bot)",
            ),
            allow_private_networks=_as_bool(
                os.getenv("ALLOW_PRIVATE_NETWORKS"), False
            ),
            browser_navigation_timeout_seconds=max(
                5.0, float(os.getenv("BROWSER_NAVIGATION_TIMEOUT_SECONDS", "30"))
            ),
            pagespeed_api_key=os.getenv("PAGESPEED_API_KEY") or None,
            gsc_access_token=os.getenv("GSC_ACCESS_TOKEN") or None,
            google_oauth_client_id=(
                os.getenv("GOOGLE_OAUTH_CLIENT_ID") or None
            ),
            google_oauth_client_secret=(
                os.getenv("GOOGLE_OAUTH_CLIENT_SECRET") or None
            ),
            google_oauth_refresh_token=(
                os.getenv("GOOGLE_OAUTH_REFRESH_TOKEN") or None
            ),
            bing_webmaster_api_key=os.getenv("BING_WEBMASTER_API_KEY") or None,
            google_ads_access_token=(
                os.getenv("GOOGLE_ADS_ACCESS_TOKEN") or None
            ),
            google_ads_developer_token=(
                os.getenv("GOOGLE_ADS_DEVELOPER_TOKEN") or None
            ),
            google_ads_customer_id=(
                os.getenv("GOOGLE_ADS_CUSTOMER_ID") or None
            ),
            google_ads_login_customer_id=(
                os.getenv("GOOGLE_ADS_LOGIN_CUSTOMER_ID") or None
            ),
            google_ads_api_version=os.getenv(
                "GOOGLE_ADS_API_VERSION", "v25"
            ).strip(),
            external_api_timeout_seconds=max(
                5.0, float(os.getenv("EXTERNAL_API_TIMEOUT_SECONDS", "60"))
            ),
            scrapingant_api_key=os.getenv("SCRAPINGANT_API_KEY") or None,
            scrapingant_max_requests_per_crawl=max(
                0, int(os.getenv("SCRAPINGANT_MAX_REQUESTS_PER_CRAWL", "20"))
            ),
        )


settings = Settings.from_env()
