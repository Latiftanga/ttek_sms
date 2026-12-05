"""
Store every email in lowercase.

Sign-in has always lowercased what people type, but accounts created with
capitals (e.g. Kwame.Asante@...) kept them, so those users could never sign
in. This lowercases existing rows ahead of the case-insensitive unique
constraint added in 0004.
"""
from django.db import migrations
from django.db.models import Count
from django.db.models.functions import Lower


def lowercase_emails(apps, schema_editor):
    User = apps.get_model('accounts', 'User')

    clashes = list(
        User.objects.annotate(email_lower=Lower('email'))
        .values('email_lower')
        .annotate(n=Count('id'))
        .filter(n__gt=1)
        .values_list('email_lower', flat=True)
    )
    if clashes:
        schema = getattr(schema_editor.connection, 'schema_name', 'default')
        raise RuntimeError(
            f"Schema '{schema}' has accounts whose emails differ only in "
            f"capitalisation: {', '.join(sorted(clashes))}. These are probably "
            "the same person. Change or remove one of each, then run the "
            "migration again."
        )

    User.objects.exclude(email=Lower('email')).update(email=Lower('email'))


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0002_user_profile_setup_completed'),
    ]

    operations = [
        migrations.RunPython(lowercase_emails, migrations.RunPython.noop),
    ]
