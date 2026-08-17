from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass

from .analyzer import canonical_identity
from .models import (
    AuditAnalysis,
    CrawlRecord,
    CrawlSummary,
    Effort,
    Impact,
    Issue,
    PageResult,
    Priority,
    Recommendation,
    Severity,
    utc_now,
)


@dataclass(frozen=True, slots=True)
class RecommendationRule:
    why_it_matters: str
    how_to_fix: tuple[str, ...]
    verification: str
    impact: Impact
    effort: Effort
    confidence: float = 1.0
    title: str | None = None


RULES: dict[str, RecommendationRule] = {
    "http_error": RecommendationRule(
        "Error responses prevent users and search engines from accessing content.",
        (
            "Restore pages that should exist.",
            "Redirect removed pages to the closest relevant replacement.",
            "Update internal links so they point directly to working URLs.",
        ),
        "Re-crawl and confirm every affected URL returns the intended 2xx response.",
        Impact.HIGH,
        Effort.MEDIUM,
    ),
    "fetch_failed": RecommendationRule(
        "Unreachable pages cannot be evaluated or reliably accessed by search engines.",
        (
            "Check DNS, TLS certificates, server availability and firewall rules.",
            "Confirm the URL is publicly reachable without authentication.",
            "Retry the crawl after the underlying network problem is resolved.",
        ),
        "Open each affected URL from an external network and then re-crawl it.",
        Impact.HIGH,
        Effort.MEDIUM,
    ),
    "redirect": RecommendationRule(
        "Unnecessary redirects consume crawl time and add latency.",
        (
            "Update internal links to use the final destination URL.",
            "Remove redirect chains and loops.",
            "Keep a single redirect only where the old URL still needs to work.",
        ),
        "Re-crawl and confirm internal links resolve directly without intermediate hops.",
        Impact.MEDIUM,
        Effort.EASY,
    ),
    "title_missing": RecommendationRule(
        "A missing title makes the page topic unclear in search results and browser tabs.",
        (
            "Write a unique title that accurately describes the page.",
            "Place the primary topic early without keyword stuffing.",
            "Keep the title concise enough to display clearly in search results.",
        ),
        "Re-crawl and confirm the page has one non-empty, unique title.",
        Impact.HIGH,
        Effort.EASY,
    ),
    "title_short": RecommendationRule(
        "A very short title may not communicate the page topic or value clearly.",
        (
            "Expand the title with the page's distinguishing topic or benefit.",
            "Keep the wording natural and specific.",
            "Avoid repeating the same site name unnecessarily.",
        ),
        "Re-crawl and confirm the title is descriptive and approximately 30-60 characters.",
        Impact.MEDIUM,
        Effort.EASY,
    ),
    "title_long": RecommendationRule(
        "Long titles can be truncated and may obscure the most important terms.",
        (
            "Move the essential topic toward the beginning.",
            "Remove repetitive branding and filler.",
            "Keep each page title unique.",
        ),
        "Re-crawl and confirm the title is concise and approximately 30-60 characters.",
        Impact.MEDIUM,
        Effort.EASY,
    ),
    "duplicate_title": RecommendationRule(
        "Duplicate titles make it harder to distinguish pages and their search intent.",
        (
            "Choose one primary intent for each affected page.",
            "Write a distinct title that reflects that page's unique content.",
            "Consolidate or canonicalize pages that serve the same intent.",
        ),
        "Re-crawl and confirm no indexable pages share the same title.",
        Impact.HIGH,
        Effort.MEDIUM,
    ),
    "meta_description_missing": RecommendationRule(
        "A missing description gives search engines less guidance when creating snippets.",
        (
            "Write a unique, accurate summary for each important page.",
            "Include the page's main value or outcome.",
            "Avoid generic descriptions reused across the site.",
        ),
        "Re-crawl and confirm every affected page has a unique meta description.",
        Impact.HIGH,
        Effort.EASY,
    ),
    "meta_description_short": RecommendationRule(
        "A short description may not communicate enough context to searchers.",
        (
            "Add a useful supporting detail or benefit.",
            "Keep the summary accurate to the visible page content.",
            "Avoid padding it with repeated keywords.",
        ),
        "Re-crawl and review the resulting descriptions in a search-snippet preview.",
        Impact.LOW,
        Effort.EASY,
    ),
    "meta_description_long": RecommendationRule(
        "An overly long description is likely to be truncated in search results.",
        (
            "Lead with the most useful information.",
            "Remove repetition and nonessential wording.",
            "Keep the description concise while preserving its meaning.",
        ),
        "Re-crawl and confirm affected descriptions are no longer excessively long.",
        Impact.MEDIUM,
        Effort.EASY,
    ),
    "duplicate_meta_description": RecommendationRule(
        "Repeated descriptions make distinct pages appear interchangeable in search results.",
        (
            "Write a description specific to each page's intent.",
            "Consolidate pages that do not provide distinct value.",
            "Canonicalize intentional duplicates.",
        ),
        "Re-crawl and confirm indexable pages have distinct descriptions.",
        Impact.MEDIUM,
        Effort.MEDIUM,
    ),
    "h1_missing": RecommendationRule(
        "A clear primary heading helps users and search engines understand the page.",
        (
            "Add one visible H1 that describes the main page topic.",
            "Keep the site name or logo outside the article's primary heading.",
            "Make the H1 consistent with the title without copying it mechanically.",
        ),
        "Re-crawl and confirm one meaningful H1 is present.",
        Impact.HIGH,
        Effort.EASY,
    ),
    "h1_multiple": RecommendationRule(
        "Multiple primary headings can make the document hierarchy less clear.",
        (
            "Select one heading as the page's primary H1.",
            "Convert supporting headings to H2 or H3.",
            "Keep the hierarchy logical and sequential.",
        ),
        "Re-crawl and confirm the page has one primary H1.",
        Impact.MEDIUM,
        Effort.EASY,
    ),
    "canonical_missing": RecommendationRule(
        "Without a canonical, duplicate URL variations can compete for indexing signals.",
        (
            "Add a self-referencing canonical to unique indexable pages.",
            "Point intentional duplicates to the preferred URL.",
            "Ensure the canonical destination returns 200 and is indexable.",
        ),
        "Re-crawl and confirm each indexable HTML page declares the intended canonical.",
        Impact.HIGH,
        Effort.EASY,
    ),
    "canonical_http": RecommendationRule(
        "An HTTP canonical conflicts with the secure HTTPS page users and crawlers access.",
        (
            "Change the canonical scheme from HTTP to HTTPS.",
            "Confirm the HTTPS canonical returns 200 without redirecting.",
            "Use HTTPS consistently in sitemaps and internal links.",
        ),
        "Re-crawl and confirm canonical_http is absent from all HTTPS pages.",
        Impact.HIGH,
        Effort.EASY,
        title="Update HTTP canonical URLs to HTTPS",
    ),
    "canonical_cross_domain": RecommendationRule(
        "A cross-domain canonical can transfer indexing preference away from this site.",
        (
            "Confirm the external canonical is intentional.",
            "Use a same-domain canonical when this page should rank independently.",
            "Ensure both sites agree on the preferred version.",
        ),
        "Re-crawl and manually verify every remaining cross-domain canonical is intentional.",
        Impact.HIGH,
        Effort.MEDIUM,
    ),
    "noindex": RecommendationRule(
        "Noindex prevents the page from appearing in search results.",
        (
            "Confirm the page should be excluded from search.",
            "Remove noindex from pages intended to rank.",
            "Keep excluded pages out of XML sitemaps.",
        ),
        "Inspect the final robots directive and confirm it matches the indexing decision.",
        Impact.HIGH,
        Effort.EASY,
        confidence=0.8,
    ),
    "orphan_page": RecommendationRule(
        "Pages without internal links are harder for users and crawlers to discover.",
        (
            "Link from relevant navigation, category or contextual content.",
            "Use descriptive anchor text.",
            "Remove the page from the sitemap if it should not be indexed.",
        ),
        "Re-crawl and confirm each intended page receives at least one relevant internal link.",
        Impact.HIGH,
        Effort.MEDIUM,
    ),
    "thin_content": RecommendationRule(
        "Very limited visible content may not fully satisfy the page's intended query.",
        (
            "Confirm the page has a clear purpose that requires indexing.",
            "Add genuinely useful detail, examples or answers where needed.",
            "Consolidate pages that cannot provide distinct value.",
        ),
        "Review the page against its intent, then re-crawl to confirm the content is substantive.",
        Impact.MEDIUM,
        Effort.HARD,
        confidence=0.8,
    ),
    "image_alt_missing": RecommendationRule(
        "Missing alt attributes reduce accessibility and image context.",
        (
            "Add concise descriptive alt text to meaningful images.",
            "Use an explicit empty alt attribute for decorative images.",
            "Avoid stuffing keywords into alt text.",
        ),
        "Re-crawl and confirm every image has an appropriate alt attribute.",
        Impact.MEDIUM,
        Effort.EASY,
    ),
    "mixed_content": RecommendationRule(
        "Loading active resources over HTTP weakens an otherwise secure HTTPS page.",
        (
            "Load scripts, stylesheets, images, media and frames over HTTPS.",
            "Remove resources whose origins do not support HTTPS.",
            "Add automated browser checks to prevent mixed content returning.",
        ),
        "Re-crawl and confirm no active HTTP resources load on HTTPS pages.",
        Impact.HIGH,
        Effort.EASY,
        title="Remove active mixed content",
    ),
    "insecure_http_link": RecommendationRule(
        "HTTP hyperlinks can send visitors through an avoidable insecure hop.",
        (
            "Change links to HTTPS when the destination supports it.",
            "Leave HTTP only when the destination genuinely has no HTTPS service.",
            "Prioritize internal and high-traffic external links.",
        ),
        "Re-crawl and review any remaining HTTP hyperlinks manually.",
        Impact.LOW,
        Effort.EASY,
    ),
    "insecure_form_action": RecommendationRule(
        "Submitting a form over HTTP can expose user-entered information.",
        (
            "Change the form action to HTTPS.",
            "Confirm the receiving endpoint has a valid TLS certificate.",
            "Test the complete submission flow after deployment.",
        ),
        "Submit the form in a browser and confirm every request remains on HTTPS.",
        Impact.HIGH,
        Effort.EASY,
    ),
    "lcp_slow": RecommendationRule(
        "Slow Largest Contentful Paint delays the page's main visible content.",
        (
            "Identify the LCP element in Chrome DevTools or Lighthouse.",
            "Preload and optimize the LCP image or font where appropriate.",
            "Reduce server latency and render-blocking resources.",
        ),
        "Repeat mobile and desktop measurements and target LCP at or below 2.5 seconds.",
        Impact.HIGH,
        Effort.HARD,
    ),
    "cls_high": RecommendationRule(
        "Unexpected layout movement damages usability and Core Web Vitals.",
        (
            "Reserve width and height for images, advertisements and embeds.",
            "Avoid injecting banners above existing content.",
            "Use stable font loading and animation techniques.",
        ),
        "Repeat browser measurements and target CLS at or below 0.1.",
        Impact.HIGH,
        Effort.MEDIUM,
    ),
    "fcp_slow": RecommendationRule(
        "Slow First Contentful Paint delays the first visible response to navigation.",
        (
            "Inline or prioritize critical styles.",
            "Defer noncritical scripts and styles.",
            "Improve caching, compression and server delivery.",
        ),
        "Repeat browser measurements and target FCP at or below 1.8 seconds.",
        Impact.MEDIUM,
        Effort.MEDIUM,
    ),
    "ttfb_slow": RecommendationRule(
        "Slow Time to First Byte delays every subsequent rendering milestone.",
        (
            "Cache server-rendered responses at the edge.",
            "Profile database and application execution.",
            "Review hosting location and upstream network latency.",
        ),
        "Measure repeatedly from representative regions and target TTFB below 800 ms.",
        Impact.HIGH,
        Effort.HARD,
    ),
    "viewport_missing": RecommendationRule(
        "Without a viewport declaration, pages may render poorly on mobile devices.",
        (
            "Add a responsive viewport meta tag.",
            "Test the page at common mobile widths.",
            "Resolve horizontal scrolling and unreadable text.",
        ),
        "Re-crawl and test the page using a mobile viewport.",
        Impact.HIGH,
        Effort.EASY,
    ),
    "language_missing": RecommendationRule(
        "A document language helps assistive technology and language targeting.",
        (
            "Add the correct lang attribute to the html element.",
            "Use a valid language or language-region code.",
            "Keep the value consistent with the visible content.",
        ),
        "Re-crawl and confirm every HTML document declares the correct language.",
        Impact.LOW,
        Effort.EASY,
    ),
    "slow_response": RecommendationRule(
        "Slow responses delay rendering and consume crawl resources.",
        (
            "Measure the endpoint repeatedly before drawing conclusions.",
            "Inspect server, database, cache and network latency.",
            "Cache expensive responses and remove avoidable backend work.",
        ),
        "Repeat the measurement and confirm server response time remains below two seconds.",
        Impact.HIGH,
        Effort.HARD,
        confidence=0.8,
    ),
    "large_html": RecommendationRule(
        "Very large HTML documents increase transfer, parsing and rendering work.",
        (
            "Remove unnecessary markup and embedded state.",
            "Paginate or lazy-load nonessential content.",
            "Compress responses and avoid embedding oversized data.",
        ),
        "Re-crawl and confirm the HTML response is below the configured size threshold.",
        Impact.MEDIUM,
        Effort.MEDIUM,
    ),
    "structured_data_invalid": RecommendationRule(
        "Invalid JSON-LD cannot be trusted by search engines or AI systems as entity evidence.",
        (
            "Validate every JSON-LD block as JSON.",
            "Correct schema properties and types without inventing facts.",
            "Test the deployed page with a structured-data validator.",
        ),
        "Re-crawl and confirm every JSON-LD block parses successfully.",
        Impact.HIGH,
        Effort.EASY,
    ),
    "structured_data_missing": RecommendationRule(
        "Accurate homepage entity markup helps machines connect the site to its owner and purpose.",
        (
            "Add Organization or Person markup that matches visible identity information.",
            "Add WebSite markup and a stable canonical URL.",
            "Include only verifiable names, URLs, profiles and contact details.",
        ),
        "Re-crawl and confirm valid identity and WebSite JSON-LD is detected.",
        Impact.MEDIUM,
        Effort.EASY,
    ),
    "identity_schema_missing": RecommendationRule(
        "Generic schema alone does not clearly identify the organization or person behind the site.",
        (
            "Add the appropriate Organization, Person or LocalBusiness entity.",
            "Connect verified profiles with sameAs where appropriate.",
            "Keep schema values consistent with visible page content.",
        ),
        "Re-crawl and confirm a valid identity entity is detected on the homepage.",
        Impact.MEDIUM,
        Effort.EASY,
    ),
    "open_graph_incomplete": RecommendationRule(
        "Incomplete Open Graph data can produce weak or incorrect shared-link previews.",
        (
            "Add og:title, og:description, og:url and og:image.",
            "Use an accessible absolute image URL with suitable dimensions.",
            "Keep preview text consistent with the destination page.",
        ),
        "Re-crawl and confirm all four core Open Graph values are present.",
        Impact.LOW,
        Effort.EASY,
    ),
    "twitter_card_missing": RecommendationRule(
        "A Twitter/X card declaration gives the platform clear instructions for link previews.",
        (
            "Add twitter:card with an appropriate card type.",
            "Provide title, description and image overrides when Open Graph values are unsuitable.",
        ),
        "Re-crawl and preview the page with the intended social metadata.",
        Impact.LOW,
        Effort.EASY,
    ),
    "unsafe_blank_link": RecommendationRule(
        "An unprotected new-tab link can allow the destination to control the opener page.",
        (
            "Add rel=noopener to target=_blank links.",
            "Add noreferrer where referrer suppression is also intended.",
        ),
        "Re-crawl and confirm every target=_blank link has opener protection.",
        Impact.MEDIUM,
        Effort.EASY,
    ),
    "hsts_missing": RecommendationRule(
        "HSTS helps browsers avoid insecure HTTP connections after a secure visit.",
        (
            "Confirm all site resources and subdomains intended for coverage work over HTTPS.",
            "Add a conservative Strict-Transport-Security policy first.",
            "Increase max-age only after deployment testing.",
        ),
        "Re-crawl and confirm HTTPS responses include the intended HSTS header.",
        Impact.MEDIUM,
        Effort.MEDIUM,
    ),
}


