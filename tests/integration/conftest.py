"""Fixtures for smoke tests against a running `docker compose up --wait` stack."""
import os
from pathlib import Path

import httpx
import pytest

BASE_URL = os.environ.get("COMPASS_BASE_URL", "http://127.0.0.1:8080")
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def _owner_token():
    token = os.environ.get("LOCAL_OWNER_TOKEN")
    if token:
        return token
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == "LOCAL_OWNER_TOKEN":
                return value.strip().strip("'\"")
    pytest.fail("LOCAL_OWNER_TOKEN must be set in the environment or in .env, as for docker compose")


@pytest.fixture(scope="session")
def owner_token():
    return _owner_token()


@pytest.fixture(scope="session")
def client(owner_token):
    """Every response, including rejections, is checked for an owner-token leak."""
    def no_token_leak(response):
        response.read()
        assert owner_token not in response.text
        for name, value in response.headers.multi_items():
            assert owner_token not in name and owner_token not in value

    with httpx.Client(base_url=BASE_URL, timeout=10, follow_redirects=False,
                      event_hooks={"response": [no_token_leak]}) as http:
        yield http
