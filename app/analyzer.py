from __future__ import annotations

import json
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from .models import ExtractedContactData, Issue, PageResult, Severity
from .ai_readiness import page_evidence


WHITESPACE = re.compile(r"\s+")
TRACKING_QUERY_PREFIXES = ("utm_",)
TRACKING_QUERY_NAMES = {"fbclid", "gclid", "msclkid"}
NON_CONTENT_QUERY_NAMES = {
    "commentpage",
    "m",
    "replytocom",
    "showcomment",
    "spref",
}

PHONE_REGEX = re.compile(r"(?:\+?\d{1,4}[-.\s]?)?\(?\d{2,5}\)?[-.\s]?\d{3,5}[-.\s]?\d{3,5}")
EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
SOCIAL_PATTERNS = {
    "facebook": re.compile(r"https?://(?:www\.)?(?:facebook\.com|fb\.me|fb\.com)/[a-zA-Z0-9._-]+", re.I),
    "twitter": re.compile(r"https?://(?:www\.)?(?:twitter\.com|x\.com)/[a-zA-Z0-9._-]+", re.I),
    "linkedin": re.compile(r"https?://(?:www\.)?linkedin\.com/(?:company|in|pub|school)/[a-zA-Z0-9._-]+", re.I),
    "instagram": re.compile(r"https?://(?:www\.)?instagram\.com/[a-zA-Z0-9._-]+", re.I),
    "youtube": re.compile(r"https?://(?:www\.)?(?:youtube\.com/(?:user|channel|c|@)?|youtu\.be/)[a-zA-Z0-9._-]+", re.I),
    "tiktok": re.compile(r"https?://(?:www\.)?tiktok\.com/@[a-zA-Z0-9._-]+", re.I),
    "pinterest": re.compile(r"https?://(?:www\.)?pinterest\.com/[a-zA-Z0-9._-]+", re.I),
    "whatsapp": re.compile(r"https?://(?:wa\.me|api\.whatsapp\.com/send\?phone=)[0-9+]+", re.I),
    "github": re.compile(r"https?://(?:www\.)?github\.com/[a-zA-Z0-9._-]+", re.I),
}


DISALLOWED_EMAIL_DOMAINS = {"example.com", "example.org", "example.net", "test.com", "domain.com", "yourdomain.com", "sentry.io"}
SOCIAL_REJECT_PATHS: dict[str, list[str]] = {
    "twitter": ["/intent/", "/share", "/search", "/compose", "/i/", "/home", "/explore", "/notifications", "/messages", "/hashtag/"],
    "facebook": ["/sharer", "/share", "/dialog/", "/login", "/events/", "/groups/", "/pages/category/", "/plugins/"],
    "linkedin": ["/authwall", "/login", "/sharing/", "/shareArticle"],
    "instagram": ["/p/", "/tv/", "/reel/", "/explore/", "/stories/"],
    "youtube": ["/watch", "/playlist", "/results", "/embed/"],
    "pinterest": ["/pin/", "/search/"],
}


def is_valid_phone(phone_str: str) -> bool:
    digits = re.sub(r"\D", "", phone_str)
    if len(digits) < 7 or len(digits) > 15:
        return False
    if len(set(digits)) == 1:
        return False
    if set(digits) <= {"0", "1"} and len(digits) <= 10:
        return False
    if re.search(r"\b\d{4,5}[-+/*]\d{3,5}\b", phone_str):
        return False
    if re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$", phone_str):
        return False
    return True


