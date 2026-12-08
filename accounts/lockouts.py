"""
Sign-in lockouts (django-axes): whose address a failed sign-in counts
against, who is locked out right now, and unlocking them.

A lockout is kept per sign-in name *and* address (settings
AXES_LOCKOUT_PARAMETERS), so a teacher mistyping their password locks only
themselves on that device - not everyone at the school, who all share the
school's Wi-Fi address (and, before this, nginx's address).
"""
import ipaddress
from datetime import timedelta

from django.conf import settings
from django.utils import timezone


def client_ip(request):
    """
    The visitor's real address (AXES_CLIENT_IP_CALLABLE).

    Requests reach Django through nginx, so REMOTE_ADDR is nginx's address
    on the Docker network, the same for everyone. Behind it, production has
    Cloudflare, which puts the visitor's address in CF-Connecting-IP (and
    overwrites any value a visitor sends; nginx only accepts Cloudflare);
    without Cloudflare, nginx puts it in X-Real-IP. Those headers are only
    believed when the request came from a private address - our own nginx -
    so nobody reaching Django directly can choose the address they're
    counted against.
    """
    remote = request.META.get('REMOTE_ADDR', '')
    try:
        via_our_proxy = ipaddress.ip_address(remote).is_private
    except ValueError:
        via_our_proxy = False
    if via_our_proxy:
        for header in ('HTTP_CF_CONNECTING_IP', 'HTTP_X_REAL_IP'):
            value = request.META.get(header, '').strip()
            try:
                return str(ipaddress.ip_address(value))
            except ValueError:
                continue
    return remote or None


def _recent_lockouts():
    """Attempt records at or over the failure limit and still within the cool-off."""
    from axes.models import AccessAttempt

    since = timezone.now() - timedelta(hours=settings.AXES_COOLOFF_TIME)
    return AccessAttempt.objects.filter(
        failures_since_start__gte=settings.AXES_FAILURE_LIMIT, attempt_time__gte=since,
    )


def _user_for(login_name, cache):
    """The user ``login_name`` (email, phone or admission number) signs in as, or None."""
    from accounts.backends import find_user_by_identifier

    if login_name not in cache:
        cache[login_name] = find_user_by_identifier(login_name) if login_name else None
    return cache[login_name]


def locked_user_ids():
    """Ids of users locked out of signing in right now (on any device)."""
    cache = {}
    ids = set()
    for name in _recent_lockouts().values_list('username', flat=True).distinct():
        user = _user_for(name, cache)
        if user is not None:
            ids.add(user.pk)
    return ids


def unlock(users):
    """
    Clear every failed sign-in recorded against ``users`` - under any name
    they sign in with and from any address. Returns how many users had any.
    """
    from axes.models import AccessAttempt

    wanted = {user.pk for user in users}
    if not wanted:
        return 0
    cache = {}
    names = [
        name for name in AccessAttempt.objects.values_list('username', flat=True).distinct()
        if (user := _user_for(name, cache)) is not None and user.pk in wanted
    ]
    if not names:
        return 0
    unlocked = {_user_for(name, cache).pk for name in names}
    AccessAttempt.objects.filter(username__in=names).delete()
    return len(unlocked)
