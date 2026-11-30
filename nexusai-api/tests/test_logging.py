import logging

import pytest

from app.logging import configure_logging


@pytest.fixture
def restore_logging():
    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    yield
    root.handlers[:], root.level = saved[0], saved[1]
    for name in ("pymongo", "httpx", "httpx2", "httpcore", "httpcore2"):
        logging.getLogger(name).setLevel(logging.NOTSET)


def test_pymongo_heartbeats_are_kept_out_of_debug_logs(restore_logging):
    configure_logging("DEBUG", json_logs=False)
    assert logging.getLogger().level == logging.DEBUG
    assert logging.getLogger("pymongo").getEffectiveLevel() == logging.INFO


def test_pymongo_follows_a_quieter_root_level(restore_logging):
    configure_logging("WARNING", json_logs=True)
    assert logging.getLogger("pymongo").getEffectiveLevel() == logging.WARNING


def test_http_client_logs_cannot_leak_api_keys_in_urls(restore_logging, capsys):
    configure_logging("DEBUG", json_logs=False)
    for name in ("httpx2", "httpcore2"):
        assert logging.getLogger(name).getEffectiveLevel() == logging.WARNING
    logging.getLogger("httpx2").info(
        'HTTP Request: POST https://translation.googleapis.com/v2?key=SECRET "HTTP/1.1 200 OK"'
    )
    logging.getLogger("httpcore2.http11").debug("receive_response_headers.started")
    assert "SECRET" not in capsys.readouterr().out
