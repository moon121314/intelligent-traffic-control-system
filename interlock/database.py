from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED

from django.db import OperationalError


def is_sqlite_lock_error(error):
    if not isinstance(error, OperationalError):
        return False
    code = getattr(error.__cause__, "sqlite_errorcode", 0)
    # SQLite extended result codes retain the base error in the low byte.
    return (code & 0xFF) in (SQLITE_BUSY, SQLITE_LOCKED)
