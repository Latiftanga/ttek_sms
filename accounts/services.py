"""
Account hand-over: getting a person signed in without depending on email.

Email delivery is unreliable (spam folders, bounces, misconfigured SMTP), and
an accepted email is not a delivered email. So every account flow - teacher,
student, guardian - ends by showing the admin a hand-over panel with
everything needed to give access directly: a copyable link or temporary
password, a WhatsApp share link, and a QR code to scan in person. Emailing
is offered on top of that, never instead of it.
"""
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cached_property
from smtplib import SMTPException
from urllib.parse import quote

from django.core.mail import send_mail
from django.db import connection
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format

from core.email_backend import get_from_email
from core.utils import generate_qr_code_base64

from .constants import (
    INVITATION_EXPIRY_HOURS,
    TEMP_PASSWORD_ALPHABET,
    TEMP_PASSWORD_LENGTH,
)
from .phone import format_local_phone, normalize_login_phone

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


def _school_name():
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


def send_handover_email(handover, recipient):
    """
    Email the hand-over message to ``recipient``. Returns True if the mail
    server accepted it - which is not proof of delivery, so callers must
    still show the hand-over panel.
    """
    subject = (
        f"Your {handover.school_name} invitation" if handover.is_invitation
        else f"Your {handover.school_name} login details"
    )
    try:
        send_mail(subject, handover.message, get_from_email(), [recipient], fail_silently=False)
    except (SMTPException, OSError):
        logger.exception("Failed to send account hand-over email")
        return False
    return True


def invitation_handover(request, invitation, *, name, phone, accept_url_name):
    """Build the hand-over for a pending invitation."""
    link = request.build_absolute_uri(reverse(accept_url_name, args=[invitation.token]))
    return Handover(
        name=name,
        login_id=invitation.email,
        link=link,
        school_name=_school_name(),
        phone=phone or '',
        expires_at=invitation.expires_at,
    )


def password_handover(request, user, password, *, name, phone, login_id=None):
    """
    Build the hand-over for a freshly set temporary password.

    ``login_id`` defaults to the user's email; pass something easier where
    one exists (a student's admission number). If the user can also sign in
    with their phone, the message says so.
    """
    return Handover(
        name=name,
        login_id=login_id or user.email,
        link=request.build_absolute_uri(reverse('accounts:login')),
        school_name=_school_name(),
        phone=phone or '',
        temp_password=password,
        also_login=f"your phone number {format_local_phone(user.phone)}" if user.phone else '',
    )
