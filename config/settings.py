import os
import sys
import dj_database_url
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# --- SENTRY ERROR TRACKING ---
SENTRY_DSN = os.getenv('SENTRY_DSN', '')
if SENTRY_DSN:
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.integrations.celery import CeleryIntegration
    from sentry_sdk.integrations.redis import RedisIntegration

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[
            DjangoIntegration(),
            CeleryIntegration(),
            RedisIntegration(),
        ],
        traces_sample_rate=float(os.getenv('SENTRY_TRACES_SAMPLE_RATE', '0.1')),
        environment=os.getenv('ENVIRONMENT', 'production'),
        send_default_pii=False,  # Don't send personally identifiable information
    )

# Security
DEBUG = os.getenv('DEBUG', '0') == '1'
SECRET_KEY = os.getenv('SECRET_KEY')
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = 'dev-key-for-local-development-only-do-not-use-in-production'
    else:
        raise ValueError(
            'SECRET_KEY environment variable is required in production. '
            'Generate one with: python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"'
        )

# Parse ALLOWED_HOSTS from env (comma-separated)
# In production, must explicitly set ALLOWED_HOSTS (no wildcard default)
if DEBUG:
    ALLOWED_HOSTS = os.getenv('ALLOWED_HOSTS', 'localhost,127.0.0.1,0.0.0.0,*').split(',')
else:
    _allowed_hosts = os.getenv('ALLOWED_HOSTS', '')
    if not _allowed_hosts:
        raise ValueError(
            'ALLOWED_HOSTS environment variable is required in production. '
            'Example: ALLOWED_HOSTS=.ttek-sms.com,your-server-ip'
        )
    ALLOWED_HOSTS = [h.strip() for h in _allowed_hosts.split(',')]

# CSRF Trusted Origins for PaaS deployments (Railway, Render, Fly.io)
CSRF_TRUSTED_ORIGINS = [
    origin.strip() for origin in os.getenv('CSRF_TRUSTED_ORIGINS', '').split(',') if origin.strip()
]

# Platform detection for proxy header configuration
RAILWAY = os.getenv('RAILWAY_ENVIRONMENT', '') != ''
RENDER = os.getenv('RENDER', 'false').lower() == 'true'
FLY = os.getenv('FLY_APP_NAME', '') != ''

# Trust proxy headers (required for HTTPS redirect to work correctly behind nginx/proxy)
# Enable for all production environments (PaaS or self-hosted behind nginx)
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')


# --- 2. APPS ---
SHARED_APPS = (
    'django_tenants',
    'schools',
    'accounts',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.humanize',
    'django_celery_beat',

    #Third_party Apps
    'django_htmx',
    'tailwind',
    'theme',
    'storages',  # django-storages for handling file storage
    'axes',  # Rate limiting for login attempts
)

TENANT_APPS = (
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',

    #Local Apps
    'core',
    'academics',
    'students',
    'teachers',
    'communications',
    'accounts',
    'gradebook',
    'finance',
    # Per-school login lockouts, so failed attempts at one school can't
    # lock out an account or network at another.
    'axes',
)

INSTALLED_APPS = list(SHARED_APPS) + [app for app in TENANT_APPS if app not in SHARED_APPS]

if DEBUG:
    INSTALLED_APPS += ["django_browser_reload"]

TENANT_MODEL = "schools.School"
TENANT_DOMAIN_MODEL = "schools.Domain"

# --- 3. MIDDLEWARE ---
MIDDLEWARE = [
    'core.middleware.HealthCheckMiddleware',  # Must be before TenantNotFoundMiddleware
    'core.middleware.TenantNotFoundMiddleware',  # Custom middleware for friendly error page
    'django.middleware.gzip.GZipMiddleware',  # Compress responses (reduces ~75% for CSS/JS)
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'axes.middleware.AxesMiddleware',  # Rate limiting for login - must be after AuthenticationMiddleware
    'accounts.middleware.SchoolSessionMiddleware',  # Sessions only work at the school that created them
    'accounts.middleware.ForcePasswordChangeMiddleware',
    'accounts.middleware.ProfileSetupMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'django_htmx.middleware.HtmxMiddleware',
    'core.middleware.HtmxMessagesMiddleware',  # Must follow MessageMiddleware and HtmxMiddleware
]

if DEBUG:
    # Add django_browser_reload middleware only in DEBUG mode
    MIDDLEWARE += [
        "django_browser_reload.middleware.BrowserReloadMiddleware",
    ]

