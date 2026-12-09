"""Phase 0 foundation tests for environment loading, DB config, and health endpoint."""

import os
from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import Client

from config.env import (
    get_database_config,
    get_required_env,
    load_project_env,
    parse_bool,
    parse_csv,
)


def test_parse_bool():
    assert parse_bool("True") is True
    assert parse_bool("1") is True
    assert parse_bool("yes") is True
    assert parse_bool("false") is False
    assert parse_bool("0") is False
    assert parse_bool(None, default=True) is True
    assert parse_bool("", default=False) is False


def test_parse_csv():
    assert parse_csv("localhost, 127.0.0.1 ,") == ["localhost", "127.0.0.1"]
    assert parse_csv("") == []
    assert parse_csv(None) == []


def test_get_required_env_raises_when_missing(monkeypatch):
    monkeypatch.delenv("PHASE0_TEST_VAR", raising=False)
    with pytest.raises(ImproperlyConfigured):
        get_required_env("PHASE0_TEST_VAR")


def test_load_project_env_reads_dotenv_file(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("PHASE0_DOTENV_SAMPLE", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("PHASE0_DOTENV_SAMPLE=loaded_from_file\n", encoding="utf-8")

    loaded_path = load_project_env(tmp_path)

    assert loaded_path == env_file
    assert os.getenv("PHASE0_DOTENV_SAMPLE") == "loaded_from_file"


def test_get_database_config_parses_mysql_url(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL",
        "mysql://dbuser@localhost:3306/universal_software_assistant",
    )
    config = get_database_config()

    assert config["ENGINE"] == "django.db.backends.mysql"
    assert config["NAME"] == "universal_software_assistant"
    assert config["HOST"] == "localhost"
    assert config["PORT"] == 3306
    assert config["OPTIONS"]["charset"] == "utf8mb4"


def test_get_database_config_rejects_non_mysql_url(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost:5432/testdb")
    with pytest.raises(ImproperlyConfigured):
        get_database_config()


def test_health_check_endpoint():
    client = Client()
    response = client.get("/api/health/")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "universal-software-assistant",
    }
