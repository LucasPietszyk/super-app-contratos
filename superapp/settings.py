"""Configuração do Super App de Gestão de Contratos (I9TMG).

Tudo que muda entre ambientes vem de variáveis de ambiente (ver .env.example).
"""
import os
import sys
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

# Seguro por padrão: DEBUG só liga com DJANGO_DEBUG=1 (os atalhos iniciar_teste.* já fazem isso).
DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
TESTANDO = len(sys.argv) > 1 and sys.argv[1] == "test"
PRODUCAO = not DEBUG and not TESTANDO
CHAVE_DEV = "dev-inseguro-troque-em-producao"

# Plataformas de hospedagem e marcação explícita: nesses ambientes DEBUG ligado é recusado.
EM_HOSPEDAGEM = os.environ.get("DJANGO_AMBIENTE") == "producao" or any(
    os.environ.get(v) for v in ("RENDER", "RAILWAY_ENVIRONMENT", "DYNO"))
if DEBUG and EM_HOSPEDAGEM:
    raise ImproperlyConfigured("DJANGO_DEBUG=1 não é permitido em produção.")


def _chave_segura(chave: str) -> bool:
    return (len(chave) >= 50 and len(set(chave)) >= 5 and chave != CHAVE_DEV
            and not chave.startswith("django-insecure"))


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if PRODUCAO and not _chave_segura(SECRET_KEY):
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY ausente ou fraca (mínimo 50 caracteres). "
        "Para rodar localmente, defina DJANGO_DEBUG=1.")
SECRET_KEY = SECRET_KEY or CHAVE_DEV

ALLOWED_HOSTS = [h for h in os.environ.get(
    "DJANGO_ALLOWED_HOSTS", "" if PRODUCAO else "localhost,127.0.0.1,testserver").split(",") if h]
if PRODUCAO and not ALLOWED_HOSTS:
    raise ImproperlyConfigured("Defina DJANGO_ALLOWED_HOSTS com o domínio de produção.")
CSRF_TRUSTED_ORIGINS = [o for o in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "core",
    "contratos",
    "medicoes",
    "faturamento",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core.middleware.UsuarioAtualMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "superapp.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.navegacao",
            ],
        },
    },
]

WSGI_APPLICATION = "superapp.wsgi.application"

# Postgres em produção (DATABASE_URL); SQLite só para desenvolvimento rápido.
DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}", conn_max_age=600
    )
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

LANGUAGE_CODE = "pt-br"
TIME_ZONE = "America/Sao_Paulo"
USE_I18N = True
USE_TZ = True
USE_THOUSAND_SEPARATOR = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
                    if PRODUCAO else "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

SESSION_COOKIE_SECURE = PRODUCAO
CSRF_COOKIE_SECURE = PRODUCAO
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_AGE = 60 * 60 * 10  # 10 horas
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
if PRODUCAO:
    # Render/Railway terminam o HTTPS no proxy e avisam pelo cabeçalho.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = os.environ.get("DJANGO_SSL_REDIRECT", "1") == "1"
    SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_HSTS_SECONDS", str(60 * 60 * 24 * 30)))
# Subdomínios e preload do HSTS dependem do domínio próprio (ainda não definido).
SILENCED_SYSTEM_CHECKS = ["security.W005", "security.W021"]

# Premissa da previsão: dia do mês em que a NF sai quando a data não foi lançada.
DIA_NF_PADRAO = int(os.environ.get("DIA_NF_PADRAO", "25"))
