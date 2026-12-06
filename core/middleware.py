import json
import logging
from django.http import JsonResponse
from django.shortcuts import render
from django_tenants.middleware.main import TenantMainMiddleware
from django_tenants.utils import get_public_schema_name

logger = logging.getLogger(__name__)


class TenantNotFoundMiddleware(TenantMainMiddleware):
    """
    Custom tenant middleware that shows a friendly error page
    when a school/tenant is not found instead of showing the public site.

    This ensures each school must be accessed via their specific subdomain,
    and prevents users from accidentally landing on the main domain.
    """

    @property
    def show_public_landing(self):
        """
        Whether to show a public landing page for main domains.
        Set SHOW_PUBLIC_LANDING=True in settings to enable.
        Default is False - shows "School Not Found" for all non-tenant domains.
        """
        from django.conf import settings
        return getattr(settings, 'SHOW_PUBLIC_LANDING', False)

    @property
    def public_domains(self):
        """Get list of domains that could show the public/landing page."""
        from django.conf import settings
        return getattr(settings, 'PUBLIC_DOMAINS', [
            'ttek-sms.com', 'www.ttek-sms.com', 'localhost', '127.0.0.1'
        ])

    def no_tenant_found(self, request, hostname):
        """
        Called when no tenant is found for the given hostname.
        Shows a custom error page instead of raising Http404 or showing public.
        """
        # Allow certain paths to work without a tenant (health checks, static files, PWA)
        allowed_paths = ['/health/', '/health', '/static/', '/favicon.ico', '/admin/', '/sw.js', '/manifest.json', '/offline/']
        if any(request.path.startswith(path) for path in allowed_paths):
            # Fall back to public schema for these paths
            from django.db import connection
            from schools.models import School
            request.tenant = School.objects.filter(
                schema_name=get_public_schema_name()
            ).first()
            if request.tenant:
                connection.set_tenant(request.tenant)
                return None

        # Render the "school not found" page
        return render(request, 'core/school_not_found.html', {
            'hostname': hostname,
            'is_main_domain': self.is_public_domain(hostname),
        }, status=404)

    def is_public_domain(self, hostname):
        """
        Check if hostname is a known public/main domain (not a subdomain).
        """
        # Remove port if present
        hostname_without_port = hostname.split(':')[0].lower()

        # Check exact match with public domains
        if hostname_without_port in [d.lower() for d in self.public_domains]:
            return True

        # Check if it's localhost with port (but not subdomain.localhost)
        if hostname_without_port == 'localhost' or hostname_without_port == '127.0.0.1':
            return True

        return False

    def process_request(self, request):
        """
        Override to catch tenant not found and show custom page.

        Flow:
        1. Try to find tenant for hostname
        2. If found and NOT public schema -> use it (school tenant)
        3. If found and IS public schema:
           - If SHOW_PUBLIC_LANDING=True and is main domain -> show landing
           - Otherwise -> show "School Not Found"
        4. If not found -> show "School Not Found"
        """
        from django_tenants.utils import get_tenant_domain_model
        from django.db import connection

        hostname = self.hostname_from_request(request)
        domain_model = get_tenant_domain_model()

        try:
            tenant = self.get_tenant(domain_model, hostname)
        except domain_model.DoesNotExist:
            # No tenant found - show custom error page
            response = self.no_tenant_found(request, hostname)
            if response:
                return response
            return None

        # If this is the public schema tenant
        if tenant.schema_name == get_public_schema_name():
            # Only allow if: public landing is enabled AND it's a main domain
            if self.show_public_landing and self.is_public_domain(hostname):
                # Allow public landing page
                pass
            else:
                # Show "School Not Found" for:
                # - Non-existent subdomains that fell through to public
                # - Main domain when public landing is disabled
                response = self.no_tenant_found(request, hostname)
                if response:
                    return response

        tenant.domain_url = hostname
        request.tenant = tenant
        connection.set_tenant(tenant)
        self.setup_url_routing(request)