# --- 1. DATABASE (Multi-Tenant) ---
if DEBUG:
    # DEVELOPMENT DATABASE SETTINGS
    DATABASES = {
        'default': dj_database_url.config(
            default=os.getenv('DATABASE_URL', 'postgresql://postgres:postgres@db:5432/ttek_sms_db'),
            engine='django_tenants.postgresql_backend',
            conn_max_age=0,  # No connection pooling in dev for easier debugging
            conn_health_checks=False,  # Disabled for faster local development
        )
    }
    # Optional: Add additional dev-specific database options
    DATABASES['default'].update({
        'ATOMIC_REQUESTS': True,  # Wrap each request in a transaction
        'OPTIONS': {
            'connect_timeout': 10,
        }
    })
else:
    # PRODUCTION DATABASE SETTINGS
    DATABASES = {
        'default': dj_database_url.config(
            default=os.getenv('DATABASE_URL'),
            engine='django_tenants.postgresql_backend',
            conn_max_age=600,  # Connection pooling - reuse connections for 10 minutes
            conn_health_checks=True,  # Enable health checks
            ssl_require=True,  # Require SSL in production
        )
    }
    # Production-specific database options
    DATABASES['default'].update({
        'ATOMIC_REQUESTS': True,
        'DISABLE_SERVER_SIDE_CURSORS': True,  # Better for connection pooling
        'OPTIONS': {
            'connect_timeout': 10,
            'options': '-c statement_timeout=30000',  # 30 second query timeout
            'sslmode': os.getenv('DB_SSLMODE', 'disable'),  # SSL mode (disable for Docker, require for external DB)
        }
    })

DATABASE_ROUTERS = ('django_tenants.routers.TenantSyncRouter',)

AUTH_USER_MODEL = 'accounts.User'

TAILWIND_APP_NAME = 'theme'

PUBLIC_SCHEMA_NAME = 'public'  # Schema name for the public tenant
PUBLIC_SCHEMA_URLCONF = 'config.urls_public'
ROOT_URLCONF = 'config.urls'
SHOW_PUBLIC_IF_NO_TENANT_FOUND = False  # Custom middleware handles this with a friendly error page

# Domains that show the public landing page (subdomains will show "School Not Found" if not registered)
# Can be set via environment variable as comma-separated list: PUBLIC_DOMAINS=example.com,www.example.com
PUBLIC_DOMAINS = [d.strip() for d in os.getenv('PUBLIC_DOMAINS', 'ttek-sms.com,www.ttek-sms.com,localhost,127.0.0.1').split(',')]

# Show public landing page on main domain
# Set SHOW_PUBLIC_LANDING=False in .env to show "Access Your School" page instead
SHOW_PUBLIC_LANDING = os.getenv('SHOW_PUBLIC_LANDING', 'True').lower() in ('true', '1', 'yes')

# --- 4. TEMPLATES ---
TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'core.context_processors.school_branding',
                'core.context_processors.academic_session',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# --- 5. SECURITY (Production) ---
# Multi-tenant session isolation: Each subdomain gets its own session cookie
# This prevents sessions from being shared across tenants (subdomains)
SESSION_COOKIE_DOMAIN = None  # Use exact subdomain, not shared across *.ttek-sms.com
CSRF_COOKIE_DOMAIN = None     # Same for CSRF

# SameSite cookie attribute - protects against CSRF attacks
SESSION_COOKIE_SAMESITE = 'Lax'  # Allows top-level navigations
CSRF_COOKIE_SAMESITE = 'Lax'

if not DEBUG:
    # SSL redirect - set SECURE_SSL_REDIRECT=True after SSL certificates are configured
    SECURE_SSL_REDIRECT = os.getenv('SECURE_SSL_REDIRECT', 'False').lower() == 'true'

    # Always secure cookies in production (even before SSL redirect is enabled)
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

    # Security headers
    SECURE_BROWSER_XSS_FILTER = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = 'strict-origin-when-cross-origin'

    # HSTS - only enable after SSL is fully working
    if SECURE_SSL_REDIRECT:
        SECURE_HSTS_SECONDS = 31536000
        SECURE_HSTS_INCLUDE_SUBDOMAINS = True
        SECURE_HSTS_PRELOAD = True
    else:
        import warnings
        warnings.warn(
            'SECURE_SSL_REDIRECT is disabled. Enable after SSL setup: SECURE_SSL_REDIRECT=True',
            RuntimeWarning
        )