SEVERITY_RANK = {
    Severity.CRITICAL: 5,
    Severity.HIGH: 4,
    Severity.MEDIUM: 3,
    Severity.LOW: 2,
    Severity.INFO: 1,
}
SEVERITY_SCORE_WEIGHT = {
    Severity.CRITICAL: 12,
    Severity.HIGH: 6,
    Severity.MEDIUM: 3,
    Severity.LOW: 1,
    Severity.INFO: 0,
}
IMPACT_RANK = {Impact.HIGH: 3, Impact.MEDIUM: 2, Impact.LOW: 1}
EFFORT_DIVISOR = {Effort.EASY: 1, Effort.MEDIUM: 2, Effort.HARD: 3}


def _fallback_rule(issue: Issue) -> RecommendationRule:
    return RecommendationRule(
        issue.description,
        (issue.recommendation,),
        f"Re-crawl and confirm that {issue.code} is no longer reported.",
        Impact.MEDIUM,
        Effort.MEDIUM,
        confidence=0.8,
    )


def _priority(
    severity: Severity, impact: Impact, effort: Effort, affected_pages: int
) -> Priority:
    breadth = 1 + math.log2(max(1, affected_pages))
    value = (
        SEVERITY_RANK[severity]
        * IMPACT_RANK[impact]
        * breadth
        / EFFORT_DIVISOR[effort]
    )
    if value >= 24:
        return Priority.CRITICAL
    if value >= 12:
        return Priority.HIGH
    if value >= 6:
        return Priority.MEDIUM
    return Priority.LOW


