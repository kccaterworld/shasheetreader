"""Run the web app: `shasheetreader-web` (one process: the job queue lives in memory)."""

from __future__ import annotations

import argparse
import copy
import logging
import logging.config
import os
from pathlib import Path
from typing import Any

import uvicorn
from dotenv import load_dotenv
from uvicorn.config import LOGGING_CONFIG

from shasheetreader.web.app import create_app

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
# A host left on for weeks logs all day (scanners try hundreds of paths), so the file rotates:
# at most LOG_FILES_KEPT older files of LOG_FILE_BYTES each, beside the current one.
LOG_FILE_BYTES = 1_000_000
LOG_FILES_KEPT = 5

log = logging.getLogger(__name__)


def log_file(setting: str) -> Path | None:
    """The file LOG_FILE names, made ready to write, or None when it is blank.

    Checked before logging is set up, so a path that can't be written stops the server with a
    plain message rather than a traceback from the logging machinery."""
    if not setting.strip():
        return None
    path = Path(setting.strip()).expanduser()
    try:
        # Owner-only: request lines carry shared-link and job ids, which open people's scores.
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with path.open("a", encoding="utf-8"):
            pass
    except OSError as exc:
        raise SystemExit(
            f"Can't write the log file {path} ({exc}). "
            "Set LOG_FILE to a file you can write, or leave it empty for no log file."
        ) from exc
    return path


def logging_config(path: Path | None) -> dict[str, Any]:
    """The terminal output as before: uvicorn's own lines in its format, the app's with times.
    With a path, every line also goes to that file, each with its time."""
    config = copy.deepcopy(LOGGING_CONFIG)
    config["formatters"]["plain"] = {"format": LOG_FORMAT}
    config["handlers"]["app"] = {
        "class": "logging.StreamHandler",
        "formatter": "plain",
        "stream": "ext://sys.stderr",
    }
    config["root"] = {"level": "INFO", "handlers": ["app"]}
    if path is not None:
        config["handlers"]["file"] = {
            "class": "logging.handlers.RotatingFileHandler",
            "formatter": "plain",
            "filename": str(path),
            "maxBytes": LOG_FILE_BYTES,
            "backupCount": LOG_FILES_KEPT,
            "encoding": "utf-8",
        }
        # uvicorn's loggers don't pass their lines on to the root, so each gets the file too.
        loggers = config["loggers"]
        for logger in (config["root"], loggers["uvicorn"], loggers["uvicorn.access"]):
            logger["handlers"].append("file")
    return config


def main(argv: list[str] | None = None) -> None:
    # A local .env, if there is one, for the settings below; the Space sets them as secrets.
    # Loaded here, not on import, so tests never see the developer's real keys.
    load_dotenv()
    ap = argparse.ArgumentParser(prog="shasheetreader-web", description=__doc__.splitlines()[0])
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    args = ap.parse_args(argv)
    path = log_file(os.environ.get("LOG_FILE", ""))
    logging.config.dictConfig(logging_config(path))
    if path is not None:
        log.info("the log is also kept in %s", path)
    # proxy_headers off: the app reads X-Forwarded-For itself, as far as FORWARDED_HOPS trusts.
    # log_config None: uvicorn's logging is set up above, with the rest.
    uvicorn.run(
        create_app(),
        host=args.host,
        port=args.port,
        workers=1,
        proxy_headers=False,
        log_config=None,
    )


if __name__ == "__main__":
    main()
