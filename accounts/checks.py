"""System checks for platform-wide account email settings."""
from django.conf import settings
from django.core.checks import Warning, register


@register()
def check_platform_email_sender(app_configs, **kwargs):
    """
    Warn when the platform's fallback mail settings send from a domain that
    doesn't match the SMTP login. Schools without their own SMTP use these
    settings for invitations and login details, so mismatched mail landing
    in spam leaves people unable to get in.
    """
    from core.email_backend import sender_domain_mismatch

    if 'smtp' not in getattr(settings, 'DEFAULT_EMAIL_BACKEND', '').lower():
        return []
    mismatch = sender_domain_mismatch(settings.EMAIL_HOST_USER, settings.DEFAULT_FROM_EMAIL)
    if not mismatch:
        return []
    sender_domain, login_domain = mismatch
    return [Warning(
        f"DEFAULT_FROM_EMAIL is at {sender_domain} but EMAIL_HOST_USER is at {login_domain}.",
        hint=(
            "Receiving servers often send such mail to spam, and Gmail rewrites the sender. "
            f"Use a From address at {login_domain}, or a transactional email service "
            f"(e.g. Brevo, Mailgun, Amazon SES) with SPF and DKIM set up for {sender_domain}."
        ),
        id='accounts.W001',
    )]
