import base64
import logging
from functools import wraps
from io import BytesIO

from django.shortcuts import render, redirect
from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.core.cache import cache

logger = logging.getLogger(__name__)


# =============================================================================
# Auth Helpers & Decorators
# =============================================================================

def is_school_admin(user):
    """Check if user is a school admin or superuser."""
    if not user.is_authenticated:
        return False
    return user.is_superuser or getattr(user, 'is_school_admin', False)


def is_teacher_or_admin(user):
    """Check if user is a teacher, school admin, or superuser."""
    return (user.is_superuser or
            getattr(user, 'is_school_admin', False) or
            getattr(user, 'is_teacher', False))


def admin_required(view_func):
    """Decorator to require school admin or superuser access."""
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')
        if not is_school_admin(request.user):
            messages.error(request, 'You do not have permission to access this page.')
            return redirect('core:index')
        return view_func(request, *args, **kwargs)
    return wrapper


def teacher_or_admin_required(view_func):
    """Decorator to require teacher or admin access."""
    @wraps(view_func)
    def _wrapped_view(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')
        if not is_teacher_or_admin(request.user):
            messages.error(request, "You don't have permission to access this page.")
            return redirect('core:index')
        return view_func(request, *args, **kwargs)
    return _wrapped_view


# =============================================================================
# Template Rendering Helpers
# =============================================================================

def htmx_render(request, full_template, partial_template, context=None):
    """Render full template for regular requests, partial for HTMX requests."""
    context = context or {}
    template = partial_template if request.htmx else full_template
    return render(request, template, context)


# =============================================================================
# Rate Limiting
# =============================================================================

def get_client_ip(request):
    """Get client IP address from request."""
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        return x_forwarded_for.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


def rate_limit_exceeded(cache_key, limit, period_seconds):
    """
    Count one hit against ``cache_key`` and return True once more than
    ``limit`` hits have been made within ``period_seconds``.
    """
    # Atomic increment using cache.add + cache.incr to prevent race conditions
    cache.add(cache_key, 0, period_seconds)
    try:
        current = cache.incr(cache_key)
    except ValueError:
        current = 1
        cache.set(cache_key, current, period_seconds)
    return current > limit


def ratelimit(key='user', rate='10/h', block=True):
    """
    Simple cache-based rate limiter decorator.

    Args:
        key: 'user' for user-based, 'ip' for IP-based limiting
        rate: Format "number/period" where period is s/m/h/d (second/minute/hour/day)
        block: If True, return 429 error; if False, just log warning

    Usage:
        @ratelimit(key='user', rate='10/h')
        def my_view(request):
            ...
    """
    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            # Parse rate limit
            try:
                limit, period = rate.split('/')
                limit = int(limit)
                period_seconds = {
                    's': 1, 'm': 60, 'h': 3600, 'd': 86400
                }.get(period, 3600)
            except (ValueError, AttributeError):
                limit, period_seconds = 10, 3600  # Default: 10/hour

            # Build cache key
            if key == 'user' and request.user.is_authenticated:
                cache_key = f"ratelimit:{view_func.__name__}:user:{request.user.pk}"
            else:
                cache_key = f"ratelimit:{view_func.__name__}:ip:{get_client_ip(request)}"

            if rate_limit_exceeded(cache_key, limit, period_seconds):
                logger.warning(f"Rate limit exceeded for {cache_key}")
                if block:
                    # Return HTML for HTMX requests, JSON for API requests
                    if request.htmx:
                        return HttpResponse(
                            '<div class="alert alert-error text-sm py-2">'
                            '<i class="fa-solid fa-circle-xmark"></i> Too many requests. Please try again later.'
                            '</div>',
                            status=429
                        )
                    return JsonResponse(
                        {'error': 'Too many requests. Please try again later.'},
                        status=429
                    )

            return view_func(request, *args, **kwargs)
        return wrapper
    return decorator


def cache_page_per_tenant(timeout=300):
    """
    Tenant-aware page caching decorator for multi-tenant Django apps.

    Caches the response per tenant schema to avoid cross-tenant data leakage.
    Works with HTMX by caching partial and full responses separately.

    Args:
        timeout: Cache timeout in seconds (default 5 minutes)

    Usage:
        @cache_page_per_tenant(timeout=300)
        def my_dashboard(request):
            ...
    """
    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            from django.db import connection

            # Build tenant-aware cache key (varies by user role to prevent
            # admin UI being served from cache to non-admin users)
            schema = getattr(connection, 'schema_name', 'public')
            is_htmx = request.headers.get('HX-Request', '')
            path = request.get_full_path()
            role = 'admin' if is_school_admin(request.user) else 'staff'

            cache_key = f"page:{schema}:{view_func.__name__}:{path}:htmx={is_htmx}:role={role}"

            # Try to get cached response
            cached = cache.get(cache_key)
            if cached is not None:
                return HttpResponse(
                    cached['content'],
                    content_type=cached.get('content_type', 'text/html'),
                    status=cached.get('status', 200)
                )

            # Generate response
            response = view_func(request, *args, **kwargs)

            # Only cache successful GET responses
            if request.method == 'GET' and response.status_code == 200:
                # Don't cache responses with Set-Cookie
                if not response.cookies:
                    cache.set(cache_key, {
                        'content': response.content,
                        'content_type': response.get('Content-Type', 'text/html'),
                        'status': response.status_code,
                    }, timeout)

            return response
        return wrapper
    return decorator


# =============================================================================
# Education System Feature Gating
# =============================================================================

def get_current_tenant():
    """Get the current tenant (School) based on database connection schema."""
    from django.db import connection
    from schools.models import School
    try:
        return School.objects.get(schema_name=connection.schema_name)
    except School.DoesNotExist:
        return None


def requires_feature(feature_name, error_message=None):
    """
    Decorator to require a specific tenant feature for a view.

    Args:
        feature_name: Tenant property to check (e.g., 'has_programmes', 'has_houses', 'has_shs_levels')
        error_message: Custom error message

    Usage:
        @requires_feature('has_programmes')
        def programme_create(request):
            ...
    """
    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            from django.contrib import messages as django_messages

            tenant = get_current_tenant()
            if tenant and not getattr(tenant, feature_name, False):
                msg = error_message or "This feature is not available for your school's education system."

                # Handle HTMX requests
                if request.htmx:
                    return HttpResponse(
                        f'<div class="alert alert-warning"><i class="fa-solid fa-triangle-exclamation"></i> {msg}</div>',
                        status=403
                    )

                django_messages.warning(request, msg)
                return redirect('core:index')

            return view_func(request, *args, **kwargs)
        return wrapper
    return decorator


def requires_shs(view_func):
    """Decorator to require SHS education system."""
    return requires_feature('has_shs_levels', 'This feature is only available for SHS schools.')(view_func)


def requires_programmes(view_func):
    """Decorator to require programmes support (SHS or Both)."""
    return requires_feature('has_programmes', 'Programmes are only available for SHS schools.')(view_func)


def requires_houses(view_func):
    """Decorator to require houses support (SHS or Both)."""
    return requires_feature('has_houses', 'Houses are only available for SHS schools.')(view_func)


# =============================================================================
# Teacher Utility Functions and Decorators
# =============================================================================

def get_teacher_or_none(user):
    """
    Get the teacher profile from a user, or None if not a teacher.

    Returns:
        Teacher instance or None
    """
    if not getattr(user, 'is_teacher', False):
        return None
    return getattr(user, 'teacher_profile', None)


def teacher_required(view_func=None, *, htmx_error=False, error_message=None):
    """
    Decorator to require teacher access for a view.

    Args:
        htmx_error: If True, returns HTML error for HTMX requests instead of redirect
        error_message: Custom error message (default: "You do not have permission to access this page.")

    Usage:
        @teacher_required
        def my_view(request):
            teacher = request.teacher  # Teacher profile added to request
            ...

        @teacher_required(htmx_error=True)
        def htmx_view(request):
            ...
    """
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            if not request.user.is_authenticated:
                if htmx_error:
                    return HttpResponse('<div class="alert alert-error">Please login to continue.</div>', status=401)
                return redirect('accounts:login')

            teacher = get_teacher_or_none(request.user)
            if teacher is None:
                msg = error_message or "You do not have permission to access this page."
                if htmx_error:
                    return HttpResponse(f'<div class="alert alert-error">{msg}</div>', status=403)
                messages.error(request, msg)
                return redirect('core:index')

            # Add teacher to request for convenience
            request.teacher = teacher
            return view_func(request, *args, **kwargs)
        return _wrapped_view

    if view_func is not None:
        return decorator(view_func)
    return decorator


def get_teacher_classes(teacher, include_homeroom=True, include_assigned=True, active_only=True):
    """
    Get all classes a teacher has access to.

    Args:
        teacher: Teacher instance
        include_homeroom: Include classes where teacher is class teacher
        include_assigned: Include classes where teacher teaches a subject
        active_only: Only return active classes

    Returns:
        QuerySet of Class objects
    """
    from academics.models import Class, ClassSubject

    class_ids = set()

    if include_homeroom:
        homeroom_qs = Class.objects.filter(class_teacher=teacher)
        if active_only:
            homeroom_qs = homeroom_qs.filter(is_active=True)
        class_ids.update(homeroom_qs.values_list('id', flat=True))

    if include_assigned:
        assigned_ids = ClassSubject.objects.filter(teacher=teacher).values_list('class_assigned_id', flat=True)
        class_ids.update(assigned_ids)

    qs = Class.objects.filter(id__in=class_ids)
    if active_only:
        qs = qs.filter(is_active=True)

    return qs.order_by('level_number', 'name')


def teacher_has_class_access(teacher, class_obj):
    """
    Check if a teacher has access to a specific class.

    Returns:
        bool: True if teacher is homeroom teacher or teaches a subject in this class
    """
    from academics.models import ClassSubject

    # Check if homeroom teacher
    if class_obj.class_teacher_id == teacher.id:
        return True

    # Check if teaches any subject in this class
    return ClassSubject.objects.filter(
        teacher=teacher,
        class_assigned=class_obj
    ).exists()


def teacher_has_subject_access(teacher, class_obj, subject):
    """
    Check if a teacher has access to a specific class-subject combination.

    Returns:
        bool: True if teacher is assigned to teach this subject in this class
    """
    from academics.models import ClassSubject

    return ClassSubject.objects.filter(
        teacher=teacher,
        class_assigned=class_obj,
        subject=subject
    ).exists()


def generate_qr_code_base64(data, box_size=10, border=2):
    """
    Generate a QR code and return it as a base64 data URI.

    Args:
        data: The data to encode in the QR code (usually a URL)
        box_size: Size of each box in pixels (default 10)
        border: Border size in boxes (default 2)

    Returns:
        str: Base64 data URI string for embedding in HTML/PDF, or None if failed
    """
    try:
        import qrcode

        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=box_size,
            border=border,
        )
        qr.add_data(data)
        qr.make(fit=True)

        # Create image using default PIL/Pillow backend
        img = qr.make_image(fill_color="black", back_color="white")

        # Save to buffer as PNG
        buffer = BytesIO()
        img.save(buffer, format='PNG')
        buffer.seek(0)

        # Encode as base64
        img_base64 = base64.b64encode(buffer.getvalue()).decode()
        return f"data:image/png;base64,{img_base64}"

    except ImportError as e:
        logger.warning(f"qrcode or PIL package not installed: {e}")
        return None
    except Exception as e:
        logger.error(f"Failed to generate QR code: {e}")
        return None


