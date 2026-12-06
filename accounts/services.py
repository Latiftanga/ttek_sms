"""
Account hand-over: getting a person signed in without depending on email.

Email delivery is unreliable (spam folders, bounces, misconfigured SMTP), and
an accepted email is not a delivered email. So every account flow - teacher,
student, guardian - ends by showing the admin a hand-over panel with
everything needed to give access directly: a copyable link or temporary
password, a WhatsApp share link, and a QR code to scan in person. Emailing
is offered on top of that, never instead of it: it is queued, sent in the
background with retries, and its outcome is shown on the account pages.
"""
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cached_property
from urllib.parse import quote

from django.db import connection, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format

from communications.models import EmailMessage, SMSMessage
from communications.tasks import send_communication_task
from core.models import SchoolSettings
from core.utils import generate_qr_code_base64

from .constants import (
    INVITATION_EXPIRY_HOURS,
    TEMP_PASSWORD_ALPHABET,
    TEMP_PASSWORD_LENGTH,
)
from .phone import format_local_phone, normalize_login_phone
from .tasks import send_account_email

logger = logging.getLogger(__name__)


def generate_temp_password(length=TEMP_PASSWORD_LENGTH):
    """Return a random temporary password that is easy to read aloud."""
    return ''.join(secrets.choice(TEMP_PASSWORD_ALPHABET) for _ in range(length))


def set_temporary_password(user):
    """
    Give ``user`` a new temporary password and return it.

    The user must choose their own password at next sign-in. Changing the
    password hash also signs the user out of any existing sessions.
    """
    password = generate_temp_password()
    user.set_password(password)
    user.must_change_password = True
    user.save(update_fields=['password', 'must_change_password'])
    return password


def renew_or_create_invitation(invitations, create):
    """
    Return a usable invitation, keeping an already-shared link working.

    ``invitations`` is the person's invitation queryset (e.g.
    ``teacher.invitations``). If one is still pending and unexpired, its
    expiry is pushed out and it is reused, so a link the admin already sent
    over WhatsApp keeps working. Otherwise ``create()`` makes a fresh one
    (the model's create_for_* helpers also cancel stale pending ones).
    """
    invitation = invitations.filter(
        status='pending', expires_at__gt=timezone.now(),
    ).order_by('-created_at').first()
    if invitation is None:
        return create()
    invitation.expires_at = timezone.now() + timedelta(hours=INVITATION_EXPIRY_HOURS)
    invitation.save(update_fields=['expires_at'])
    return invitation


def whatsapp_share_url(message, phone=None):
    """
    Build a wa.me link that opens WhatsApp with ``message`` ready to send.

    With a recognisable phone number the chat opens directly; otherwise
    WhatsApp asks the admin to pick a contact.
    """
    e164 = normalize_login_phone(phone)
    base = f'https://wa.me/{e164[1:]}' if e164 else 'https://wa.me/'
    return f'{base}?text={quote(message)}'


def school_display_name():
    """The current school's name, for messages sent to its people."""
    school = getattr(connection, 'tenant', None)
    return getattr(school, 'name', '') or 'the school portal'


@dataclass(frozen=True)
class Handover:
    """
    Everything an admin needs to hand account access to one person.

    Exactly one of two shapes:
    - invitation: ``link`` is the invite link; the person sets their password.
    - temporary password: ``temp_password`` is set and ``link`` is the login
      page; the person must change the password after signing in.
    """
    name: str
    login_id: str
    link: str
    school_name: str
    phone: str = ''
    temp_password: str = ''
    expires_at: datetime | None = None
    also_login: str = ''  # another way to sign in, e.g. "your phone number 024 123 4567"

    @property
    def is_invitation(self):
        return not self.temp_password

    @property
    def message(self):
        """Plain-text message for WhatsApp, SMS, or reading aloud."""
        if self.is_invitation:
            expiry = date_format(timezone.localtime(self.expires_at), 'j M Y')
            return (
                f"Hello {self.name}, your {self.school_name} account is ready.\n"
                f"Open this link to choose your password: {self.link}\n"
                f"You will sign in with: {self.login_id}\n"
                f"The link expires on {expiry}."
            )
        return (
            f"Hello {self.name}, here are your {self.school_name} login details.\n"
            f"Sign in at: {self.link}\n"
            f"Login: {self.login_id}{self._also_login_suffix}\n"
            f"Temporary password: {self.temp_password}\n"
            f"You will be asked to choose your own password after you sign in."
        )

    @property
    def phone_display(self):
        e164 = normalize_login_phone(self.phone)
        return format_local_phone(e164) if e164 else self.phone

    @property
    def sms_text(self):
        """
        Short version for SMS, which is charged per 160 characters. The login
        page link is left out of password texts to keep them to two parts.
        """
        if self.is_invitation:
            expiry = date_format(timezone.localtime(self.expires_at), 'j M')
            return (
                f"{self.school_name}: Hello {self.name}, set your password here: "
                f"{self.link} (expires {expiry})"
            )
        return (
            f"{self.school_name}: Hello {self.name}, login: {self.login_id}, "
            f"temporary password: {self.temp_password}. You'll choose a new one when you sign in."
        )

    @property
    def _also_login_suffix(self):
        return f" (or {self.also_login})" if self.also_login else ''

    @property
    def whatsapp_url(self):
        return whatsapp_share_url(self.message, self.phone)

    @cached_property
    def qr_code(self):
        """
        QR code (data URI) for the link, or None if generation failed.

        For temporary passwords this encodes only the login page, never the
        password, so a photo of the screen does not leak credentials.
        """
        return generate_qr_code_base64(self.link, box_size=6)


