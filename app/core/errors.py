# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Error responses in the shape of the Java service.

The Java API answered every error with ``{"code": <status>, "message": <text>}``
(ApiExceptionMapper/ApiError) and the webportal reads ``response.data.message``
to display failures. FastAPI's default body is ``{"detail": <text>}``; both
keys are returned so that the portal, the CLI tools and OpenAPI-style clients
all get what they expect.
"""

import logging

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


def error_detail(exc: Exception) -> str:
    """Message of an exception, falling back to its type.

    Some exceptions carry no message at all (httpx timeouts, for instance),
    which would answer 500 with an empty detail and log nothing usable.
    """
    return str(exc) or type(exc).__name__


def error_body(code: int, message: str) -> dict:
    return {"code": code, "message": message, "detail": message}


def _message(detail: object) -> str:
    return detail if isinstance(detail, str) else str(detail)


def _cause(exc: BaseException) -> BaseException | None:
    return exc.__cause__ or exc.__context__


def _log_http_exception(request: Request, exc: StarletteHTTPException) -> None:
    """Log an error response with what is needed to understand it.

    Server errors come with the traceback of the exception they were raised
    from: the services wrap the real cause in a generic message ("Get OAR job
    details error"), which alone tells nothing. Client errors are logged in
    one line so that support can see why a request was refused; 401 is left
    to the access log, every anonymous probe would log one.
    """
    where = f"{request.method} {request.url.path}"
    if exc.status_code >= 500:
        cause = _cause(exc)
        logger.error(
            "%s -> %d %s",
            where,
            exc.status_code,
            exc.detail,
            exc_info=(type(cause), cause, cause.__traceback__) if cause else None,
        )
    elif exc.status_code != status.HTTP_401_UNAUTHORIZED:
        logger.info("%s -> %d %s", where, exc.status_code, exc.detail)


def _challenge(
    request: Request, headers: dict[str, str] | None
) -> dict[str, str] | None:
    """A request of a script (X-Requested-With: XMLHttpRequest, sent by the
    portal) gets a Bearer challenge instead of Basic: the browser would show
    its native Basic prompt (an expired session cookie, a wrong password)"""
    if (
        headers
        and headers.get("WWW-Authenticate", "").startswith("Basic")
        and request.headers.get("x-requested-with", "").lower() == "xmlhttprequest"
    ):
        return {**headers, "WWW-Authenticate": "Bearer"}
    return headers


async def http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    _log_http_exception(request, exc)
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(exc.status_code, _message(exc.detail)),
        headers=_challenge(request, exc.headers),
    )


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    # Literal code: Starlette renamed the constant (UNPROCESSABLE_ENTITY is
    # deprecated) and the new name is missing from the older releases allowed
    # by the fastapi requirement
    code = 422
    # Location and message only: the rejected input may hold a password
    problems = [
        f"{'.'.join(str(p) for p in err.get('loc', ()))}: {err.get('msg', '')}"
        for err in exc.errors()
    ]
    logger.info("%s %s -> %d %s", request.method, request.url.path, code, problems)
    return JSONResponse(
        status_code=code,
        content={
            "code": code,
            "message": _message(exc.errors()),
            "detail": exc.errors(),
        },
    )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
