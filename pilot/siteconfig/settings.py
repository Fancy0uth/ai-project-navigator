from pathlib import Path
import os,json
BASE_DIR=Path(__file__).resolve().parent.parent
RUNTIME=Path(os.environ.get("PILOT_RUNTIME",BASE_DIR.parent/".trial"))
cfg=json.loads((RUNTIME/'config.json').read_text(encoding='utf-8-sig')) if (RUNTIME/'config.json').exists() else {}
def val(k,default=None): return os.environ.get(k,cfg.get(k,default))
SECRET_KEY=val('PILOT_SECRET')
if not SECRET_KEY: raise RuntimeError("Set PILOT_SECRET or initialize the local trial.")
DEBUG=False
ALLOWED_HOSTS=val('PILOT_HOSTS','localhost,127.0.0.1').split(',')
DATABASES={'default':dict(ENGINE='django.db.backends.postgresql',NAME=val('PGDATABASE','puchuang'),USER=val('PGUSER','puchuang'),PASSWORD=val('PGPASSWORD',''),HOST=val('PGHOST','127.0.0.1'),PORT=str(val('PGPORT','55447')))}
INSTALLED_APPS=['django.contrib.auth','django.contrib.contenttypes','django.contrib.sessions','django.contrib.messages','flow']
MIDDLEWARE=['django.middleware.security.SecurityMiddleware','django.contrib.sessions.middleware.SessionMiddleware','django.middleware.common.CommonMiddleware','django.middleware.csrf.CsrfViewMiddleware','django.contrib.auth.middleware.AuthenticationMiddleware','django.contrib.messages.middleware.MessageMiddleware','django.middleware.clickjacking.XFrameOptionsMiddleware']
ROOT_URLCONF='siteconfig.urls'
TEMPLATES=[dict(BACKEND='django.template.backends.django.DjangoTemplates',DIRS=[BASE_DIR/'templates'],APP_DIRS=True,OPTIONS={'context_processors':['django.template.context_processors.request','django.contrib.auth.context_processors.auth','django.contrib.messages.context_processors.messages']})]
LANGUAGE_CODE='zh-hans'
TIME_ZONE='Asia/Shanghai'
USE_TZ=True
DEFAULT_AUTO_FIELD='django.db.models.BigAutoField'
MEDIA_ROOT=RUNTIME/'uploads'
LOGIN_URL='/login/'
STATIC_URL='/static/'
DATA_UPLOAD_MAX_MEMORY_SIZE=16*1024*1024
FILE_UPLOAD_MAX_MEMORY_SIZE=2*1024*1024
SESSION_COOKIE_HTTPONLY=True
SESSION_COOKIE_SAMESITE='Lax'
SESSION_COOKIE_SECURE=CSRF_COOKIE_SECURE=val('PILOT_HTTPS','0')=='1'
PILOT_WENHUI_USERNAME='wenhui'
PILOT_QUICK=val('PILOT_QUICK','0')=='1'

# Display-only directory. Entries never grant accounts or permissions.
CENTER_PEOPLE=[x.strip() for x in val('PILOT_CENTER_PEOPLE','').split(',') if x.strip()]
