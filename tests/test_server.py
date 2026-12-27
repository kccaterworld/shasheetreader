"""The web server's start-up: its log, and the file it can also keep (LOG_FILE)."""

from __future__ import annotations

import re
import subprocess
import sys

import pytest

from shasheetreader.web import server

STAMP = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} ")

# Logging is set up once per process, so the configured log runs in a Python of its own.
LOG_SOME = """
import logging.config, sys
from pathlib import Path
from shasheetreader.web.server import logging_config
logging.config.dictConfig(logging_config(Path(sys.argv[1])))
logging.getLogger("shasheetreader.web.app").warning("shared links do not work")
logging.getLogger("uvicorn.error").info("Uvicorn running")
logging.getLogger("uvicorn.access").info(
    '%s - "%s %s HTTP/%s" %d', "127.0.0.1:5", "GET", "/.env", "1.1", 404
)
"""


def test_the_log_also_goes_to_a_file_with_times(tmp_path):
    path = tmp_path / "server.log"
    run = subprocess.run(
        [sys.executable, "-c", LOG_SOME, str(path)],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3, lines  # each line once, uvicorn's included
    assert all(STAMP.match(line) for line in lines), lines
    assert lines[0].endswith("WARNING shasheetreader.web.app: shared links do not work")
    assert lines[1].endswith("INFO uvicorn.error: Uvicorn running")
    assert lines[2].endswith('INFO uvicorn.access: 127.0.0.1:5 - "GET /.env HTTP/1.1" 404')
    # The terminal shows what it showed before there was a file.
    assert "WARNING shasheetreader.web.app: shared links do not work" in run.stderr
    assert "INFO:     Uvicorn running" in run.stderr
    assert 'INFO:     127.0.0.1:5 - "GET /.env HTTP/1.1" 404 Not Found' in run.stdout


def test_no_log_file_unless_one_is_named():
    assert server.log_file("") is None
    assert server.log_file("  ") is None
    config = server.logging_config(None)
    assert "file" not in config["handlers"]
    assert config["root"]["handlers"] == ["app"]
    assert config["loggers"]["uvicorn.access"]["handlers"] == ["access"]


def test_the_log_file_stays_small(tmp_path):
    handler = server.logging_config(tmp_path / "server.log")["handlers"]["file"]
    assert handler["class"] == "logging.handlers.RotatingFileHandler"
    assert handler["maxBytes"] * (handler["backupCount"] + 1) <= 10_000_000


def test_the_log_folder_is_made_for_its_owner_only(tmp_path):
    wanted = tmp_path / "logs" / "server.log"
    assert server.log_file(f" {wanted} ") == wanted
    assert wanted.exists()
    assert wanted.parent.stat().st_mode & 0o777 == 0o700


def test_a_log_file_that_cannot_be_written_stops_the_server_plainly(tmp_path):
    (tmp_path / "taken").write_text("")
    with pytest.raises(SystemExit, match=r"Can't write the log file .*Set LOG_FILE"):
        server.log_file(str(tmp_path / "taken" / "server.log"))
