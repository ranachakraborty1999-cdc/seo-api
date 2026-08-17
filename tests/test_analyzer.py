from app.analyzer import analyze_page, canonicalize_link


def test_canonicalize_link_removes_fragment_and_tracking_parameters():
    result = canonicalize_link(
        "https://example.com/start",
        "/page?utm_source=test&keep=yes#section",
    )
    assert result == "https://example.com/page?keep=yes"


def test_canonicalize_link_removes_known_crawl_trap_parameters():
    result = canonicalize_link(
        "https://example.blogspot.com/post.html",
        "?showComment=123&replytocom=456&m=1&keep=yes",
    )
    assert result == "https://example.blogspot.com/post.html?keep=yes"


def test_analyze_page_extracts_fields_and_issues():
    html = b"""
    <!doctype html>
    <html>
      <head>
        <title>Short</title>
        <meta name="description" content="Tiny">
      </head>
      <body>
        <h1>First heading</h1>
        <h1>Second heading</h1>
        <p>A small amount of text.</p>
        <img src="/hero.jpg">
        <a href="/about?utm_source=email">About</a>
        <a href="https://external.example/resource">External</a>
      </body>
    </html>
    """
    result = analyze_page(
        requested_url="https://example.com/",
        final_url="https://example.com/",
        depth=0,
        status_code=200,
        content_type="text/html; charset=utf-8",
        response_ms=250,
        body=html,
    )

    assert result.title == "Short"
    assert result.images_missing_alt == 1
    assert result.internal_links == ["https://example.com/about"]
    assert result.external_links == ["https://external.example/resource"]
    codes = {issue.code for issue in result.issues}
    assert {
        "title_short",
        "meta_description_short",
        "h1_multiple",
        "canonical_missing",
        "thin_content",
        "image_alt_missing",
        "language_missing",
        "viewport_missing",
    }.issubset(codes)


def test_analyze_healthy_page_avoids_core_metadata_issues():
    words = " ".join(["useful"] * 220)
    html = f"""
    <html lang="en">
      <head>
        <title>A clear and descriptive title for the example landing page</title>
        <meta name="description" content="A detailed and accurate description that explains the purpose and value of this example landing page to prospective visitors.">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <link rel="canonical" href="https://example.com/">
      </head>
      <body><h1>Example landing page</h1><p>{words}</p></body>
    </html>
    """.encode()
    result = analyze_page(
        requested_url="https://example.com/",
        final_url="https://example.com/",
        depth=0,
        status_code=200,
        content_type="text/html",
        response_ms=100,
        body=html,
    )
    codes = {issue.code for issue in result.issues}
    assert "title_missing" not in codes
    assert "meta_description_missing" not in codes
    assert "h1_missing" not in codes
    assert "canonical_missing" not in codes
    assert "thin_content" not in codes


def test_structured_data_decorative_alt_and_http_canonical():
    words = " ".join(["content"] * 220)
    html = f"""
    <html lang="en">
      <head>
        <title>A useful page title that is long enough for search results</title>
        <meta name="description" content="This is a complete page description with enough detail to represent the page accurately in relevant search results and social previews.">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <link rel="canonical" href="http://example.com/page">
        <script type="application/ld+json">{{"@context":"https://schema.org","@type":"Article"}}</script>
      </head>
      <body>
        <h1>Useful heading</h1>
        <p>{words}</p>
        <img src="/decorative.svg" alt="">
        <img src="/meaningful.jpg">
      </body>
    </html>
    """.encode()
    result = analyze_page(
        requested_url="https://example.com/page",
        final_url="https://example.com/page",
        depth=0,
        status_code=200,
        content_type="text/html",
        response_ms=100,
        body=html,
    )
    assert result.structured_data_count == 1
    assert result.images_total == 2
    assert result.images_missing_alt == 1
    codes = {issue.code for issue in result.issues}
    assert "canonical_http" in codes
    assert "mixed_content" not in codes


def test_mixed_content_links_forms_and_browser_metrics_are_separate():
    html = b"""
    <html lang="en">
      <head>
        <title>A sufficiently descriptive and unique page title for testing</title>
        <meta name="description" content="A sufficiently detailed page description created to exercise the security and browser performance audit rules correctly.">
        <meta name="viewport" content="width=device-width">
        <link rel="canonical" href="https://example.com/">
        <script src="http://cdn.example.net/app.js"></script>
      </head>
      <body>
        <h1>Test page</h1>
        <a href="http://legacy.example.net/">Legacy link</a>
        <form action="http://example.com/submit"></form>
      </body>
    </html>
    """
    result = analyze_page(
        requested_url="https://example.com/",
        final_url="https://example.com/",
        depth=0,
        status_code=200,
        content_type="text/html",
        response_ms=100,
        body=html,
        rendered_javascript=True,
        browser_metrics={
            "lcp_ms": 3000,
            "cls": 0.2,
            "fcp_ms": 2000,
            "ttfb_ms": 900,
        },
    )
    codes = {issue.code for issue in result.issues}
    assert {
        "mixed_content",
        "insecure_http_link",
        "insecure_form_action",
        "lcp_slow",
        "cls_high",
        "fcp_slow",
        "ttfb_slow",
    }.issubset(codes)
    assert result.rendered_javascript is True
    assert result.browser_metrics["lcp_ms"] == 3000


