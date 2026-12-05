"""
Give existing teacher and guardian accounts their phone number as a login.

From now on accounts.signals keeps User.phone in sync whenever a profile is
saved; this fills it in for accounts that existed before.

A number shared by more than one account is skipped for all of them, so
nobody can sign in to someone else's account by phone. Those users still
sign in by email, and an admin can fix the duplicate in the profiles.
"""
import logging
from collections import defaultdict

from django.db import migrations
from django_tenants.utils import get_public_schema_name

from accounts.phone import normalize_login_phone

logger = logging.getLogger(__name__)


def backfill_user_phone(apps, schema_editor):
    if schema_editor.connection.schema_name == get_public_schema_name():
        return  # Profiles only exist in school schemas.

    User = apps.get_model('accounts', 'User')
    profile_models = [apps.get_model('teachers', 'Teacher'), apps.get_model('students', 'Guardian')]

    users_by_phone = defaultdict(set)
    for model in profile_models:
        rows = model.objects.filter(user__isnull=False).values_list('user_id', 'phone_number')
        for user_id, raw_phone in rows:
            phone = normalize_login_phone(raw_phone)
            if phone:
                users_by_phone[phone].add(user_id)

    phones_by_user = defaultdict(set)
    shared = 0
    for phone, user_ids in users_by_phone.items():
        if len(user_ids) == 1:
            phones_by_user[user_ids.pop()].add(phone)
        else:
            shared += 1

    for user_id, phones in phones_by_user.items():
        # A user with different numbers on their teacher and guardian
        # profiles is ambiguous too; leave them for the next profile save.
        if len(phones) == 1:
            User.objects.filter(pk=user_id, phone__isnull=True).update(phone=phones.pop())

    if shared:
        logger.warning(
            "Schema %s: %d phone number(s) belong to more than one account and "
            "were not set as a login.", schema_editor.connection.schema_name, shared,
        )


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0004_user_phone_user_accounts_user_email_ci_unique'),
        ('teachers', '0010_remove_redundant_db_index_on_token'),
        ('students', '0026_guardian_religion_student_blood_group_and_more'),
    ]

    operations = [
        migrations.RunPython(backfill_user_phone, migrations.RunPython.noop),
    ]
