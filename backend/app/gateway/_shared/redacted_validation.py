"""A route class whose validation errors never echo what the client sent (plan Q23).

FastAPI's default 422 puts the offending value into ``input`` (and parser details into ``ctx``). On a
route whose body carries a password that means the rejected password — and, when the body is not a JSON
object at all (an array, a bare string, form-encoded text, truncated JSON), the **whole body**, which
may be a perfectly valid password — comes straight back in the error. Declaring the field as ``Any``
cannot prevent that; dropping ``input``/``ctx`` from every entry, for every route of the router, can.

Kept in ``_shared`` (not in a router module) so ``routers/auth.py`` and ``routers/auth_admin.py`` can both
use it without importing each other.
"""

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute


class RedactedValidationRoute(APIRoute):
    """Routes whose failed validation answers with ``type``/``loc``/``msg`` only.

    The 422 keeps FastAPI's default list shape (``{"detail": [{...}, ...]}``) and the three fields the
    frontend reads; only ``input`` and ``ctx`` are dropped. Errors a route raises itself
    (``HTTPException`` with a structured ``detail``) are not validation errors and pass through untouched.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def redacted_handler(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                detail = [{"type": error["type"], "loc": list(error["loc"]), "msg": error["msg"]} for error in exc.errors()]
                return JSONResponse(status_code=422, content={"detail": detail})

        return redacted_handler