def test_nested_local_business_schema_types_are_preserved_as_evidence():
    html = b"""
    <html lang="en"><head>
      <title>A complete local business landing page title for search users</title>
      <meta name="description" content="A complete description for a verified local business page with useful details for prospective customers and search engines.">
      <meta name="viewport" content="width=device-width">
      <link rel="canonical" href="https://example.com/">
      <script type="application/ld+json">
        {"@context":"https://schema.org","@graph":[
          {"@type":"LocalBusiness","address":{"@type":"PostalAddress"}},
          {"@type":"GeoCoordinates"}
        ]}
      </script>
    </head><body><h1>Local business</h1><p>Useful local information.</p></body></html>
    """
    result = analyze_page(
        requested_url="https://example.com/",
        final_url="https://example.com/",
        depth=0,
        status_code=200,
        content_type="text/html",
        response_ms=100,
        body=html,
    )
    assert result.structured_data_count == 1
    assert result.structured_data_types == [
        "GeoCoordinates",
        "LocalBusiness",
        "PostalAddress",
    ]


def test_competitor_gap_checks_capture_social_schema_security_and_encoding():
    words = " ".join(["useful"] * 220)
    html = f"""
    <html lang="en"><head>
      <title>A complete homepage title designed for relevant search users</title>
      <meta name="description" content="A complete and accurate homepage description with enough useful detail to represent this organization in search results.">
      <meta name="viewport" content="width=device-width">
      <link rel="canonical" href="https://example.com/">
      <meta property="og:title" content="Example">
      <script type="application/ld+json">{{not valid json}}</script>
    </head><body>
      <h1>Example organization</h1><p>{words}</p>
      <a href="https://external.example/" target="_blank">External resource</a>
    </body></html>
    """.encode()
    result = analyze_page(
        requested_url="https://example.com/",
        final_url="https://example.com/",
        depth=0,
        status_code=200,
        content_type="text/html",
        response_ms=100,
        body=html,
        response_headers={"content-type": "text/html"},
    )
    codes = {issue.code for issue in result.issues}
    assert {
        "charset_missing",
        "structured_data_invalid",
        "structured_data_missing",
        "favicon_missing",
        "open_graph_incomplete",
        "twitter_card_missing",
        "unsafe_blank_link",
        "hsts_missing",
    }.issubset(codes)
    assert result.structured_data_invalid == 1
    assert result.open_graph is True
    assert result.open_graph_complete is False


def test_complete_competitor_gap_metadata_avoids_new_findings():
    words = " ".join(["useful"] * 220)
    html = f"""
    <html lang="en"><head>
      <meta charset="utf-8">
      <title>A complete homepage title designed for relevant search users</title>
      <meta name="description" content="A complete and accurate homepage description with enough useful detail to represent this organization in search results.">
      <meta name="viewport" content="width=device-width">
      <link rel="canonical" href="https://example.com/">
      <link rel="icon" href="/favicon.ico">
      <meta property="og:title" content="Example">
      <meta property="og:description" content="Example description">
      <meta property="og:url" content="https://example.com/">
      <meta property="og:image" content="https://example.com/social.jpg">
      <meta name="twitter:card" content="summary_large_image">
      <script type="application/ld+json">
        {{"@context":"https://schema.org","@type":"Organization","name":"Example"}}
      </script>
    </head><body>
      <h1>Example organization</h1><p>{words}</p>
      <a href="https://external.example/" target="_blank" rel="noopener">External resource</a>
    </body></html>
    """.encode()
    result = analyze_page(
        requested_url="https://example.com/",
        final_url="https://example.com/",
        depth=0,
        status_code=200,
        content_type="text/html",
        response_ms=100,
        body=html,
        response_headers={"strict-transport-security": "max-age=31536000"},
    )
    codes = {issue.code for issue in result.issues}
    assert not {
        "charset_missing",
        "structured_data_invalid",
        "structured_data_missing",
        "identity_schema_missing",
        "favicon_missing",
        "open_graph_incomplete",
        "twitter_card_missing",
        "unsafe_blank_link",
        "hsts_missing",
    }.intersection(codes)
    assert result.open_graph_complete is True
    assert result.twitter_card is True
    assert result.favicon is True
    assert result.charset is True