def _task_key(
    project_id: str, code: str, affected_urls: list[str]
) -> str:
    scope = (
        canonical_identity(affected_urls[0])
        if len(affected_urls) == 1
        else "sitewide"
    )
    digest = hashlib.sha256(
        f"{project_id}:{code}:{scope}".encode("utf-8")
    ).hexdigest()[:16]
    return f"seo:{code}:{digest}"


def _health(score: int) -> str:
    if score >= 90:
        return "excellent"
    if score >= 75:
        return "good"
    if score >= 50:
        return "needs_work"
    return "critical"


def build_audit_analysis(
    crawl: CrawlRecord,
    summary: CrawlSummary,
    pages: list[PageResult],
    issues: list[Issue],
) -> AuditAnalysis:
    html_pages = [
        page for page in pages if "text/html" in page.content_type.casefold()
    ]
    denominator = max(1, len(html_pages))
    grouped: dict[str, list[Issue]] = {}
    for issue in issues:
        grouped.setdefault(issue.code, []).append(issue)

    recommendations: list[Recommendation] = []
    for code, group in grouped.items():
        representative = group[0]
        rule = RULES.get(code, _fallback_rule(representative))
        affected_urls = sorted({issue.url for issue in group})
        severity = max(
            (issue.severity for issue in group),
            key=lambda value: SEVERITY_RANK[value],
        )
        score_gain = round(
            sum(SEVERITY_SCORE_WEIGHT[issue.severity] for issue in group)
            / denominator,
            1,
        )
        quick_win = (
            rule.impact == Impact.HIGH
            and rule.effort == Effort.EASY
            and severity in {Severity.CRITICAL, Severity.HIGH}
        )
        recommendations.append(
            Recommendation(
                code=code,
                task_key=_task_key(crawl.project_id, code, affected_urls),
                title=rule.title or representative.title,
                priority=_priority(
                    severity, rule.impact, rule.effort, len(affected_urls)
                ),
                category=representative.category,
                severity=severity,
                impact=rule.impact,
                effort=rule.effort,
                confidence=rule.confidence,
                affected_pages=len(affected_urls),
                evidence_urls=affected_urls[:20],
                evidence_truncated=len(affected_urls) > 20,
                why_it_matters=rule.why_it_matters,
                how_to_fix=list(rule.how_to_fix),
                verification=rule.verification,
                estimated_score_gain=score_gain,
                quick_win=quick_win,
            )
        )

    priority_rank = {
        Priority.CRITICAL: 4,
        Priority.HIGH: 3,
        Priority.MEDIUM: 2,
        Priority.LOW: 1,
    }
    recommendations.sort(
        key=lambda item: (
            priority_rank[item.priority],
            item.estimated_score_gain,
            item.affected_pages,
            SEVERITY_RANK[item.severity],
        ),
        reverse=True,
    )
    total_gain = sum(item.estimated_score_gain for item in recommendations)
    projected_score = min(100, round(summary.score + total_gain))
    quick_wins = sum(1 for item in recommendations if item.quick_win)

    if not recommendations:
        executive_summary = (
            f"The crawl analyzed {len(html_pages)} HTML pages and found no "
            "scored SEO issues. Continue monitoring the site after material changes."
        )
    else:
        top_titles = "; ".join(item.title for item in recommendations[:3])
        executive_summary = (
            f"The audit scored {summary.score}/100 across {len(html_pages)} HTML "
            f"pages and found {summary.issues_total} issues grouped into "
            f"{len(recommendations)} actions. Addressing all detected findings is "
            f"projected to raise the score to {projected_score}. Start with: "
            f"{top_titles}."
        )

    return AuditAnalysis(
        crawl_id=crawl.id,
        project_id=crawl.project_id,
        generated_at=utc_now(),
        score=summary.score,
        projected_score=projected_score,
        health=_health(summary.score),
        pages_crawled=len(pages),
        html_pages_analyzed=len(html_pages),
        issues_total=summary.issues_total,
        executive_summary=executive_summary,
        severity_counts=summary.severity_counts,
        category_counts=summary.category_counts,
        quick_wins=quick_wins,
        recommendations=recommendations,
    )
