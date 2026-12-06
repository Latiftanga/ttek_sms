"""
Account signal handlers, connected in AccountsConfig.ready().

Keep User.phone in step with the teacher and guardian profiles.

The profile's phone_number is what admins edit; User.phone is the
normalised copy used for signing in. Syncing on profile save covers every
path that links or edits a profile (account creation, invitation
acceptance, bulk import, profile edits) without each one remembering to.

Also binds each new session to the school it signed in at (see
accounts.isolation).
"""
import logging

from django.contrib.auth.signals import user_logged_in
from django.db import IntegrityError, transaction
from django.db.models.signals import post_save

from .isolation import bind_session_to_school
from .models import User
from .phone import normalize_login_phone

logger = logging.getLogger(__name__)


def sync_login_phone(user_id, raw_phone):
    """
    Set the user's sign-in phone from a profile phone number.

    A number can only sign in to one account. If another user already has
    it, this user gets no phone login (rather than taking it over) and a
    warning is logged so the duplicate can be fixed in the profiles.
    """
    phone = normalize_login_phone(raw_phone)
    if phone and User.objects.filter(phone=phone).exclude(pk=user_id).exists():
        logger.warning(
            "Phone %s***%s is already the login for another account; "
            "user %s will sign in without it.", phone[:4], phone[-2:], user_id,
        )
        phone = None
    try:
        with transaction.atomic():
            User.objects.filter(pk=user_id).exclude(phone=phone).update(phone=phone)
    except IntegrityError:
        # Another request claimed the number between the check and the update.
        logger.warning("Lost race for login phone; user %s left without one.", user_id)


def _sync_from_profile(sender, instance, **kwargs):
    if instance.user_id:
        sync_login_phone(instance.user_id, instance.phone_number)


def connect():
    user_logged_in.connect(bind_session_to_school, dispatch_uid='accounts.bind_session_to_school')
    for sender in ('teachers.Teacher', 'students.Guardian'):
        post_save.connect(
            _sync_from_profile, sender=sender,
            dispatch_uid=f'accounts.sync_login_phone.{sender}',
        )
