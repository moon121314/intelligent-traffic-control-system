import os
from pathlib import Path
from tempfile import gettempdir

from django.core.management.utils import get_random_secret_key

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or get_random_secret_key()
DEBUG = False
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]

ROOT_URLCONF = "backend.urls"
INSTALLED_APPS = ["rest_framework", "drf_spectacular", "interlock"]
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True}]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        "OPTIONS": {"transaction_mode": "IMMEDIATE", "timeout": 5},
        # Match the locking behavior of the file-backed runtime in concurrency tests.
        "TEST": {"NAME": str(Path(gettempdir()) / f"interlock-test-{os.getpid()}.sqlite3")},
    }
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"

REST_FRAMEWORK = {
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "UNAUTHENTICATED_USER": None,
    "EXCEPTION_HANDLER": "interlock.api_errors.handle_api_exception",
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Factory Traffic Interlock API",
    "DESCRIPTION": "Junction simulation, telemetry, controller feedback, and operator control.",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "SWAGGER_UI_DIST": "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0",
    "SWAGGER_UI_SETTINGS": {
        "deepLinking": True,
        "persistAuthorization": False,
        "requestSnippetsEnabled": False,
    },
    "ENUM_NAME_OVERRIDES": {
        "InterlockPhase": "interlock.domain.Phase",
        "SignalColor": ["RED", "YELLOW", "GREEN"],
    },
    "APPEND_COMPONENTS": {
        "securitySchemes": {
            "operatorBearer": {"type": "http", "scheme": "bearer"},
        },
    },
}

INTERLOCK_OPERATOR_TOKEN = os.environ.get("INTERLOCK_OPERATOR_TOKEN", "")
