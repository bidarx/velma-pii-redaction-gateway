"""Log hygiene for the HTTP and WebSocket server.

uvicorn logs the request line and headers of every WebSocket handshake, and at ``debug`` every
frame. That puts the gateway token (``/ws?token=...`` at info, ``Authorization: Bearer ...`` at
debug) and caller audio (``< BINARY ...``) in the log. This filter sits on uvicorn's loggers, so
it runs before any handler sees a record:

* ``token=`` and ``api_key=`` values are masked wherever they appear;
* ``Authorization`` header lines are dropped;
* ``BINARY`` frame lines are dropped (caller audio, and redacted audio going back).
"""

from __future__ import annotations

import logging
import re

LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")

_SECRET_PARAM = re.compile(r"((?:token|api_key)=)[^&\s'\"]*", re.I)
_AUTH_LINE = re.compile(r"^[<>]\s*authorization\s*:", re.I)
_BINARY_FRAME = re.compile(r"^[<>]\s*BINARY\b")


class UvicornLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if _AUTH_LINE.match(message) or _BINARY_FRAME.match(message):
            return False
        masked = _SECRET_PARAM.sub(r"\1***", message)
        if masked != message:
            record.msg = masked
            record.args = ()
        return True


_FILTER = UvicornLogFilter()


def install_log_filters() -> None:
    """Attach the filter to the uvicorn loggers. Safe to call more than once.

    Call it after ``uvicorn.Config(...)`` is built: the constructor configures uvicorn's own
    logging, and this must come last.
    """
    for name in LOGGERS:
        logger = logging.getLogger(name)
        if _FILTER not in logger.filters:
            logger.addFilter(_FILTER)


def remove_log_filters() -> None:
    for name in LOGGERS:
        logging.getLogger(name).removeFilter(_FILTER)
