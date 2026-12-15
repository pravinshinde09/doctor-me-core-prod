import pytest

from doctor_me import config


@pytest.mark.parametrize(("raw", "expected"), [("1", 1), ("65535", 65535)])
def test_integer_environment_values_accept_valid_bounds(raw, expected):
    assert config._int_env("TEST_SETTING", raw, minimum=1, maximum=65535) == expected


@pytest.mark.parametrize("raw", ["0", "65536", "not-a-number"])
def test_integer_environment_values_reject_invalid_values(raw):
    with pytest.raises(ValueError, match="TEST_SETTING"):
        config._int_env("TEST_SETTING", raw, minimum=1, maximum=65535)


@pytest.mark.parametrize("url", [
    "https://api.example.com/v1/chat",
    "http://localhost:5000/chat",
])
def test_llm_url_accepts_absolute_http_urls(url):
    assert config._validate_url("LLM_URL", url) is None


@pytest.mark.parametrize("url", [
    "not-a-url",
    "ftp://api.example.com/chat",
    "https://user:password@api.example.com/chat",
    "https://api.example.com/chat?token=secret",
])
def test_llm_url_rejects_invalid_urls(url):
    with pytest.raises(ValueError, match="LLM_URL"):
        config._validate_url("LLM_URL", url)


@pytest.mark.parametrize("origin", ["https://app.example.com", "http://localhost:8080"])
def test_allowed_origin_accepts_origin_only(origin):
    assert config._validate_origin(origin) is None


@pytest.mark.parametrize("origin", [
    "https://app.example.com/path",
    "https://user:password@app.example.com",
    "ftp://app.example.com",
])
def test_allowed_origin_rejects_non_origins(origin):
    with pytest.raises(ValueError, match="ALLOWED_ORIGINS"):
        config._validate_origin(origin)


def test_app_startup_requires_an_ai_key(monkeypatch):
    monkeypatch.setattr(config, "LLM_API_KEY", None)
    with pytest.raises(ValueError, match="LLM_API_KEY or OPENROUTER_API_KEY"):
        config.validate_config(require_ai_key=True)


def test_firebase_credentials_are_not_required_for_startup():
    assert config.validate_config(require_ai_key=False) is None
