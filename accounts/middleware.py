import logging

from django.contrib.auth import logout
from django.shortcuts import redirect
from django.urls import NoReverseMatch, reverse

from .isolation import SESSION_SCHOOL_KEY, current_school_key

logger = logging.getLogger(__name__)


# Files and background requests the browser makes by itself (the offline
# service worker, health checks, the development auto-refresh). The
# password-change and profile-setup checks let these through: redirecting
# them to a form makes the browser reload that form, and a reload landing
# while a new password is saved signed the person straight out.
BACKGROUND_PATH_PREFIXES = ('/static/', '/media/', '/sw.js', '/offline/', '/health/', '/__reload__/')


class SchoolSessionMiddleware:
    """
    Sign out any session being used at a school other than the one it was
    created at. Must come after AuthenticationMiddleware.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated:
            school = current_school_key()
            bound = request.session.get(SESSION_SCHOOL_KEY)
            if bound is None:
                # Signed in before this check existed; the session can only
                # have come from this school, since its user exists here.
                request.session[SESSION_SCHOOL_KEY] = school
            elif bound != school:
                logger.warning(
                    "Session from school %s used at school %s; signing it out", bound, school,
                )
                logout(request)
        return self.get_response(request)


class ForcePasswordChangeMiddleware:
    """
    Middleware to force users to change their password on first login.
    Redirects users with must_change_password=True to the password change page.
    """

    # URL names that should be accessible even when password change is required
    ALLOWED_URL_NAMES = [
        'accounts:password_change',
        'accounts:logout',
        'admin:logout',
    ]

    def __init__(self, get_response):
        self.get_response = get_response
        # Cache resolved URLs at startup (they don't change at runtime)
        self._allowed_paths = None
        self._password_change_url = None

    def _resolve_urls(self):
        """Lazily resolve and cache URL paths on first use."""
        if self._allowed_paths is not None:
            return
        self._allowed_paths = set()
        for url_name in self.ALLOWED_URL_NAMES:
            try:
                self._allowed_paths.add(reverse(url_name))
            except NoReverseMatch:
                pass
        try:
            self._password_change_url = reverse('accounts:password_change')
        except NoReverseMatch:
            self._password_change_url = '/accounts/password/change/'

    def __call__(self, request):
        if request.user.is_authenticated:
            # Check if user must change password
            if getattr(request.user, 'must_change_password', False):
                self._resolve_urls()
                current_path = request.path

                # Check if current path is allowed
                is_allowed = current_path in self._allowed_paths

                # Also allow files and background requests: redirecting
                # those reloads the page while the password is being saved
                if current_path.startswith(BACKGROUND_PATH_PREFIXES):
                    is_allowed = True

                if not is_allowed:
                    return redirect(self._password_change_url)

        response = self.get_response(request)
        return response


class ProfileSetupMiddleware:
    """
    Middleware to force teachers and parents to complete profile setup.
    Redirects users with profile_setup_completed=False to the setup wizard.

    Only applies to:
    - Teachers (is_teacher=True)
    - Parents (is_parent=True)

    Does NOT apply to:
    - School admins
    - Platform admins (superusers)
    - Users who haven't changed their password yet (handled first by ForcePasswordChangeMiddleware)
    """

    ALLOWED_URL_NAMES = [
        'accounts:profile_setup',
        'accounts:profile_setup_step',
        'accounts:logout',
        'admin:logout',
    ]

    ALLOWED_PATH_PREFIXES = [
        *BACKGROUND_PATH_PREFIXES,
        '/profile-setup/',
    ]

    def __init__(self, get_response):
        self.get_response = get_response
        # Cache resolved URLs at startup (they don't change at runtime)
        self._allowed_paths = None
        self._profile_setup_url = None

    def _resolve_urls(self):
        """Lazily resolve and cache URL paths on first use."""
        if self._allowed_paths is not None:
            return
        self._allowed_paths = set()
        for url_name in self.ALLOWED_URL_NAMES:
            try:
                self._allowed_paths.add(reverse(url_name))
            except NoReverseMatch:
                pass
        try:
            self._profile_setup_url = reverse('accounts:profile_setup')
        except NoReverseMatch:
            self._profile_setup_url = '/accounts/profile-setup/'

    def __call__(self, request):
        if request.user.is_authenticated:
            # Skip if user must change password first (handled by ForcePasswordChangeMiddleware)
            if getattr(request.user, 'must_change_password', False):
                return self.get_response(request)

            # Only apply to teachers and parents
            is_applicable_user = (
                getattr(request.user, 'is_teacher', False) or
                getattr(request.user, 'is_parent', False)
            )

            # Check if profile setup is needed
            needs_setup = not getattr(request.user, 'profile_setup_completed', True)

            if is_applicable_user and needs_setup:
                self._resolve_urls()
                current_path = request.path

                # Check if path is allowed
                is_allowed = current_path in self._allowed_paths

                # Check path prefixes
                if not is_allowed:
                    for prefix in self.ALLOWED_PATH_PREFIXES:
                        if current_path.startswith(prefix):
                            is_allowed = True
                            break

                if not is_allowed:
                    return redirect(self._profile_setup_url)

        return self.get_response(request)
