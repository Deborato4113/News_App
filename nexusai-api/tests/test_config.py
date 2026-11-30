import pytest
from pydantic import ValidationError

from app.config import Settings


def test_node_env_is_accepted_as_an_alias(monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("NODE_ENV", "production")
    monkeypatch.setenv("JWT_SECRET", "x" * 40)
    settings = Settings(_env_file=None)
    assert settings.is_production
    assert settings.effective_log_level == "INFO"


def test_defaults_match_the_express_backend(monkeypatch):
    for name in ("APP_ENV", "NODE_ENV", "MONGODB_DEFAULT_DB", "JWT_EXPIRES_IN", "LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(_env_file=None)
    assert settings.mongodb_default_db == "test"  # mongoose's default database name
    assert settings.jwt_expires_in == "7d"
    assert settings.effective_log_level == "DEBUG"


def test_production_refuses_to_start_without_a_jwt_secret(monkeypatch):
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(ValidationError, match="JWT_SECRET"):
        Settings(_env_file=None, app_env="production", jwt_secret="")


def test_log_level_can_be_overridden():
    assert Settings(_env_file=None, log_level="warning").effective_log_level == "WARNING"