def is_valid_email(email_str: str) -> bool:
    email = email_str.strip().lower()
    if not EMAIL_REGEX.match(email):
        return False
    if re.search(r"@\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$", email):
        return False
    local_part = email.split("@")[0]
    if any(local_part.endswith(ext) or email.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif", ".js", ".css", ".ico", ".pdf", ".zip")):
        return False
    if "%" in email:
        return False
    domain = email.split("@")[-1]
    if domain in DISALLOWED_EMAIL_DOMAINS:
        return False
    return True


def is_valid_social_url(platform: str, url_str: str) -> bool:
    try:
        parsed = urlsplit(url_str)
        path = parsed.path.lower()
        reject_list = SOCIAL_REJECT_PATHS.get(platform, [])
        for reject_prefix in reject_list:
            if path.startswith(reject_prefix):
                return False
        path_clean = path.strip("/")
        if not path_clean or path_clean in {"home", "explore", "search", "login"}:
            return False
        return True
    except Exception:
        return False


def extract_contact_intelligence(soup: BeautifulSoup, final_url: str, raw_text: str) -> ExtractedContactData:
    phones: set[str] = set()
    emails: set[str] = set()
    social_links: dict[str, set[str]] = {k: set() for k in SOCIAL_PATTERNS}
    addresses: set[str] = set()

    # 1. High-confidence structured HTML links (tel:, mailto:, social)
    for anchor in soup.find_all("a", href=True):
        href = anchor.get("href", "").strip()
        if href.lower().startswith("tel:"):
            clean_phone = href[4:].strip().split("?")[0]
            if is_valid_phone(clean_phone):
                phones.add(clean_phone)
        elif href.lower().startswith("mailto:"):
            clean_email = href[7:].strip().split("?")[0]
            if is_valid_email(clean_email):
                emails.add(clean_email.lower())
        else:
            abs_href = urljoin(final_url, href)
            for platform, pattern in SOCIAL_PATTERNS.items():
                m = pattern.search(abs_href)
                if m and is_valid_social_url(platform, m.group(0)):
                    social_links[platform].add(m.group(0))

    # 2. Schema.org / JSON-LD structured data
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(script.string or "")

            def find_addresses(obj):
                if isinstance(obj, dict):
                    if obj.get("@type") == "PostalAddress":
                        parts = [
                            obj.get("streetAddress"),
                            obj.get("addressLocality"),
                            obj.get("addressRegion"),
                            obj.get("postalCode"),
                            obj.get("addressCountry"),
                        ]
                        addr_str = ", ".join(str(p).strip() for p in parts if p)
                        if addr_str:
                            addresses.add(addr_str)
                    if "telephone" in obj and isinstance(obj["telephone"], str):
                        tel = obj["telephone"].strip()
                        if is_valid_phone(tel):
                            phones.add(tel)
                    if "email" in obj and isinstance(obj["email"], str):
                        em = obj["email"].strip().lower()
                        if is_valid_email(em):
                            emails.add(em)
                    for v in obj.values():
                        find_addresses(v)
                elif isinstance(obj, list):
                    for item in obj:
                        find_addresses(item)

            find_addresses(data)
        except Exception:
            pass

    # 3. Contextual semantic HTML text scanning (footer, header, address, contact blocks)
    context_nodes = soup.find_all(
        lambda tag: tag.name in ["footer", "header", "address"]
        or any(
            kw in (tag.get("class") or []) or kw in (tag.get("id") or "")
            for kw in ["contact", "footer", "header", "about", "address", "phone", "email"]
            for class_item in (tag.get("class") if isinstance(tag.get("class"), list) else [tag.get("class") or ""])
            if kw in str(class_item).lower() or kw in str(tag.get("id") or "").lower()
        )
    )
    context_text = " ".join(node.get_text(separator=" ") for node in context_nodes) if context_nodes else raw_text

    for match in PHONE_REGEX.finditer(context_text):
        p = match.group(0).strip()
        if is_valid_phone(p):
            phones.add(p)

    for match in EMAIL_REGEX.finditer(context_text):
        e = match.group(0).strip().lower()
        if is_valid_email(e):
            emails.add(e)

    return ExtractedContactData(
        phones=sorted(list(phones)),
        emails=sorted(list(emails)),
        social_links={k: sorted(list(v)) for k, v in social_links.items() if v},
        addresses=sorted(list(addresses)),
    )


def clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = WHITESPACE.sub(" ", value).strip()
    return cleaned or None


def canonicalize_link(base_url: str, raw_href: str) -> str | None:
    href = raw_href.strip()
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
        return None
    absolute = urljoin(base_url, href)
    parsed = urlsplit(absolute)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    query_parts: list[tuple[str, str]] = []
    for name, value in parse_qsl(parsed.query, keep_blank_values=True):
        normalized_name = name.casefold()
        if (
            normalized_name in TRACKING_QUERY_NAMES
            or normalized_name in NON_CONTENT_QUERY_NAMES
            or normalized_name.startswith(TRACKING_QUERY_PREFIXES)
        ):
            continue
        query_parts.append((name, value))
    path = parsed.path or "/"
    return urlunsplit(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            path,
            urlencode(query_parts, doseq=True),
            "",
        )
    )


def canonical_identity(url: str) -> str:
    parsed = urlsplit(url)
    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/")
    return urlunsplit(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            path,
            parsed.query,
            "",
        )
    )


def _issue(
    code: str,
    severity: Severity,
    category: str,
    title: str,
    description: str,
    recommendation: str,
    url: str,
    **details: object,
) -> Issue:
    return Issue(
        code=code,
        severity=severity,
        category=category,
        title=title,
        description=description,
        recommendation=recommendation,
        url=url,
        details=details,
    )


