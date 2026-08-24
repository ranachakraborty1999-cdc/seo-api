from __future__ import annotations

import re
from statistics import mean
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup, Tag

from .models import PageResult

AI_CRAWLERS = (
    "GPTBot", "OAI-SearchBot", "ClaudeBot", "PerplexityBot",
    "Google-Extended", "Bingbot",
)
SCHEMA_TYPES = {"Article", "FAQPage", "HowTo", "Organization", "BreadcrumbList"}
FILLER = re.compile(r"^(in (today'?s|this)|when it comes to|it is important to|many people|there are|as we know|welcome to)\b", re.I)
CREDIBLE_HOSTS = (
    ".gov", ".edu", "wikipedia.org", "schema.org", "developers.google.com",
    "support.google.com", "search.google.com", "microsoft.com", "openai.com",
)


def page_evidence(soup: BeautifulSoup, schema_types: set[str], schema_count: int,
                  schema_invalid: int, external_links: list[str]) -> dict[str, Any]:
    heading_checks: list[dict[str, Any]] = []
    for heading in soup.find_all(["h2", "h3"]):
        label = " ".join(heading.get_text(" ", strip=True).split())
        sibling = heading.find_next_sibling()
        while isinstance(sibling, Tag) and sibling.name in {"script", "style", "br"}:
            sibling = sibling.find_next_sibling()
        paragraph = ""
        if isinstance(sibling, Tag):
            if sibling.name == "p":
                paragraph = " ".join(sibling.get_text(" ", strip=True).split())
            else:
                nested = sibling.find("p")
                if nested:
                    paragraph = " ".join(nested.get_text(" ", strip=True).split())
        first_statement = re.split(r"[.,;:]", paragraph, maxsplit=1)[0].strip()
        direct = bool(paragraph) and not FILLER.search(paragraph)
        concise = bool(first_statement) and len(first_statement.split()) <= 60
        heading_checks.append({
            "heading": label[:240], "level": heading.name,
            "passes": direct and concise, "direct": direct, "concise": concise,
            "answer_preview": paragraph[:300],
        })

    person_nodes = []
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        text = script.string or ""
        if '"Person"' in text or "'Person'" in text:
            person_nodes.append(text)
    has_author = bool(
        soup.select('[rel="author"], .author, .byline, [class*="author"], [itemprop="author"]')
    )
    person_complete = any(
        ("sameAs" in node) and any(term in node for term in ("credential", "jobTitle", "affiliation"))
        for node in person_nodes
    )
    has_date = bool(soup.find("time") or soup.select('[itemprop="datePublished"], [itemprop="dateModified"]'))
    has_citations = any(urlsplit(link).netloc.lower().endswith(CREDIBLE_HOSTS) for link in external_links)
    has_faq = "FAQPage" in schema_types or len(soup.find_all(string=re.compile(r"frequently asked|faq", re.I))) > 0
    eeat_signals = {
        "authorByline": has_author,
        "authorBioSchema": person_complete,
        "publishedOrUpdatedDate": has_date,
        "credibleOutboundCitations": has_citations,
        "faqSection": has_faq,
    }
    valid_count = max(0, schema_count - schema_invalid)
    found_relevant = sorted(schema_types.intersection(SCHEMA_TYPES))
    schema_score = 0
    if schema_count:
        schema_score += 30
        schema_score += round(50 * len(found_relevant) / len(SCHEMA_TYPES))
        schema_score += 20 if schema_invalid == 0 and valid_count > 0 else 0
    return {
        "schema": {
            "score": min(100, schema_score), "typesFound": found_relevant,
            "validBlocks": valid_count, "parseErrors": schema_invalid,
        },
        "answerFormatting": {
            "score": round(100 * sum(c["passes"] for c in heading_checks) / len(heading_checks)) if heading_checks else 50,
            "headingsChecked": len(heading_checks), "checks": heading_checks,
        },
        "eeat": {"score": 20 * sum(eeat_signals.values()), "signals": eeat_signals},
    }


def _robots_status(text: str, crawler: str) -> str:
    groups: list[tuple[list[str], list[tuple[str, str]]]] = []
    agents: list[str] = []
    rules: list[tuple[str, str]] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if rules:
                groups.append((agents, rules)); agents, rules = [], []
            agents.append(value.lower())
        elif key in {"allow", "disallow"} and agents:
            rules.append((key, value))
    if agents:
        groups.append((agents, rules))
    target = crawler.lower()
    matching = [r for a, r in groups if target in a]
    if not matching:
        matching = [r for a, r in groups if "*" in a]
    if not matching:
        return "ambiguous"
    flat = [rule for group in matching for rule in group]
    if any(kind == "disallow" and path.strip() == "/" for kind, path in flat):
        return "blocked"
    if any(kind == "allow" and path.strip() in {"/", ""} for kind, path in flat):
        return "allowed"
    if any(kind == "disallow" and path.strip() for kind, path in flat):
        return "ambiguous"
    return "allowed"


