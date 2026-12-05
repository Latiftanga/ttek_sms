"""Background sending of account emails (invitations, login details)."""
import logging
import socket
from smtplib import (
    SMTPAuthenticationError,
    SMTPException,
    SMTPRecipientsRefused,
    SMTPResponseException,
    SMTPSenderRefused,
)

from celery import shared_task
from django.core.mail import EmailMultiAlternatives
from django_tenants.utils import schema_context

logger = logging.getLogger(__name__)

MAX_RETRIES = 4  # with exponential backoff: 1, 2, 4, 8 minutes


def is_permanent_failure(exc):
    """True if retrying can't help: a bad address or a server-side refusal (5xx)."""
    if isinstance(exc, SMTPRecipientsRefused):
        return True
    return isinstance(exc, SMTPResponseException) and exc.smtp_code >= 500


def describe_failure(exc):
    """A short explanation an admin can act on, stored on the email log."""
    if isinstance(exc, SMTPAuthenticationError):
        return "The mail server rejected the username or password in the email settings."
    if isinstance(exc, SMTPRecipientsRefused):
        return "The mail server refused this address. Check it is typed correctly."
    if isinstance(exc, SMTPSenderRefused):
        return "The mail server refused the From address in the email settings."
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "The mail server did not respond in time."
    if isinstance(exc, OSError) and not isinstance(exc, SMTPException):
        return "Could not connect to the mail server."
    return f"Mail server error: {exc}"[:300]


@shared_task(bind=True, max_retries=MAX_RETRIES)
def send_account_email(self, schema_name, record_id, body, html_body=None):
    """
    Send one logged account email, retrying temporary failures.

    ``body`` is passed separately from the stored record because the record
    keeps a copy with any temporary password removed.
    """
    with schema_context(schema_name):
        from communications.models import EmailMessage
        from core.email_backend import get_from_email

        record = EmailMessage.objects.filter(pk=record_id).first()
        if record is None:
            logger.warning("Account email %s not found in %s", record_id, schema_name)
            return
        if record.status == EmailMessage.Status.SENT:
            return  # Already delivered to the mail server; don't send twice.

        message = EmailMultiAlternatives(
            record.subject, body, get_from_email(), [record.recipient_email],
        )
        if html_body:
            message.attach_alternative(html_body, 'text/html')

        try:
            message.send(fail_silently=False)
        except (SMTPException, OSError) as exc:
            final = is_permanent_failure(exc) or self.request.retries >= self.max_retries
            logger.warning(
                "Account email %s failed (attempt %d, %s): %s", record_id,
                self.request.retries + 1, 'giving up' if final else 'will retry', exc,
            )
            if final:
                record.mark_failed(describe_failure(exc))
                return
            raise self.retry(exc=exc, countdown=60 * 2 ** self.request.retries)

        record.mark_sent()
