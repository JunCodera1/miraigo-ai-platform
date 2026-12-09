"""Entrypoint: ``practice-engine``."""

from __future__ import annotations

import logging
import os

import uvicorn

from practice_engine.config import get_settings


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        logging.getLogger("practice_engine").warning(
            "ANTHROPIC_API_KEY is not set: every request will fail until it is"
        )
    uvicorn.run(
        "practice_engine.app:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        log_config=None,
    )


if __name__ == "__main__":
    run()