# --- 6. COMMUNICATION ---
# Email - Tenant-aware backend that uses per-school SMTP settings when configured
# Falls back to global settings (DEFAULT_EMAIL_BACKEND) when school email is disabled
EMAIL_BACKEND = 'core.email_backend.TenantEmailBackend'
DEFAULT_EMAIL_BACKEND = os.getenv('EMAIL_BACKEND', 'django.core.mail.backends.console.EmailBackend')
EMAIL_HOST = os.getenv('EMAIL_HOST', 'smtp.gmail.com')
EMAIL_PORT = int(os.getenv('EMAIL_PORT', 587))
EMAIL_USE_TLS = os.getenv('EMAIL_USE_TLS', 'True') == 'True'
EMAIL_USE_SSL = os.getenv('EMAIL_USE_SSL', 'False') == 'True'
EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD', '')
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL', 'noreply@schoolos.com')
# Give up on an unresponsive mail server instead of tying up a worker.
EMAIL_TIMEOUT = int(os.getenv('EMAIL_TIMEOUT', '15'))

# SMS & Payment Configuration
# NOTE: These are configured PER-SCHOOL in the admin dashboard (Settings → SMS/Payment)
# Each school chooses their own provider and enters their own API keys.
# Supported SMS providers: Arkesel, Hubtel, Africa's Talking
# Supported Payment providers: Paystack, Hubtel, Flutterwave

# Field encryption key (store securely, different from gateway keys)
# Generate a key with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
FIELD_ENCRYPTION_KEY = os.getenv('FIELD_ENCRYPTION_KEY')
if not FIELD_ENCRYPTION_KEY:
    if DEBUG:
        # Development-only default key - DO NOT use in production
        # This is a valid Fernet key for local development only
        FIELD_ENCRYPTION_KEY = 'S-lCiLx0ym9wfNDS2JegDCDqzjocWksm_GLceVEMMWQ='
    else:
        raise ValueError(
            'FIELD_ENCRYPTION_KEY environment variable is required in production. '
            'Generate one with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
        )

# Optional: Platform-level default credentials (for schools that haven't set up their own)
PLATFORM_PAYSTACK_SECRET_KEY = os.getenv('PLATFORM_PAYSTACK_SECRET_KEY', default='')
PLATFORM_PAYSTACK_PUBLIC_KEY = os.getenv('PLATFORM_PAYSTACK_PUBLIC_KEY', default='')

# --- 7. CELERY ---
CELERY_BROKER_URL = os.getenv('REDIS_URL', 'redis://redis:6379/0')
CELERY_RESULT_BACKEND = os.getenv('REDIS_URL', 'redis://redis:6379/0')
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = 'UTC'
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 30 * 60  # 30 minutes

# --- 7.1 CACHING ---
# Use Redis for caching to ensure cache is shared across workers and Celery
# Use database 1 for cache (database 0 is used by Celery)
REDIS_CACHE_URL = os.getenv('REDIS_CACHE_URL', os.getenv('REDIS_URL', 'redis://redis:6379/0')).replace('/0', '/1')

CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.redis.RedisCache',
        'LOCATION': REDIS_CACHE_URL,
        'KEY_PREFIX': 'ttek',
        # Prefix every key with the current school's schema, so one school
        # can never read another's cached data - including cached sessions.
        'KEY_FUNCTION': 'django_tenants.cache.make_key',
        'REVERSE_KEY_FUNCTION': 'django_tenants.cache.reverse_key',
        'OPTIONS': {
            'socket_connect_timeout': 5,
            'socket_timeout': 5,
        }
    }
}

# Session storage - use cached_db for performance with resilience
# Reads from cache (fast), writes to both cache and DB (fallback if Redis goes down)
SESSION_ENGINE = 'django.contrib.sessions.backends.cached_db'
SESSION_CACHE_ALIAS = 'default'

# --- 8. STATIC FILES ---
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [BASE_DIR / 'static'] if (BASE_DIR / 'static').exists() else []