def generate_verification_qr(verification_code, request=None, domain=None):
    """
    Generate a QR code for document verification.

    Args:
        verification_code: The verification code to encode
        request: Django request object (optional, used to build absolute URL)
        domain: Domain string like "school.example.com" (optional, used when request not available)

    Returns:
        str: Base64 data URI string, or None if failed
    """
    from django.conf import settings

    # Build the verification URL
    verify_path = f"/verify/{verification_code}/"

    if request:
        # Build absolute URL from request
        verification_url = request.build_absolute_uri(verify_path)
    elif domain:
        # Build URL from provided domain
        scheme = 'https'  # Default to https for security
        verification_url = f"{scheme}://{domain}{verify_path}"
    else:
        # Try to get base URL from settings
        base_url = getattr(settings, 'VERIFICATION_BASE_URL', None)
        if base_url:
            verification_url = f"{base_url.rstrip('/')}{verify_path}"
        else:
            # Fall back to relative path (won't be recognized as link by phone cameras)
            verification_url = verify_path

    return generate_qr_code_base64(verification_url, box_size=6, border=1)


# =============================================================================
# School Calendar Helpers
# =============================================================================

def is_valid_school_day(date, term=None):
    """
    Whether `date` is a working day, honoring a per-term school_days
    override for whichever Term covers that date, falling back to the
    school-wide SchoolSettings.school_days default otherwise.

    Pass `term` if you already have a likely candidate in hand (e.g. the
    current term) - it's used only if it actually covers `date`, so callers
    don't need to confirm in advance it's the *right* term for that specific
    date (e.g. an explicitly-chosen past-term date isn't `current_term` at
    all, but this still resolves it correctly by looking it up fresh).
    Otherwise the covering term is looked up with one query.
    """
    from core.models import SchoolSettings, Term

    if not (term and term.start_date <= date <= term.end_date):
        term = Term.objects.filter(start_date__lte=date, end_date__gte=date).first()
    if term:
        return term.is_school_day(date.isoweekday())
    return SchoolSettings.load().is_school_day(date.isoweekday())


