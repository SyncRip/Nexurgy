"""Log set-up shared by the worker processes (``app.worker``, ``app.eval_worker``); standard library only.

Both call ``logging.basicConfig(level=logging.INFO, ...)``, which also lets every library log at INFO. The HTTP clients do:
httpx and httpx2 (openai 3.x) write ``HTTP Request: POST <url> ...`` for each request, so a model request's URL (the
gateway host) would reach the worker's log. The API process sets no root level and logs none (``main._evaluation_log``).
"""

from __future__ import annotations

import logging

#: Loggers of the HTTP client libraries (httpx / httpx2 log each request's URL at INFO; httpcore / httpcore2 at DEBUG).
HTTP_CLIENT_LOGGERS = ("httpx", "httpx2", "httpcore", "httpcore2")


def quiet_http_clients() -> None:
    """Raise the HTTP client loggers to WARNING (a higher level is kept); no other logger changes."""
    for name in HTTP_CLIENT_LOGGERS:
        logger = logging.getLogger(name)
        if logger.level < logging.WARNING:
            logger.setLevel(logging.WARNING)
