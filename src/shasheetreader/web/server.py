"""Run the web app: `shasheetreader-web` (one process: the job queue lives in memory)."""

from __future__ import annotations

import argparse
import logging
import os

import uvicorn

from shasheetreader.web.app import create_app


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="shasheetreader-web", description=__doc__.splitlines()[0])
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    args = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # proxy_headers off: the app reads X-Forwarded-For itself, as far as FORWARDED_HOPS trusts.
    uvicorn.run(create_app(), host=args.host, port=args.port, workers=1, proxy_headers=False)


if __name__ == "__main__":
    main()