STORAGES = {
    "default": {
        "BACKEND": 'core.storage.CustomSchemaStorage',
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
        if not os.getenv('DEBUG')
        else "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

# WhiteNoise configuration for optimal caching
WHITENOISE_MAX_AGE = 31536000  # 1 year for versioned static files

# 5. AUTH
LOGIN_URL = 'accounts:login'
LOGIN_REDIRECT_URL = 'core:index'
LOGOUT_REDIRECT_URL = '/admin/login/'  # For admin panel logout (tenant logout uses its own next_page)

# --- 9. MEDIA FILES ---
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'
MULTITENANT_RELATIVE_MEDIA_ROOT = 'schools/%s/media'

# --- 10. LOGGING ---
LOG_DIR = os.getenv('LOG_DIR', '/var/log/app')

# Build handlers dict - only add file handlers in production
_handlers = {
    'console': {
        'class': 'logging.StreamHandler',
        'formatter': 'verbose',
    },
}

# Add file handlers only in production and if log directory exists
if not DEBUG and os.path.isdir(LOG_DIR):
    _handlers['file'] = {
        'class': 'logging.handlers.RotatingFileHandler',
        'filename': os.path.join(LOG_DIR, 'django.log'),
        'maxBytes': 10 * 1024 * 1024,  # 10 MB
        'backupCount': 5,
        'formatter': 'verbose',
    }
    _handlers['security_file'] = {
        'class': 'logging.handlers.RotatingFileHandler',
        'filename': os.path.join(LOG_DIR, 'security.log'),
        'maxBytes': 10 * 1024 * 1024,  # 10 MB
        'backupCount': 10,
        'formatter': 'json',
    }
    _log_handlers = ['console', 'file']
    _security_handlers = ['console', 'security_file']
else:
    _log_handlers = ['console']
    _security_handlers = ['console']

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {process:d} {thread:d} {message}',
            'style': '{',
        },
        'simple': {
            'format': '{levelname} {asctime} {message}',
            'style': '{',
        },
        'json': {
            'format': '{"time": "%(asctime)s", "level": "%(levelname)s", "module": "%(module)s", "message": "%(message)s"}',
        },
    },
    'handlers': _handlers,
    'root': {
        'handlers': _log_handlers,
        'level': 'INFO',
    },
    'loggers': {
        'django': {
            'handlers': _log_handlers,
            'level': os.getenv('DJANGO_LOG_LEVEL', 'INFO'),
            'propagate': False,
        },
        'django.security': {
            'handlers': _security_handlers,
            'level': 'WARNING',
            'propagate': False,
        },
        'django.request': {
            'handlers': _log_handlers,
            'level': 'WARNING',
            'propagate': False,
        },
        'axes': {
            'handlers': _security_handlers,
            'level': 'INFO',
            'propagate': False,
        },
        'celery': {
            'handlers': _log_handlers,
            'level': 'INFO',
            'propagate': False,
        },
    },
}

# --- 11. AUTH ---
# Tests create and sign in hundreds of users; the real hasher is slow on
# purpose (about half a second each). Only when running tests.
if len(sys.argv) > 1 and sys.argv[1] == 'test':
    PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# Password reset token expiry (1 hour - more secure for school systems)
PASSWORD_RESET_TIMEOUT = 3600

# Authentication backends (axes must be first for rate limiting to work)
AUTHENTICATION_BACKENDS = [
    'axes.backends.AxesStandaloneBackend',
    # Sign in with email, phone number, or student admission number.
    'accounts.backends.IdentifierBackend',
    # Only here so sessions created before IdentifierBackend existed stay
    # valid (Django signs out sessions whose backend isn't listed). Safe to
    # remove once those sessions have expired, a few weeks after deploy.
    'django.contrib.auth.backends.ModelBackend',
]

# --- 11.1 RATE LIMITING (django-axes) ---
# Protects against brute-force login attacks
AXES_FAILURE_LIMIT = 5  # Lock after 5 failed attempts
AXES_COOLOFF_TIME = 0.25  # Lock for 15 minutes (0.25 hours)
AXES_LOCK_OUT_AT_FAILURE = True
AXES_RESET_ON_SUCCESS = True  # Reset failure count on successful login
AXES_LOCKOUT_CALLABLE = 'accounts.views.axes_lockout_response'  # Custom lockout response
# The visitor's real address: requests come through Cloudflare and nginx,
# so REMOTE_ADDR is nginx's, the same for everyone (accounts/lockouts.py).
AXES_CLIENT_IP_CALLABLE = 'accounts.lockouts.client_ip'
# The login form's field. Axes defaults to USERNAME_FIELD ('email'), which
# the form doesn't send, so every failure was recorded with a blank name.
AXES_USERNAME_FORM_FIELD = 'username'
# Lock a sign-in name *from one address* - the nested list makes it a
# combination. Listed separately they'd be two locks, one on the address
# alone: everyone at a school shares one (the school Wi-Fi), so a few
# mistyped passwords would lock out all its staff.
AXES_LOCKOUT_PARAMETERS = [['ip_address', 'username']]
# Don't log sensitive credentials
AXES_SENSITIVE_PARAMETERS = ['password', 'token', 'secret']

# --- 12. INTERNATIONALIZATION ---
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

# --- 13. DEFAULT PRIMARY KEY ---
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# --- 14. ADMIN SETTINGS ---
# Custom admin theme using DaisyUI (templates/admin/)
ADMIN_SITE_TITLE = 'TTEK SMS'
ADMIN_SITE_HEADER = 'TTEK SMS Admin'
ADMIN_INDEX_TITLE = 'Dashboard'

