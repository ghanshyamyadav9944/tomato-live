from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message


def body(status, code, message):
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def register(app):
    @app.exception_handler(ApiError)
    async def api_error(_, e: ApiError):
        return body(e.status, e.code, e.message)

    @app.exception_handler(HTTPException)
    async def http_error(_, e: HTTPException):
        return body(e.status_code, "HTTP_ERROR", str(e.detail))

    @app.exception_handler(RequestValidationError)
    async def validation_error(_, e: RequestValidationError):
        message = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
        return body(422, "VALIDATION_ERROR", message)

    @app.exception_handler(Exception)
    async def unexpected(_, e: Exception):
        return body(500, "INTERNAL_ERROR", "Something went wrong")
