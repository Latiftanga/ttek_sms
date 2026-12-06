"""
Tenant-aware email backend.

Two ways a school's email goes out:

* **Platform sending (the default).** Sent through the platform's own
  account (EMAIL_HOST / DEFAULT_FROM_EMAIL), shown as coming from the
  school - "Willgif School" <noreply@platform> - with replies going to the
  school's own address. Schools have nothing to set up or keep working.

* **The school's own account** (SchoolSettings.email_enabled), e.g. a Gmail
  address with an app password. Those app passwords stop working whenever
  the account password changes, so if the school's account is rejected the
  email is sent through the platform instead and the school's admins are
  told to fix or switch off their own account.
"""
import logging
from email.utils import formataddr, parseaddr
from smtplib import SMTPAuthenticationError

from django.conf import settings as django_settings
from django.core.cache import cache
from django.core.mail.backends.console import EmailBackend as ConsoleBackend
from django.core.mail.backends.smtp import EmailBackend as DjangoSMTPBackend
from django.db import connection

logger = logging.getLogger(__name__)

# Cache keys are per school (see CACHES KEY_FUNCTION).
OWN_ACCOUNT_FAILING_KEY = 'school_email_own_account_failing'
OWN_ACCOUNT_ALERTED_KEY = 'school_email_own_account_alerted'
OWN_ACCOUNT_FAILING_TTL = 7 * 24 * 3600
OWN_ACCOUNT_ALERT_EVERY = 24 * 3600


def sender_domain_mismatch(login, from_address):
    """
    Return (sender_domain, login_domain) when mail sent as ``from_address``
    through the SMTP account ``login`` comes from a different domain - which
    receiving servers often treat as spam - otherwise None.

    ``from_address`` may include a display name ("School <info@x.com>").
    """
    from email.utils import parseaddr

    sender = parseaddr(from_address or '')[1]
    if '@' not in (login or '') or '@' not in sender:
        return None
    login_domain = login.rsplit('@', 1)[1].lower()
    sender_domain = sender.rsplit('@', 1)[1].lower()
    if login_domain == sender_domain:
        return None
    return sender_domain, login_domain


def _school_settings():
    """This school's SchoolSettings, or None outside a school (platform pages, errors)."""
    if connection.schema_name == 'public':
        return None
    try:
        from core.models import SchoolSettings
        return SchoolSettings.load()
    except Exception as e:  # noqa: BLE001 - a settings problem must never stop email
        logger.warning("Failed to load school email settings: %s", e)
        return None


def _current_school():
    """
    The School being served. Background tasks run inside schema_context,
    which only provides a stand-in holding the schema name, so look the
    school up when needed.
    """
    tenant = getattr(connection, 'tenant', None)
    if tenant is None or hasattr(tenant, 'name'):
        return tenant
    from django_tenants.utils import get_tenant_model
    return get_tenant_model().objects.filter(schema_name=connection.schema_name).first()


def uses_own_account(school_settings):
    return bool(school_settings and school_settings.email_enabled)


def platform_address():
    """The bare address platform mail is sent from (DEFAULT_FROM_EMAIL without its name)."""
    return parseaddr(django_settings.DEFAULT_FROM_EMAIL)[1]


def _school_name(school_settings):
    if school_settings and school_settings.email_from_name:
        return school_settings.email_from_name
    school = _current_school()
    return (getattr(school, 'display_name', '') or getattr(school, 'name', '')) or ''


def platform_sender(school_settings):
    """From header for platform sending: the school's name at the platform's address."""
    name = _school_name(school_settings)
    return formataddr((name, platform_address())) if name else django_settings.DEFAULT_FROM_EMAIL


def own_sender(school_settings):
    """
    From header for the school's own account. Defaults to the account it
    signs in with: Yahoo and Outlook reject any other address, and Gmail
    replaces it.
    """
    address = school_settings.email_from_address or school_settings.email_host_user
    if not address:
        return platform_sender(school_settings)
    name = _school_name(school_settings)
    return formataddr((name, address)) if name else address


def school_reply_to(school_settings):
    """Where replies to platform-sent mail should go: the school's own address, if known."""
    candidates = [getattr(_current_school(), 'email', '')]
    if school_settings:
        candidates += [school_settings.email_from_address, school_settings.email_host_user]
    return next((c for c in candidates if c and '@' in c), '')


def get_from_email():
    """The From header for mail sent now, matching the account it will go out through."""
    school_settings = _school_settings()
    if school_settings is None:
        return django_settings.DEFAULT_FROM_EMAIL
    if uses_own_account(school_settings):
        return own_sender(school_settings)
    return platform_sender(school_settings)


def platform_can_send():
    """Whether the platform account is set up to send real mail (or print it, in development)."""
    backend = getattr(django_settings, 'DEFAULT_EMAIL_BACKEND', '')
    if 'console' in backend.lower():
        return True
    return bool(getattr(django_settings, 'EMAIL_HOST', '') and getattr(django_settings, 'EMAIL_HOST_USER', ''))


