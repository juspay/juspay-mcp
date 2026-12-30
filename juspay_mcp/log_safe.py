# Copyright 2025 Juspay
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0.txt

"""Helpers for writing log lines that never carry tokens, IDs or PII."""

import importlib.util
import json
import logging
import os
import re
import traceback
from urllib.parse import urlparse

import httpx


def safe_url(url) -> str:
    """Return only the host of a URL, for logging.

    Paths, query strings and embedded credentials can carry IDs or tokens, so
    none of them are kept.
    """
    try:
        return urlparse(str(url)).hostname or "[unknown-host]"
    except Exception:
        return "[unparseable-url]"


def safe_exc(exc: BaseException) -> str:
    """Describe an exception without its message.

    Exception messages can embed URLs, response bodies or request data, so
    only the class name (and the HTTP status for httpx errors) is returned.
    """
    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
        return f"{type(exc).__name__}(status={exc.response.status_code})"
    return type(exc).__name__


def safe_validation_error(exc: BaseException) -> str:
    """Field names and error types of a validation failure, never the values."""
    if not callable(getattr(exc, "errors", None)):
        return type(exc).__name__
    return "; ".join(
        f"{'.'.join(map(str, error['loc'])) or 'payload'}: {error['type']}"
        for error in exc.errors()
    )


# Libraries whose log messages can carry request data or exception text.
_REDACTED_LIBRARIES = tuple(
    importlib.util.find_spec(name).submodule_search_locations[0] + os.sep
    for name in ("mcp", "httpx", "httpcore", "asyncio")
)


def install_safe_logging() -> None:
    """Strip data from every log record, including ones libraries write.

    A record factory applies to all loggers and handlers, however and whenever
    they are configured. Library messages are replaced with their origin, and
    tracebacks are reduced to the exception class and the code locations.
    """
    make_record = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = make_record(*args, **kwargs)
        if record.pathname.startswith(_REDACTED_LIBRARIES):
            record.msg = f"{record.levelname} in {record.module}.{record.funcName} (details withheld)"
            record.args = ()
        if record.exc_info and record.exc_info[0]:
            exc_type, _, tb = record.exc_info
            frames = " <- ".join(
                f"{os.path.basename(f.filename)}:{f.lineno} {f.name}"
                for f in reversed(traceback.extract_tb(tb)[-5:])
            )
            record.msg = f"{record.getMessage().strip()} [{exc_type.__name__} at {frames}]"
            record.args = ()
            record.exc_info = None
        return record

    logging.setLogRecordFactory(factory)


# Upstream error bodies are shown to the model, and
# they often echo the request. Keep them useful for self-correction, but strip
# secrets and cap the size.
_SECRET_KEY_PARTS = (
    "password",
    "secret",
    "token",
    "apikey",
    "api_key",
    "authorization",
    "cookie",
    "cvv",
    "cardnumber",
    "card_number",
    "email",
    "phone",
    "mobile",
    "vpa",
)
_SECRET_HEADERS = ("authorization", "x-web-logintoken", "cookie", "x-api-key", "juspay_token")
_MAX_ERROR_CHARS = 500
_REDACTED = "[REDACTED]"


def _redact_error_body(value):
    if isinstance(value, dict):
        return {
            k: (
                _REDACTED
                if any(p in str(k).lower() for p in _SECRET_KEY_PARTS)
                and v is not None
                and not isinstance(v, (dict, list))
                else _redact_error_body(v)
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact_error_body(v) for v in value]
    return value


def safe_upstream_error(response) -> str:
    """Upstream error body that is safe to put in an exception message.

    Secret-looking JSON fields and any credential the request carried are
    replaced with ``[REDACTED]``, and the result is truncated.
    """
    if response is None:
        return "Unknown error"
    try:
        text = response.text
    except Exception:
        return "Unknown error"

    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, (dict, list)):
        redacted = _redact_error_body(parsed)
        if redacted != parsed:
            text = json.dumps(redacted, ensure_ascii=False)

    try:
        for name, value in response.request.headers.items():
            if name.lower() not in _SECRET_HEADERS:
                continue
            for candidate in {value, value.rsplit(" ", 1)[-1]}:
                if len(candidate) >= 8:
                    text = text.replace(candidate, _REDACTED)
    except Exception:
        pass

    if len(text) > _MAX_ERROR_CHARS:
        text = text[:_MAX_ERROR_CHARS] + "...[truncated]"
    return text


_URL_IN_TEXT = re.compile(r"https?://[^\s'\"<>)]+")
_INLINE_SECRET = re.compile(
    r"(?i)\b(authorization|x-web-logintoken|cookie|x-api-key|juspay_token|api[_-]?key|password|secret|token)\b(\s*[:=]\s*)(Bearer\s+|Basic\s+)?[^\s,;'\"}&]+"
)
_MAX_TOOL_ERROR_CHARS = 800


def safe_tool_error(exc: BaseException) -> str:
    """Error text that is safe to return to the model.

    Keeps the message useful (validation errors, redacted upstream error bodies)
    but cuts URLs down to their host, masks
    inline credentials, and caps the length.
    """
    try:
        text = str(exc)
    except Exception:
        return type(exc).__name__
    text = _URL_IN_TEXT.sub(lambda m: safe_url(m.group(0)), text)
    text = _INLINE_SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}{_REDACTED}", text)
    if len(text) > _MAX_TOOL_ERROR_CHARS:
        text = text[:_MAX_TOOL_ERROR_CHARS] + "...[truncated]"
    return text or type(exc).__name__