def get_valid_school_days(start_date, end_date, term=None):
    """
    Return the sorted list of valid school days (date objects) in
    [start_date, end_date] inclusive - days that pass is_valid_school_day()
    and aren't a SchoolHoliday.

    Pass `term` when the whole range is known to fall within a single term
    (e.g. a term report's own date range) to skip the term-lookup query
    entirely. Otherwise (e.g. a freeform date range that may span several
    terms with different working-day patterns) all overlapping terms are
    fetched once and each day resolved against its own covering term.
    """
    from datetime import timedelta
    from core.models import SchoolHoliday, Term

    if start_date > end_date:
        return []

    if term and term.start_date <= start_date and end_date <= term.end_date:
        terms = [term]
    else:
        terms = list(Term.objects.filter(
            start_date__lte=end_date, end_date__gte=start_date
        ).only('start_date', 'end_date', 'school_days'))

    def _covering_term(d):
        for t in terms:
            if t.start_date <= d <= t.end_date:
                return t
        return None

    candidates = [
        start_date + timedelta(days=i)
        for i in range((end_date - start_date).days + 1)
    ]
    candidates = [d for d in candidates if is_valid_school_day(d, term=_covering_term(d))]
    if not candidates:
        return []

    holidays = SchoolHoliday.get_holiday_dates(candidates)
    return [d for d in candidates if d not in holidays]