def queue_account_email(*, recipient, subject, body, recipient_name='',
                        html_body=None, stored_body=None, created_by=None):
    """
    Log an account email and send it in the background once the current
    transaction commits. Returns the EmailMessage log record, whose status
    the account pages show (queued, handed to the mail server, or failed).

    ``stored_body`` is what gets saved in the log when ``body`` contains
    something that must not be stored, such as a temporary password.
    """
    record = EmailMessage.objects.create(
        recipient_email=recipient,
        recipient_name=recipient_name[:100],
        subject=subject,
        message=body if stored_body is None else stored_body,
        message_type=EmailMessage.MessageType.ACCOUNT,
        created_by=created_by,
    )
    schema_name = connection.schema_name

    def enqueue():
        try:
            send_account_email.delay(schema_name, record.pk, body, html_body)
        except Exception:  # Broker down: record it rather than erroring the page.
            logger.exception("Could not queue account email %s", record.pk)
            record.mark_failed("Could not start sending. The background worker may be down.")

    transaction.on_commit(enqueue)
    return record


def queue_handover_email(handover, recipient, created_by=None):
    """Email the hand-over message; the stored copy never contains the password."""
    subject = (
        f"Your {handover.school_name} invitation" if handover.is_invitation
        else f"Your {handover.school_name} login details"
    )
    stored_body = None
    if handover.temp_password:
        stored_body = handover.message.replace(handover.temp_password, '[hidden]')
    return queue_account_email(
        recipient=recipient, recipient_name=handover.name, subject=subject,
        body=handover.message, stored_body=stored_body, created_by=created_by,
    )


def school_sms_enabled():
    """Whether this school has SMS sending turned on (and so pays for it)."""
    return bool(SchoolSettings.load().sms_enabled)


def sms_target(phone):
    """
    The number to offer texting, formatted for display, or '' when SMS can't
    be used (school SMS off, or no valid number).
    """
    e164 = normalize_login_phone(phone)
    if not e164 or not school_sms_enabled():
        return ''
    return format_local_phone(e164)


def queue_account_sms(*, phone, body, stored_body=None, recipient_name='', created_by=None):
    """
    Log an account SMS and send it in the background after the request
    commits, through the school's SMS provider. Returns the SMSMessage, or
    None if ``phone`` isn't a usable number.

    ``stored_body`` replaces ``body`` in the log when the text contains a
    password or code.
    """
    e164 = normalize_login_phone(phone)
    if not e164:
        return None
    record = SMSMessage.objects.create(
        recipient_phone=e164,
        recipient_name=recipient_name[:100],
        message=body if stored_body is None else stored_body,
        message_type=SMSMessage.MessageType.ACCOUNT,
        created_by=created_by,
    )
    schema_name = connection.schema_name

    def enqueue():
        try:
            send_communication_task.delay(schema_name, e164, body, record.pk)
        except Exception:  # Broker down: record it rather than erroring the page.
            logger.exception("Could not queue account SMS %s", record.pk)
            record.mark_failed("Could not start sending. The background worker may be down.")

    transaction.on_commit(enqueue)
    return record


def queue_handover_sms(handover, created_by=None):
    """
    Text the hand-over to ``handover.phone``; the logged copy hides any
    password. Returns the SMSMessage, or None if the school has SMS off or
    there's no valid number.
    """
    if not school_sms_enabled():
        return None
    stored_body = None
    if handover.temp_password:
        stored_body = handover.sms_text.replace(handover.temp_password, '[hidden]')
    return queue_account_sms(
        phone=handover.phone, body=handover.sms_text, stored_body=stored_body,
        recipient_name=handover.name, created_by=created_by,
    )


def text_handover_if_requested(request, handover):
    """
    Queue an SMS of the hand-over when the admin ticked "send_sms".
    Returns 'queued' for the hand-over panel, or None.
    """
    if not request.POST.get('send_sms'):
        return None
    return 'queued' if queue_handover_sms(handover, created_by=request.user) else None


def latest_account_sms(*phones):
    """The most recent account SMS sent to any of ``phones``, or None."""
    numbers = {normalize_login_phone(p) for p in phones} - {None}
    if not numbers:
        return None
    return (
        SMSMessage.objects
        .filter(recipient_phone__in=numbers, message_type=SMSMessage.MessageType.ACCOUNT)
        .order_by('-created_at')
        .first()
    )


def latest_account_email(*addresses):
    """The most recent account email sent to any of ``addresses``, or None."""
    addresses = [a for a in addresses if a]
    if not addresses:
        return None
    query = Q()
    for address in addresses:
        query |= Q(recipient_email__iexact=address)
    return (
        EmailMessage.objects
        .filter(query, message_type=EmailMessage.MessageType.ACCOUNT)
        .order_by('-created_at')
        .first()
    )


def invitation_handover(request, invitation, *, name, phone, accept_url_name):
    """Build the hand-over for a pending invitation."""
    link = request.build_absolute_uri(reverse(accept_url_name, args=[invitation.token]))
    return Handover(
        name=name,
        login_id=invitation.email,
        link=link,
        school_name=school_display_name(),
        phone=phone or '',
        expires_at=invitation.expires_at,
    )


def password_handover(request, user, password, *, name, phone, login_id=None):
    """
    Build the hand-over for a freshly set temporary password.

    ``login_id`` defaults to ``user.login_id`` (email, else phone); pass
    something easier where one exists (a student's admission number). If the
    user can also sign in with their phone, the message says so.
    """
    login_id = login_id or user.login_id
    phone_login = format_local_phone(user.phone) if user.phone else ''
    return Handover(
        name=name,
        login_id=login_id,
        link=request.build_absolute_uri(reverse('accounts:login')),
        school_name=school_display_name(),
        phone=phone or '',
        temp_password=password,
        also_login=f"your phone number {phone_login}" if phone_login and phone_login != login_id else '',
    )
