from bs4 import BeautifulSoup

from app.ai_readiness import page_evidence, score_site
from app.models import PageResult


def test_page_evidence_scores_direct_answers_schema_and_eeat():
    html = """
    <html><body>
      <div class="byline">By Jane Expert</div><time>2026-08-21</time>
      <h2>What is an SEO audit?</h2><p>An SEO audit identifies technical and content problems that limit search visibility.</p>
      <a href="https://developers.google.com/search/docs">Google documentation</a>
      <h2>FAQ</h2><p>Frequently asked questions provide concise answers for readers.</p>
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    result = page_evidence(
        soup, {"Article", "FAQPage", "Organization"}, 1, 0,
        ["https://developers.google.com/search/docs"],
    )
    assert result["schema"]["score"] >= 80
    assert result["answerFormatting"]["score"] == 100
    assert result["eeat"]["signals"]["authorByline"] is True
    assert result["eeat"]["signals"]["credibleOutboundCitations"] is True


async def test_site_score_uses_five_weighted_factors(monkeypatch):
    class Response:
        def __init__(self, status_code, text):
            self.status_code, self.text = status_code, text

    class Client:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def get(self, url):
            if url.endswith("robots.txt"):
                return Response(200, "User-agent: *\nAllow: /")
            return Response(200, "# Compassly AI content guide")

    monkeypatch.setattr("app.ai_readiness.httpx.AsyncClient", Client)
    page = PageResult(
        url="https://example.com/", final_url="https://example.com/", depth=0,
        status_code=200, content_type="text/html", response_ms=10, size_bytes=100,
        word_count=500,
        ai_readiness={
            "schema": {"score": 80, "typesFound": ["Organization"]},
            "answerFormatting": {"score": 80, "checks": []},
            "eeat": {"score": 80, "signals": {"authorByline": True}},
        },
    )
    result = await score_site("https://example.com/", [page])
    assert result["subScores"] == {
        "crawlerAccess": 100, "schema": 80, "answerFormatting": 80,
        "eeat": 80, "llmsTxt": 100,
    }
    assert result["overallScore"] == 87
    assert result["cacheTtlHours"] == 72