def own_account_failing_since():
    """When the school's own account was last rejected (ISO timestamp), or None."""
    return cache.get(OWN_ACCOUNT_FAILING_KEY)


def _report_own_account_failure(school_settings, exc):
    from django.utils import timezone

    logger.warning(
        "School email account %s was rejected (%s); sending through the platform instead",
        school_settings.email_host_user, exc,
    )
    cache.set(OWN_ACCOUNT_FAILING_KEY, timezone.now().isoformat(), OWN_ACCOUNT_FAILING_TTL)
    if not cache.add(OWN_ACCOUNT_ALERTED_KEY, True, OWN_ACCOUNT_ALERT_EVERY):
        return  # Admins were already told today.
    try:
        from django.urls import reverse

        from core.models import Notification

        Notification.notify_admins(
            title="School email password needs updating",
            message=(
                f"Emails could not be sent from {school_settings.email_host_user}: the email "
                "provider rejected the app password. This happens whenever that account's "
                "password changes. Emails are being sent by the system instead, so nothing "
                "is lost. In Settings > Email, either turn off \"use our own email\" "
                "(recommended) or enter a new app password."
            ),
            notification_type='warning',
            category='system',
            icon='fa-solid fa-envelope-circle-check',
            link=reverse('core:settings'),
        )
    except Exception:
        logger.exception("Could not notify admins about the failing school email account")


class TenantEmailBackend:
    """
    Sends each school's mail through the platform account, or through the
    school's own account if it has one set up (see module docstring).

    ``platform_fallback=False`` turns off sending through the platform when
    the school's own account is rejected - for testing that account.
    """

    def __init__(self, fail_silently=False, platform_fallback=True, **kwargs):
        self.fail_silently = fail_silently
        self.platform_fallback = platform_fallback
        self._backend = None

    def _get_backend(self):
        """The backend the current school's mail goes through first."""
        school_settings = _school_settings()
        if uses_own_account(school_settings):
            return self._school_backend(school_settings)
        return self._get_global_backend()

    def _school_backend(self, school_settings):
        if school_settings.email_backend == 'console':
            return ConsoleBackend(fail_silently=self.fail_silently)
        return DjangoSMTPBackend(
            host=school_settings.email_host or django_settings.EMAIL_HOST,
            port=school_settings.email_port or django_settings.EMAIL_PORT,
            username=school_settings.email_host_user or django_settings.EMAIL_HOST_USER,
            password=school_settings.email_host_password or django_settings.EMAIL_HOST_PASSWORD,
            use_tls=school_settings.email_use_tls,
            use_ssl=school_settings.email_use_ssl,
            fail_silently=self.fail_silently,
        )

    def _get_global_backend(self):
        """Return email backend using global Django settings."""
        backend_path = getattr(
            django_settings,
            'DEFAULT_EMAIL_BACKEND',
            'django.core.mail.backends.console.EmailBackend'
        )
        if 'console' in backend_path.lower():
            return ConsoleBackend(fail_silently=self.fail_silently)
        return DjangoSMTPBackend(
            host=getattr(django_settings, 'EMAIL_HOST', 'localhost'),
            port=getattr(django_settings, 'EMAIL_PORT', 587),
            username=getattr(django_settings, 'EMAIL_HOST_USER', ''),
            password=getattr(django_settings, 'EMAIL_HOST_PASSWORD', ''),
            use_tls=getattr(django_settings, 'EMAIL_USE_TLS', True),
            use_ssl=getattr(django_settings, 'EMAIL_USE_SSL', False),
            fail_silently=self.fail_silently,
        )

    def open(self):
        """Open connection to the mail server."""
        self._backend = self._get_backend()
        return self._backend.open()

    def close(self):
        """Close connection to the mail server."""
        if self._backend is not None:
            self._backend.close()
            self._backend = None

    def send_messages(self, email_messages):
        """Send one or more EmailMessage objects and return the number sent."""
        if not email_messages:
            return 0
        school_settings = _school_settings()
        if school_settings is None:
            return self._get_global_backend().send_messages(email_messages)
        if not uses_own_account(school_settings):
            return self._send_via_platform(email_messages, school_settings)

        # Mail addressed from the platform (e.g. Django's password reset uses
        # DEFAULT_FROM_EMAIL) must come from the school's account here.
        platform = platform_address().lower()
        for message in email_messages:
            if parseaddr(message.from_email)[1].lower() == platform:
                message.from_email = own_sender(school_settings)

        try:
            sent = self._school_backend(school_settings).send_messages(email_messages)
        except SMTPAuthenticationError as exc:
            if not (self.platform_fallback and platform_can_send()):
                raise
            _report_own_account_failure(school_settings, exc)
            return self._send_via_platform(email_messages, school_settings)
        if sent:
            cache.delete(OWN_ACCOUNT_FAILING_KEY)
        return sent

    def _send_via_platform(self, email_messages, school_settings):
        sender = platform_sender(school_settings)
        reply_to = school_reply_to(school_settings)
        for message in email_messages:
            message.from_email = sender
            if reply_to and not message.reply_to:
                message.reply_to = [reply_to]
        return self._get_global_backend().send_messages(email_messages)
