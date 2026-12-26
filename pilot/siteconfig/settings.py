import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
RUNTIME = Path(os.environ.get("PILOT_RUNTIME", BASE_DIR.parent / ".trial"))
cfg = (
    json.loads((RUNTIME / "config.json").read_text(encoding="utf-8-sig"))
    if (RUNTIME / "config.json").exists()
    else {}
)


def val(k, default=None):
    return os.environ.get(k, cfg.get(k, default))


SECRET_KEY = val("PILOT_SECRET")
if not SECRET_KEY:
    raise RuntimeError("Set PILOT_SECRET or initialize the local trial.")
DEBUG = False
ALLOWED_HOSTS = [h.strip() for h in val("PILOT_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]
DATABASES = {
    "default": dict(
        ENGINE="django.db.backends.postgresql",
        NAME=val("PGDATABASE", "puchuang"),
        USER=val("PGUSER", "puchuang"),
        PASSWORD=val("PGPASSWORD", ""),
        HOST=val("PGHOST", "127.0.0.1"),
        PORT=str(val("PGPORT", "55447")),
    )
}
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "flow",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "siteconfig.urls"
TEMPLATES = [
    dict(
        BACKEND="django.template.backends.django.DjangoTemplates",
        DIRS=[BASE_DIR / "templates"],
        APP_DIRS=True,
        OPTIONS={
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    )
]
LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
MEDIA_ROOT = RUNTIME / "uploads"
LOGIN_URL = "/login/"
STATIC_URL = "/static/"
FILE_UPLOAD_MAX_MEMORY_SIZE = 2 * 1024 * 1024
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = val("PILOT_HTTPS", "0") == "1"
CSRF_COOKIE_HTTPONLY = True
SECURE_SSL_REDIRECT = SESSION_COOKIE_SECURE
SECURE_HSTS_SECONDS = int(val("PILOT_HSTS_SECONDS", "3600")) if SESSION_COOKIE_SECURE else 0
PILOT_XIAOYA_USERNAME = val("PILOT_XIAOYA_USERNAME", "center.xiaoya")
PILOT_WENHUI_USERNAME = val("PILOT_WENHUI_USERNAME", "center.wenhui")
if (
    not PILOT_XIAOYA_USERNAME
    or not PILOT_WENHUI_USERNAME
    or PILOT_XIAOYA_USERNAME.casefold() == PILOT_WENHUI_USERNAME.casefold()
):
    raise RuntimeError("Configure two distinct center accounts")
PILOT_DEMO = val("PILOT_DEMO", "0") == "1"
PILOT_QUICK = val("PILOT_QUICK", "0") == "1"

# Hosted chat is opt-in and independent of the old workstation inference service.
PILOT_ASSISTANTS = val("PILOT_ASSISTANTS", "1") == "1"
PILOT_CHAT_SCOPE = val("PILOT_CHAT_SCOPE", "off")
PILOT_CHAT_BASE_URL = val("PILOT_CHAT_BASE_URL", "https://api.deepseek.com")
PILOT_CHAT_MODEL = val("PILOT_CHAT_MODEL", "deepseek-flash")
PILOT_CHAT_API_KEY = val("PILOT_CHAT_API_KEY", "")
PILOT_CHAT_ALLOW_LOOPBACK_HTTP = val("PILOT_CHAT_ALLOW_LOOPBACK_HTTP", "0") == "1"
try:
    PILOT_CHAT_TIMEOUT = max(2, min(120, int(val("PILOT_CHAT_TIMEOUT", "45"))))
except (TypeError, ValueError):
    PILOT_CHAT_TIMEOUT = 45

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
SESSION_COOKIE_AGE = 12 * 60 * 60
SESSION_COOKIE_NAME = "pch_session"
CSRF_COOKIE_NAME = "csrftoken"
CSRF_FAILURE_VIEW = "flow.views.csrf_failure"
SECURE_REFERRER_POLICY = "same-origin"
FILE_UPLOAD_PERMISSIONS = 0o600
DATA_UPLOAD_MAX_NUMBER_FILES = 4
DATA_UPLOAD_MAX_NUMBER_FIELDS = 60
DATA_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024
MIDDLEWARE.insert(1, "flow.middleware.ResponsePolicy")
MIDDLEWARE.append("flow.middleware.WorkspaceSession")

# Display-only directory. Entries never grant accounts or permissions.
CENTER_PEOPLE = [x.strip() for x in val("PILOT_CENTER_PEOPLE", "").split(",") if x.strip()]