def analyze_page(
    *,
    requested_url: str,
    final_url: str,
    depth: int,
    status_code: int,
    content_type: str,
    response_ms: int,
    body: bytes,
    rendered_javascript: bool = False,
    browser_metrics: dict[str, float] | None = None,
    response_headers: dict[str, str] | None = None,
    fetch_source: str = "direct",
    external_credits: int = 0,
    redirect_chain: list[dict[str, object]] | None = None,
    target_locations: list[str] | None = None,
) -> PageResult:
    browser_metrics = browser_metrics or {}
    response_headers = {
        str(name).casefold(): str(value)
        for name, value in (response_headers or {}).items()
    }
    size_bytes = len(body)
    if "text/html" not in content_type.lower():
        issues: list[Issue] = []
        if status_code >= 400:
            issues.append(
                _issue(
                    "http_error",
                    Severity.CRITICAL if status_code >= 500 else Severity.HIGH,
                    "crawlability",
                    f"HTTP {status_code} response",
                    "The URL did not return a successful response.",
                    "Restore the page, correct incoming links, or redirect it to a relevant URL.",
                    final_url,
                    status_code=status_code,
                )
            )
        return PageResult(
            url=requested_url,
            final_url=final_url,
            depth=depth,
            status_code=status_code,
            content_type=content_type,
            response_ms=response_ms,
            size_bytes=size_bytes,
            rendered_javascript=rendered_javascript,
            browser_metrics=browser_metrics,
            fetch_source=fetch_source,
            external_credits=external_credits,
            issues=issues,
        )

    soup = BeautifulSoup(body, "html.parser")
    title = clean_text(soup.title.string if soup.title and soup.title.string else None)
    description_tag = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    description = clean_text(
        description_tag.get("content") if description_tag else None
    )
    canonical_tag = soup.find("link", attrs={"rel": lambda value: value and "canonical" in value})
    canonical = canonicalize_link(
        final_url, canonical_tag.get("href", "")
    ) if canonical_tag else None
    robots_tag = soup.find("meta", attrs={"name": re.compile("^robots$", re.I)})
    robots = clean_text(robots_tag.get("content") if robots_tag else None)
    language = clean_text(soup.html.get("lang") if soup.html else None)
    viewport = bool(soup.find("meta", attrs={"name": re.compile("^viewport$", re.I)}))
    charset = bool(
        soup.find("meta", charset=True)
        or soup.find(
            "meta",
            attrs={
                "http-equiv": re.compile("^content-type$", re.I),
                "content": re.compile(r"charset\s*=", re.I),
            },
        )
    )
    favicon = bool(
        soup.find(
            "link",
            attrs={
                "rel": lambda value: value
                and any(
                    "icon" in str(item).casefold()
                    for item in (value if isinstance(value, list) else [value])
                )
            },
        )
    )
    h1 = [text for node in soup.find_all("h1") if (text := clean_text(node.get_text(" ")))]
    h2 = [text for node in soup.find_all("h2") if (text := clean_text(node.get_text(" ")))]

    structured_data_count = 0
    structured_data_invalid = 0
    structured_data_types: set[str] = set()

    def collect_schema_types(value: object) -> None:
        if isinstance(value, dict):
            schema_type = value.get("@type")
            if isinstance(schema_type, str):
                structured_data_types.add(schema_type)
            elif isinstance(schema_type, list):
                structured_data_types.update(
                    item for item in schema_type if isinstance(item, str)
                )
            for child in value.values():
                collect_schema_types(child)
        elif isinstance(value, list):
            for child in value:
                collect_schema_types(child)

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            payload = json.loads(script.string or "")
            structured_data_count += 1
            collect_schema_types(payload)
        except json.JSONDecodeError:
            structured_data_invalid += 1

    mixed_content: set[str] = set()
    insecure_links: set[str] = set()
    insecure_form_actions: set[str] = set()
    resource_attributes = (
        ("audio", "src"),
        ("embed", "src"),
        ("iframe", "src"),
        ("img", "src"),
        ("input", "src"),
        ("link", "href"),
        ("object", "data"),
        ("script", "src"),
        ("source", "src"),
        ("track", "src"),
        ("video", "src"),
        ("video", "poster"),
    )
    if urlsplit(final_url).scheme == "https":
        for tag_name, attribute in resource_attributes:
            for node in soup.find_all(tag_name, attrs={attribute: True}):
                if tag_name == "link":
                    relationships = {
                        str(value).casefold()
                        for value in (node.get("rel") or [])
                    }
                    fetched_relationships = {
                        "stylesheet",
                        "icon",
                        "preload",
                        "modulepreload",
                        "prefetch",
                        "manifest",
                    }
                    if not relationships.intersection(fetched_relationships):
                        continue
                resource = urljoin(final_url, node.get(attribute, "").strip())
                if urlsplit(resource).scheme == "http":
                    mixed_content.add(resource)
        for node in soup.find_all(["img", "source"], srcset=True):
            for candidate in node.get("srcset", "").split(","):
                raw_url = candidate.strip().split(" ", 1)[0]
                resource = urljoin(final_url, raw_url)
                if urlsplit(resource).scheme == "http":
                    mixed_content.add(resource)
        css_nodes = list(soup.find_all("style"))
        css_fragments = [
            node.get_text(" ") for node in css_nodes
        ] + [
            node.get("style", "")
            for node in soup.find_all(style=True)
        ]
        for css in css_fragments:
            for raw_url in re.findall(
                r"url\(\s*['\"]?([^)'\"\s]+)", css, flags=re.I
            ):
                resource = urljoin(final_url, raw_url)
                if urlsplit(resource).scheme == "http":
                    mixed_content.add(resource)
        for anchor in soup.find_all("a", href=True):
            destination = urljoin(final_url, anchor.get("href", "").strip())
            if urlsplit(destination).scheme == "http":
                insecure_links.add(destination)
        for form in soup.find_all("form", action=True):
            destination = urljoin(final_url, form.get("action", "").strip())
            if urlsplit(destination).scheme == "http":
                insecure_form_actions.add(destination)

    for removable in soup(["script", "style", "noscript", "template", "svg"]):
        removable.decompose()
    word_count = len(re.findall(r"\b[\w'-]+\b", soup.get_text(" ", strip=True)))

    images = soup.find_all("img")
    images_missing_alt = sum(1 for image in images if not image.has_attr("alt"))

    base_host = (urlsplit(final_url).hostname or "").lower()
    internal: set[str] = set()
    external: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        link = canonicalize_link(final_url, anchor.get("href", ""))
        if not link:
            continue
        link_host = (urlsplit(link).hostname or "").lower()
        if link_host == base_host:
            internal.add(link)
        else:
            external.add(link)

    open_graph_values = {
        str(node.get("property", "")).casefold(): clean_text(node.get("content"))
        for node in soup.find_all("meta", attrs={"property": re.compile("^og:", re.I)})
    }
    open_graph = bool(open_graph_values)
    open_graph_complete = all(
        open_graph_values.get(name)
        for name in ("og:title", "og:description", "og:url", "og:image")
    )
    twitter_card = bool(
        soup.find("meta", attrs={"name": re.compile("^twitter:card$", re.I)})
    )
    is_homepage = (urlsplit(final_url).path or "/").rstrip("/") == ""
    issues: list[Issue] = []
    if status_code >= 400:
        issues.append(
            _issue(
                "http_error",
                Severity.CRITICAL if status_code >= 500 else Severity.HIGH,
                "crawlability",
                f"HTTP {status_code} response",
                "The page did not return a successful response.",
                "Restore the page, correct incoming links, or redirect it.",
                final_url,
                status_code=status_code,
            )
        )
    elif 300 <= status_code < 400 or requested_url != final_url or (redirect_chain and len(redirect_chain) > 1):
        issues.append(
            _issue(
                "redirect",
                Severity.LOW,
                "crawlability",
                "URL redirects",
                "The requested URL resolves to a different URL or passes through a redirect chain.",
                "Update internal links to point directly to the final URL.",
                final_url,
                requested_url=requested_url,
                redirect_chain=redirect_chain or [],
            )
        )

    if not title:
        issues.append(
            _issue(
                "title_missing", Severity.HIGH, "metadata", "Missing page title",
                "The page has no usable title element.",
                "Add a unique, descriptive title of roughly 30-60 characters.",
                final_url,
            )
        )
    elif len(title) < 30:
        issues.append(
            _issue(
                "title_short", Severity.MEDIUM, "metadata", "Page title is short",
                "The page title may not describe the page sufficiently.",
                "Expand it naturally while keeping the primary topic clear.",
                final_url, length=len(title), page_title=title,
            )
        )
    elif len(title) > 60:
        issues.append(
            _issue(
                "title_long", Severity.MEDIUM, "metadata", "Page title is long",
                "Long titles may be truncated in search results.",
                "Shorten it while retaining the most meaningful terms.",
                final_url, length=len(title), page_title=title,
            )
        )

    if not description:
        issues.append(
            _issue(
                "meta_description_missing", Severity.HIGH, "metadata",
                "Missing meta description",
                "The page has no meta description.",
                "Add a unique summary that accurately describes the page.",
                final_url,
            )
        )
    elif len(description) < 70:
        issues.append(
            _issue(
                "meta_description_short", Severity.LOW, "metadata",
                "Meta description is short",
                "The description may not use the available search-result space.",
                "Add a concise benefit or supporting detail where useful.",
                final_url, length=len(description), meta_description=description,
            )
        )
    elif len(description) > 160:
        issues.append(
            _issue(
                "meta_description_long", Severity.MEDIUM, "metadata",
                "Meta description is long",
                "The description may be truncated in search results.",
                "Shorten it to the essential message.",
                final_url, length=len(description), meta_description=description,
            )
        )

    if not h1:
        issues.append(
            _issue(
                "h1_missing", Severity.HIGH, "content", "Missing H1 heading",
                "The page has no primary heading.",
                "Add one descriptive H1 that reflects the page topic.",
                final_url, page_title=title,
            )
        )
    elif len(h1) > 1:
        issues.append(
            _issue(
                "h1_multiple", Severity.MEDIUM, "content", "Multiple H1 headings",
                "The page contains more than one primary heading.",
                "Use a clear heading hierarchy with one primary H1.",
                final_url, count=len(h1), h1_tags=h1,
            )
        )
    if not canonical:
        issues.append(
            _issue(
                "canonical_missing", Severity.MEDIUM, "indexability",
                "Missing canonical URL",
                "The page does not declare a canonical URL.",
                "Add a self-referencing canonical unless another URL is intentionally canonical.",
                final_url,
            )
        )
    else:
        canonical_url = urlsplit(canonical)
        page_url = urlsplit(final_url)
        if (
            page_url.scheme == "https"
            and canonical_url.scheme == "http"
            and canonical_url.hostname == page_url.hostname
        ):
            issues.append(
                _issue(
                    "canonical_http",
                    Severity.HIGH,
                    "indexability",
                    "HTTPS page declares an HTTP canonical",
                    "The canonical URL uses HTTP while the crawled page uses HTTPS.",
                    "Update the canonical URL to the HTTPS version.",
                    final_url,
                    canonical=canonical,
                )
            )
        if canonical_url.hostname != page_url.hostname:
            issues.append(
                _issue(
                    "canonical_cross_domain",
                    Severity.MEDIUM,
                    "indexability",
                    "Canonical points to another domain",
                    "The page declares a canonical URL on a different hostname.",
                    "Confirm that the cross-domain canonical is intentional.",
                    final_url,
                    canonical=canonical,
                )
            )
    if robots and "noindex" in robots.lower():
        issues.append(
            _issue(
                "noindex", Severity.INFO, "indexability", "Page is marked noindex",
                "Search engines are instructed not to index this page.",
                "Confirm that noindex is intentional.",
                final_url, robots=robots,
            )
        )
    if not language:
        issues.append(
            _issue(
                "language_missing", Severity.LOW, "accessibility",
                "HTML language is missing",
                "The document does not declare its language.",
                "Add an appropriate lang attribute to the html element.",
                final_url,
            )
        )
    if not viewport:
        issues.append(
            _issue(
                "viewport_missing", Severity.MEDIUM, "mobile",
                "Viewport declaration is missing",
                "The page may not render correctly on mobile devices.",
                "Add a responsive viewport meta tag.",
                final_url,
            )
        )
    if not charset:
        issues.append(
            _issue(
                "charset_missing", Severity.LOW, "technical",
                "Character encoding is not declared",
                "The HTML document does not include a charset declaration.",
                "Declare UTF-8 near the beginning of the document head.",
                final_url,
            )
        )
    if structured_data_invalid:
        issues.append(
            _issue(
                "structured_data_invalid", Severity.HIGH, "structured_data",
                "Invalid JSON-LD structured data",
                "One or more JSON-LD blocks could not be parsed as valid JSON.",
                "Validate and correct each JSON-LD block with a schema testing tool.",
                final_url, count=structured_data_invalid,
            )
        )
    if is_homepage and structured_data_count == 0:
        issues.append(
            _issue(
                "structured_data_missing", Severity.MEDIUM, "structured_data",
                "Homepage has no JSON-LD structured data",
                "No valid JSON-LD entity markup was detected on the homepage.",
                "Add accurate Organization or Person and WebSite JSON-LD that matches visible content.",
                final_url,
            )
        )
    if is_homepage and structured_data_count and not {
        value.casefold() for value in structured_data_types
    }.intersection({"organization", "person", "localbusiness"}):
        issues.append(
            _issue(
                "identity_schema_missing", Severity.MEDIUM, "structured_data",
                "Homepage lacks identity schema",
                "Valid structured data exists, but no Organization, Person or LocalBusiness entity was found.",
                "Add the identity entity that accurately represents the site owner.",
                final_url, detected_types=sorted(structured_data_types),
            )
        )
    if is_homepage and not favicon:
        issues.append(
            _issue(
                "favicon_missing", Severity.LOW, "metadata",
                "Favicon link is missing",
                "No icon relationship was found in the homepage document head.",
                "Add a crawlable favicon link and verify the icon returns a successful response.",
                final_url,
            )
        )
    if not open_graph_complete:
        missing_open_graph = [
            name for name in ("og:title", "og:description", "og:url", "og:image")
            if not open_graph_values.get(name)
        ]
        issues.append(
            _issue(
                "open_graph_incomplete", Severity.LOW, "social",
                "Open Graph preview data is incomplete",
                "The page is missing one or more core Open Graph properties.",
                "Add accurate og:title, og:description, og:url and og:image values.",
                final_url, missing=missing_open_graph,
            )
        )
    if not twitter_card:
        issues.append(
            _issue(
                "twitter_card_missing", Severity.LOW, "social",
                "Twitter/X card declaration is missing",
                "The page has no twitter:card declaration for shared-link previews.",
                "Add a suitable twitter:card value and preview metadata.",
                final_url,
            )
        )

    # 1. Heading Hierarchy Skip Check (H1 -> H3 skip)
    heading_nodes = soup.find_all(re.compile(r"^h[1-6]$", re.I))
    heading_skips: list[dict[str, object]] = []
    prev_level: int | None = None
    for h_node in heading_nodes:
        level = int(h_node.name[1])
        if prev_level is not None and level > prev_level + 1:
            heading_skips.append({
                "from_level": f"H{prev_level}",
                "to_level": f"H{level}",
                "text": clean_text(h_node.get_text(" ")) or ""
            })
        prev_level = level

    if heading_skips:
        issues.append(
            _issue(
                "heading_hierarchy_skip",
                Severity.MEDIUM,
                "headings",
                "Heading level skipped in hierarchy",
                f"Detected {len(heading_skips)} heading level skip(s), e.g. from {heading_skips[0]['from_level']} to {heading_skips[0]['to_level']}.",
                "Maintain clean, sequential heading structure (e.g. H1 -> H2 -> H3) without skipping heading levels.",
                final_url,
                heading_skips=heading_skips,
            )
        )

    # 2. AggregateRating / Review Schema Check
    has_rating_or_review = "AggregateRating" in structured_data_types or "Review" in structured_data_types
    rating_applicable_types = {"Product", "Service", "LocalBusiness", "SoftwareApplication", "Course", "Recipe", "Book"}
    is_rating_applicable = bool(structured_data_types.intersection(rating_applicable_types)) or any(p in final_url.lower() for p in ["/product/", "/service/", "/store/"])
    if is_rating_applicable and not has_rating_or_review:
        issues.append(
            _issue(
                "aggregate_rating_missing",
                Severity.LOW,
                "structured-data",
                "Missing AggregateRating or Review schema",
                "The page contains product/service/business entities but has no AggregateRating or Review structured data.",
                "Add AggregateRating or Review JSON-LD schema to show star ratings in Google search results.",
                final_url,
            )
        )

    # 3. Author & Date Signals Check (E-E-A-T)
    is_article_page = bool(structured_data_types.intersection({"Article", "BlogPosting", "NewsArticle"})) or any(p in final_url.lower() for p in ["/blog/", "/article/", "/news/", "/posts/"])
    has_author_ld = "author" in str(soup.find_all("script", attrs={"type": "application/ld+json"}))
    has_author_meta = bool(soup.find("meta", attrs={"name": re.compile("^author$", re.I)}))
    has_author = has_author_ld or has_author_meta or bool(soup.find(class_=re.compile(r"author|byline", re.I)))

    has_date_ld = any(d in str(soup.find_all("script", attrs={"type": "application/ld+json"})) for d in ["datePublished", "dateModified"])
    has_date_meta = bool(soup.find("meta", attrs={"property": re.compile(r"date|published_time", re.I)}) or soup.find("time"))
    has_date = has_date_ld or has_date_meta

    if is_article_page and (not has_author or not has_date):
        missing_signals = []
        if not has_author: missing_signals.append("Author attribution")
        if not has_date: missing_signals.append("Publication/modification date")
        issues.append(
            _issue(
                "authorship_signals_missing",
                Severity.MEDIUM,
                "content",
                "Missing E-E-A-T authorship/date signals",
                f"Article page is missing {', '.join(missing_signals)}.",
                "Include author schema/meta tag and datePublished/dateModified to strengthen E-E-A-T signals.",
                final_url,
                missing_signals=missing_signals,
            )
        )

    # 4. Geo / City Keyword Check
    if target_locations:
        page_text = f"{title or ''} {' '.join(h1)} {' '.join(h2)} {soup.get_text(' ', strip=True)[:1000]}".lower()
        found_geo = [loc for loc in target_locations if loc.lower() in page_text]
        if not found_geo:
            issues.append(
                _issue(
                    "geo_keyword_missing",
                    Severity.LOW,
                    "content",
                    "Missing target location keywords",
                    f"None of target locations ({', '.join(target_locations)}) were found in page title, headings, or content.",
                    "Include target city or region names in title tags and headings to improve Local SEO rankings.",
                    final_url,
                    target_locations=target_locations,
                )
            )

    # 5. FAQPage Schema Check (Item 13)
    question_headings = [h for h in (h1 + h2) if h.endswith("?") or re.match(r"^(how|what|why|when|where|can|is|are|do|does)\b", h, re.I)]
    has_details_elements = bool(soup.find_all("details"))
    if (len(question_headings) >= 2 or has_details_elements) and "FAQPage" not in structured_data_types:
        issues.append(
            _issue(
                "faq_schema_missing",
                Severity.LOW,
                "structured-data",
                "FAQ content detected without FAQPage schema",
                f"Page contains {len(question_headings)} question headings/accordions but has no FAQPage JSON-LD schema.",
                "Add FAQPage JSON-LD schema to qualify for rich FAQ snippets in Google search results.",
                final_url,
                question_count=len(question_headings),
            )
        )

    # 6. HowTo Schema Check (Item 14)
    ordered_lists = soup.find_all("ol")
    has_step_list = any(len(ol.find_all("li")) >= 3 for ol in ordered_lists)
    has_howto_title = any(h.lower().startswith("how to") for h in (h1 + h2))
    if (has_step_list or has_howto_title) and "HowTo" not in structured_data_types:
        issues.append(
            _issue(
                "howto_schema_missing",
                Severity.LOW,
                "structured-data",
                "Step-by-step instructions detected without HowTo schema",
                "Page includes instructional step lists or 'How To' title without HowTo structured data.",
                "Add HowTo JSON-LD schema to enable rich step-by-step preview cards in search results.",
                final_url,
            )
        )
    unsafe_blank_links: set[str] = set()
    for anchor in soup.find_all("a", href=True, target=re.compile("^_blank$", re.I)):
        rel_values = {
            str(value).casefold() for value in (anchor.get("rel") or [])
        }
        if not rel_values.intersection({"noopener", "noreferrer"}):
            link = canonicalize_link(final_url, anchor.get("href", ""))
            if link:
                unsafe_blank_links.add(link)
    if unsafe_blank_links:
        issues.append(
            _issue(
                "unsafe_blank_link", Severity.MEDIUM, "security",
                "New-tab links lack opener protection",
                "Links opening a new tab omit rel=noopener or noreferrer.",
                "Add rel=\"noopener noreferrer\" to untrusted target=_blank links.",
                final_url,
                count=len(unsafe_blank_links),
                destinations=sorted(unsafe_blank_links)[:20],
            )
        )
    if (
        urlsplit(final_url).scheme == "https"
        and response_headers
        and "strict-transport-security" not in response_headers
    ):
        issues.append(
            _issue(
                "hsts_missing", Severity.MEDIUM, "security",
                "HSTS response header is missing",
                "The HTTPS response does not advertise Strict-Transport-Security.",
                "Add a tested HSTS policy after confirming the whole site works over HTTPS.",
                final_url,
            )
        )
    if word_count < 200 and status_code < 400:
        issues.append(
            _issue(
                "thin_content", Severity.MEDIUM, "content", "Low text content",
                "The page contains fewer than 200 visible words.",
                "Confirm the page satisfies its intent; expand genuinely useful content if needed.",
                final_url, word_count=word_count,
            )
        )
    if images_missing_alt:
        issues.append(
            _issue(
                "image_alt_missing", Severity.MEDIUM, "images",
                "Images are missing alt text",
                "One or more images do not have useful alternative text.",
                "Add descriptive alt text to meaningful images and empty alt text to decorative images.",
                final_url, count=images_missing_alt,
            )
        )
    if mixed_content:
        issues.append(
            _issue(
                "mixed_content", Severity.HIGH, "security", "Active mixed content",
                "The HTTPS page loads one or more resources over insecure HTTP.",
                "Load scripts, styles, images, media and frames over HTTPS.",
                final_url,
                count=len(mixed_content),
                resources=sorted(mixed_content)[:20],
            )
        )
    if insecure_form_actions:
        issues.append(
            _issue(
                "insecure_form_action",
                Severity.CRITICAL,
                "security",
                "Insecure form submission",
                "A form on this HTTPS page submits data to an HTTP destination.",
                "Change the form action to a validated HTTPS endpoint.",
                final_url,
                count=len(insecure_form_actions),
                destinations=sorted(insecure_form_actions)[:20],
            )
        )
    if insecure_links:
        issues.append(
            _issue(
                "insecure_http_link",
                Severity.LOW,
                "links",
                "Ordinary links use HTTP",
                "One or more hyperlinks point to HTTP destinations.",
                "Use HTTPS destinations where supported and retain HTTP only when required.",
                final_url,
                count=len(insecure_links),
                destinations=sorted(insecure_links)[:20],
            )
        )
    if browser_metrics.get("lcp_ms", 0) > 2500:
        issues.append(
            _issue(
                "lcp_slow",
                Severity.HIGH,
                "performance",
                "Largest Contentful Paint is slow",
                "The rendered page exceeded the 2.5 second good LCP threshold.",
                "Optimize the largest element, critical resources, caching and server delivery.",
                final_url,
                lcp_ms=browser_metrics["lcp_ms"],
            )
        )
    if browser_metrics.get("cls", 0) > 0.1:
        issues.append(
            _issue(
                "cls_high",
                Severity.HIGH,
                "performance",
                "Cumulative Layout Shift is high",
                "The rendered page exceeded the 0.1 good CLS threshold.",
                "Reserve element dimensions and avoid inserting content above existing content.",
                final_url,
                cls=browser_metrics["cls"],
            )
        )
    if browser_metrics.get("fcp_ms", 0) > 1800:
        issues.append(
            _issue(
                "fcp_slow",
                Severity.MEDIUM,
                "performance",
                "First Contentful Paint is slow",
                "The rendered page exceeded the 1.8 second good FCP threshold.",
                "Reduce render-blocking work and improve critical resource delivery.",
                final_url,
                fcp_ms=browser_metrics["fcp_ms"],
            )
        )
    if browser_metrics.get("ttfb_ms", 0) > 800:
        issues.append(
            _issue(
                "ttfb_slow",
                Severity.MEDIUM,
                "performance",
                "Time to First Byte is slow",
                "The browser observed more than 800 ms before the first response byte.",
                "Improve hosting, caching, backend execution and network routing.",
                final_url,
                ttfb_ms=browser_metrics["ttfb_ms"],
            )
        )
    if response_ms > 2000:
        issues.append(
            _issue(
                "slow_response", Severity.MEDIUM, "performance",
                "Slow server response",
                "The page response took longer than two seconds.",
                "Investigate server, database, caching and network latency.",
                final_url, response_ms=response_ms,
            )
        )
    if size_bytes > 2_000_000:
        issues.append(
            _issue(
                "large_html", Severity.MEDIUM, "performance", "Large HTML document",
                "The HTML response is larger than 2 MB.",
                "Remove unnecessary markup and embedded data.",
                final_url, size_bytes=size_bytes,
            )
        )

    extracted_data = extract_contact_intelligence(soup, final_url, soup.get_text(" ", strip=True))
    ai_readiness = page_evidence(
        soup, structured_data_types, structured_data_count,
        structured_data_invalid, sorted(external),
    )

    return PageResult(
        url=requested_url,
        final_url=final_url,
        depth=depth,
        status_code=status_code,
        content_type=content_type,
        response_ms=response_ms,
        size_bytes=size_bytes,
        title=title,
        title_length=len(title or ""),
        meta_description=description,
        meta_description_length=len(description or ""),
        canonical=canonical,
        robots=robots,
        language=language,
        viewport=viewport,
        h1=h1,
        h2=h2,
        word_count=word_count,
        images_total=len(images),
        images_missing_alt=images_missing_alt,
        internal_links=sorted(internal),
        external_links=sorted(external),
        structured_data_count=structured_data_count,
        structured_data_invalid=structured_data_invalid,
        structured_data_types=sorted(structured_data_types),
        ai_readiness=ai_readiness,
        open_graph=open_graph,
        open_graph_complete=open_graph_complete,
        twitter_card=twitter_card,
        favicon=favicon,
        charset=charset,
        fetch_source=fetch_source,
        external_credits=external_credits,
        rendered_javascript=rendered_javascript,
        browser_metrics=browser_metrics,
        redirect_chain=redirect_chain or [],
        extracted_data=extracted_data,
        issues=issues,
    )
