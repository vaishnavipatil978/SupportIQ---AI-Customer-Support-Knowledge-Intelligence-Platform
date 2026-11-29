import pytest
from pydantic import ValidationError

from app.core.config import Settings


def _no_env_settings(**kwargs: object) -> Settings:
    return Settings(_env_file=None, **kwargs)  # type: ignore[arg-type]


def test_settings_require_jwt_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(ValidationError):
        _no_env_settings()


def test_settings_reject_short_jwt_secret() -> None:
    with pytest.raises(ValidationError):
        _no_env_settings(jwt_secret="too-short")


def test_settings_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET", "x" * 40)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("CORS_ORIGINS", '["https://support.example.com"]')
    s = _no_env_settings()
    assert s.app_env == "production"
    assert s.is_production
    assert s.cors_origins == ["https://support.example.com"]


def test_secret_is_masked_in_repr() -> None:
    secret = "s" * 40
    s = _no_env_settings(jwt_secret=secret)
    assert secret not in repr(s)
    assert secret not in str(s.model_dump())


def test_invalid_log_level_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _no_env_settings(jwt_secret="s" * 40, log_level="VERBOSE")
