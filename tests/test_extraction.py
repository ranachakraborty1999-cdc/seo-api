import pytest
from bs4 import BeautifulSoup

from app.analyzer import (
    extract_contact_intelligence,
    is_valid_email,
    is_valid_phone,
    is_valid_social_url,
)


def test_is_valid_phone():
    # Valid phone numbers
    assert is_valid_phone("+1 (555) 234-5678")
    assert is_valid_phone("9876543210")
    assert is_valid_phone("+44 20 7946 0958")

    # Invalid phone numbers (false positives)
    assert not is_valid_phone("00000000")  # All zeros
    assert not is_valid_phone("1111111111")  # All same digits
    assert not is_valid_phone("00110000")  # Binary string
    assert not is_valid_phone("1000-100 1000")  # Calculator expression
    assert not is_valid_phone("104.25.243.36")  # IP address
    assert not is_valid_phone("1234")  # Too short


def test_is_valid_email():
    # Valid emails
    assert is_valid_email("support@prepostseo.com")
    assert is_valid_email("john.doe@company.co.uk")

    # Invalid emails
    assert not is_valid_email("email@104.25.243.36")  # IP domain
    assert not is_valid_email("user@example.com")  # Disallowed domain
    assert not is_valid_email("user@test.com")  # Disallowed domain
    assert not is_valid_email("logo.png@prepostseo.com")  # Image extension prefix
    assert not is_valid_email("user%20name@company.com")  # Percent encoded


def test_is_valid_social_url():
    # Valid social profile URLs
    assert is_valid_social_url("twitter", "https://twitter.com/prepostseo")
    assert is_valid_social_url("facebook", "https://facebook.com/prepostseo")
    assert is_valid_social_url("linkedin", "https://linkedin.com/company/prepostseo")

    # Invalid social URLs (sharing, intent, compose paths)
    assert not is_valid_social_url("twitter", "https://twitter.com/intent/tweet?text=hello")
    assert not is_valid_social_url("facebook", "https://facebook.com/sharer/sharer.php?u=http")
    assert not is_valid_social_url("linkedin", "https://linkedin.com/authwall?trk=... ")
    assert not is_valid_social_url("twitter", "https://twitter.com/home")


def test_extract_contact_intelligence():
    html = """
    <html>
      <body>
        <footer>
          <a href="tel:+15552345678">Call Us</a>
          <a href="mailto:support@prepostseo.com">Email Us</a>
          <a href="https://twitter.com/prepostseo">Twitter</a>
          <a href="https://twitter.com/intent/tweet?text=share">Share on Twitter</a>
          <p>Contact: +1 (555) 234-5678</p>
          <p>Binary text: 00000000 00110000</p>
        </footer>
      </body>
    </html>
    """
    soup = BeautifulSoup(html, "html.parser")
    data = extract_contact_intelligence(soup, "https://prepostseo.com", html)

    assert "+15552345678" in data.phones or "+1 (555) 234-5678" in data.phones
    assert "00000000" not in data.phones
    assert "00110000" not in data.phones
    assert "support@prepostseo.com" in data.emails
    assert "https://twitter.com/prepostseo" in data.social_links.get("twitter", [])
    assert "https://twitter.com/intent/tweet?text=share" not in data.social_links.get("twitter", [])