class HealthCheckMiddleware:
    """
    Middleware to handle health check requests before tenant resolution.

    This must be placed BEFORE TenantMainMiddleware in MIDDLEWARE settings
    to allow health checks to pass without requiring a valid tenant domain.

    Endpoints:
    - /health/ - Basic health check (for load balancers)
    - /health/ready/ - Readiness check (includes DB, Redis)
    - /health/live/ - Liveness check (basic)
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Basic health check (fast, for load balancers)
        if request.path in ['/health/', '/health', '/health/live/', '/health/live']:
            return JsonResponse({'status': 'healthy'})

        # Detailed readiness check
        if request.path in ['/health/ready/', '/health/ready']:
            return self._readiness_check()

        # Full status check (with details)
        if request.path in ['/health/status/', '/health/status']:
            return self._status_check()

        return self.get_response(request)

    def _readiness_check(self):
        """Check if the app is ready to serve requests."""
        checks = {
            'database': self._check_database(),
            'redis': self._check_redis(),
        }

        all_healthy = all(c['status'] == 'healthy' for c in checks.values())
        status_code = 200 if all_healthy else 503

        return JsonResponse({
            'status': 'ready' if all_healthy else 'not_ready',
            'checks': checks,
        }, status=status_code)

    def _status_check(self):
        """Detailed status check with timing info."""
        import time

        checks = {}

        # Database check with timing
        start = time.time()
        checks['database'] = self._check_database()
        checks['database']['response_time_ms'] = round((time.time() - start) * 1000, 2)

        # Redis check with timing
        start = time.time()
        checks['redis'] = self._check_redis()
        checks['redis']['response_time_ms'] = round((time.time() - start) * 1000, 2)

        # Celery check
        checks['celery'] = self._check_celery()

        all_healthy = all(c['status'] == 'healthy' for c in checks.values())

        return JsonResponse({
            'status': 'healthy' if all_healthy else 'degraded',
            'checks': checks,
            'version': self._get_version(),
        }, status=200 if all_healthy else 503)

    def _check_database(self):
        """Check database connectivity."""
        try:
            from django.db import connection
            with connection.cursor() as cursor:
                cursor.execute('SELECT 1')
            return {'status': 'healthy'}
        except Exception as e:
            logger.warning(f"Health check database failed: {e}")
            return {'status': 'unhealthy', 'error': 'Database check failed'}

    def _check_redis(self):
        """Check Redis connectivity."""
        try:
            from django.core.cache import cache
            cache.set('health_check', 'ok', 10)
            if cache.get('health_check') == 'ok':
                return {'status': 'healthy'}
            return {'status': 'unhealthy', 'error': 'Cache read/write failed'}
        except Exception as e:
            logger.warning(f"Health check redis failed: {e}")
            return {'status': 'unhealthy', 'error': 'Cache check failed'}

    def _check_celery(self):
        """Check Celery worker status."""
        try:
            from config.celery import app
            inspect = app.control.inspect()
            stats = inspect.stats()
            if stats:
                worker_count = len(stats)
                return {'status': 'healthy', 'workers': worker_count}
            return {'status': 'unhealthy', 'error': 'No workers responding'}
        except Exception as e:
            logger.warning(f"Health check celery failed: {e}")
            return {'status': 'unknown', 'error': 'Worker check failed'}

    def _get_version(self):
        """Get app version info."""
        import os
        return {
            'app': os.getenv('APP_VERSION', 'unknown'),
            'commit': os.getenv('GIT_COMMIT', 'unknown')[:8] if os.getenv('GIT_COMMIT') else 'unknown',
        }


class HtmxMessagesMiddleware:
    """
    Deliver Django messages queued during an HTMX request as a
    ``flashMessages`` HX-Trigger event, so they show straight away instead
    of on some later full page load. Must come after MessageMiddleware and
    HtmxMiddleware.

    Left alone (to show on the next full page): responses that refresh or
    redirect the page, and responses whose template already displayed them.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if not getattr(request, 'htmx', False) or self._page_will_change(response):
            return response

        from django.contrib.messages import get_messages

        storage = get_messages(request)
        if storage.used or not len(storage):
            return response
        flashes = [{'message': str(m), 'type': self._type(m)} for m in storage]
        triggers = self._existing_triggers(response.get('HX-Trigger'))
        triggers['flashMessages'] = flashes
        response['HX-Trigger'] = json.dumps(triggers)
        return response

    @staticmethod
    def _page_will_change(response):
        return (
            300 <= response.status_code < 400
            or response.has_header('HX-Refresh')
            or response.has_header('HX-Redirect')
            or response.has_header('HX-Location')
        )

    @staticmethod
    def _type(message):
        tags = message.tags.split()
        for kind in ('error', 'warning', 'success', 'info'):
            if kind in tags:
                return kind
        return 'info'

    @staticmethod
    def _existing_triggers(header):
        """HX-Trigger may already hold JSON or comma-separated event names."""
        if not header:
            return {}
        try:
            value = json.loads(header)
        except ValueError:
            return {name.strip(): None for name in header.split(',') if name.strip()}
        return value if isinstance(value, dict) else {}
