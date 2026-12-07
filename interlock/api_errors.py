from rest_framework.response import Response
from rest_framework.views import exception_handler

from .database import is_sqlite_lock_error


def handle_api_exception(error, context):
    if is_sqlite_lock_error(error):
        return Response(
            {"detail": "The database is busy. Retry shortly."},
            status=503,
            headers={"Retry-After": "1"},
        )
    return exception_handler(error, context)