async def score_site(base_url: str, pages: list[PageResult]) -> dict[str, Any]:
    html_pages = [p for p in pages if "html" in p.content_type and p.status_code < 400]
    home_host = urlsplit(base_url).netloc.lower()
    html_pages.sort(key=lambda p: (
        urlsplit(p.final_url).netloc.lower() != home_host,
        urlsplit(p.final_url).path.rstrip("/") not in {"", "/"},
        p.depth,
        -p.word_count,
    ))
    sampled = html_pages[:5]
    findings: list[dict[str, Any]] = []
    root = f"{urlsplit(base_url).scheme}://{urlsplit(base_url).netloc}/"
    robots_url, llms_url = urljoin(root, "robots.txt"), urljoin(root, "llms.txt")
    robots_text = ""; robots_found = False; llms_found = False
    async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers={"User-Agent": "CompasslyHub-AIReadiness/1.0"}) as client:
        try:
            response = await client.get(robots_url)
            robots_found = response.status_code == 200 and bool(response.text.strip())
            if robots_found: robots_text = response.text
        except httpx.HTTPError:
            pass
        try:
            response = await client.get(llms_url)
            llms_found = response.status_code == 200 and bool(response.text.strip())
        except httpx.HTTPError:
            pass
    crawler_states = {bot: _robots_status(robots_text, bot) if robots_found else "ambiguous" for bot in AI_CRAWLERS}
    if any(v == "blocked" for v in crawler_states.values()):
        crawler_score = 0
        blocked = [k for k, v in crawler_states.items() if v == "blocked"]
        findings.append({"factor": "crawlerAccess", "issue": f"AI crawler access is blocked for: {', '.join(blocked)}", "severity": "critical", "affectedUrl": robots_url, "recommendedFix": "Update robots.txt to allow the blocked AI crawlers on public content, then rerun the audit."})
    elif robots_found and all(v == "allowed" for v in crawler_states.values()):
        crawler_score = 100
    else:
        crawler_score = 50
        findings.append({"factor": "crawlerAccess", "issue": "AI crawler access is missing or ambiguous in robots.txt", "severity": "high", "affectedUrl": robots_url, "recommendedFix": "Add clear User-agent rules for GPTBot, OAI-SearchBot, ClaudeBot, PerplexityBot, Google-Extended and Bingbot."})

    schema_scores=[]; answer_scores=[]; eeat_scores=[]
    for page in sampled:
        evidence = page.ai_readiness or {}
        schema_scores.append(evidence.get("schema", {}).get("score", 0))
        answer_scores.append(evidence.get("answerFormatting", {}).get("score", 50))
        eeat_scores.append(evidence.get("eeat", {}).get("score", 0))
        schema = evidence.get("schema", {})
        if not schema.get("typesFound"):
            findings.append({"factor":"schema", "issue":"No relevant AI-readable JSON-LD schema found", "severity":"medium", "affectedUrl":page.final_url, "recommendedFix":"Add the relevant Organization, Article, FAQPage, HowTo or BreadcrumbList JSON-LD schema and validate it."})
        for check in evidence.get("answerFormatting", {}).get("checks", []):
            if not check.get("passes"):
                findings.append({"factor":"answerFormatting", "issue":f"Section does not begin with a concise direct answer: {check.get('heading') or 'Unnamed heading'}", "severity":"medium", "affectedUrl":page.final_url, "recommendedFix":"Place a direct answer or concrete claim immediately below this heading, ideally within the first 60 words."})
        missing = [key for key, value in evidence.get("eeat", {}).get("signals", {}).items() if not value]
        if missing:
            findings.append({"factor":"eeat", "issue":f"Missing E-E-A-T signals: {', '.join(missing)}", "severity":"low", "affectedUrl":page.final_url, "recommendedFix":"Add a visible author/date, credible citations, complete Person schema and an FAQ section where relevant."})
    if not llms_found:
        findings.append({"factor":"llmsTxt", "issue":"llms.txt is absent or empty", "severity":"info", "affectedUrl":llms_url, "recommendedFix":"Optionally publish a concise, non-empty /llms.txt describing important public content. Treat this as experimental."})
    sub = {
        "crawlerAccess": crawler_score,
        "schema": round(mean(schema_scores)) if schema_scores else 0,
        "answerFormatting": round(mean(answer_scores)) if answer_scores else 0,
        "eeat": round(mean(eeat_scores)) if eeat_scores else 0,
        "llmsTxt": 100 if llms_found else 0,
    }
    overall = round(sub["crawlerAccess"]*.30 + sub["schema"]*.25 + sub["answerFormatting"]*.25 + sub["eeat"]*.15 + sub["llmsTxt"]*.05)
    return {"overallScore": overall, "subScores": sub, "findings": findings[:250], "sampledUrls": [p.final_url for p in sampled], "crawlerRules": crawler_states, "robotsFound": robots_found, "llmsTxtFound": llms_found, "cacheTtlHours": 72}
