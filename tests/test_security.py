import pytest

from app.security import UnsafeUrlError, is_public_ip, normalize_url


def test_normalize_url():
    assert normalize_url("Example.COM/path#fragment") == "https://example.com/path"


@pytest.mark.parametrize(
    "value",
    [
        "http://localhost/",
        "http://127.0.0.1/",
        "file:///etc/passwd",
        "http://user:password@example.com/",
        "https://example.com:8443/",
    ],
)
def test_rejects_unsafe_url_shapes(value):
    with pytest.raises(UnsafeUrlError):
        normalize_url(value)


def test_public_ip_detection():
    assert is_public_ip("1.1.1.1")
    assert not is_public_ip("127.0.0.1")
    assert not is_public_ip("10.0.0.1")
    assert not is_public_ip("169.254.169.254")
    assert not is_public_ip("::1")