def count_valid_school_days(start_date, end_date, term=None):
    """Count of valid school days in [start_date, end_date] inclusive."""
    return len(get_valid_school_days(start_date, end_date, term=term))


def get_holiday_dates_with_category(start_date, end_date, term=None):
    """
    Return {date: category_name} for every date in [start_date, end_date]
    that would otherwise be a school day (passes is_valid_school_day()) but
    is excluded by a SchoolHoliday - e.g. for a report-card breakdown of
    "Public Holidays: 5, Weather Closure: 3". Ordinary non-school days
    (weekends, or days outside a term's school_days pattern) aren't
    holidays and are never included here.

    Mirrors the candidate-building in get_valid_school_days() above -
    duplicated rather than shared since the two return different things
    (valid days vs. excluded-with-reason) and both are simple enough that
    factoring out a shared helper would cost more readability than it saves.
    """
    from datetime import timedelta
    from core.models import SchoolHoliday, Term

    if start_date > end_date:
        return {}

    if term and term.start_date <= start_date and end_date <= term.end_date:
        terms = [term]
    else:
        terms = list(Term.objects.filter(
            start_date__lte=end_date, end_date__gte=start_date
        ).only('start_date', 'end_date', 'school_days'))

    def _covering_term(d):
        for t in terms:
            if t.start_date <= d <= t.end_date:
                return t
        return None

    candidates = [
        start_date + timedelta(days=i)
        for i in range((end_date - start_date).days + 1)
    ]
    candidates = [d for d in candidates if is_valid_school_day(d, term=_covering_term(d))]
    if not candidates:
        return {}

    return SchoolHoliday.get_holiday_dates_with_category(candidates)
