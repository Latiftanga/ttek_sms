from django.db import migrations


class Migration(migrations.Migration):
    """
    btree_gist lets an exclusion constraint compare plain columns (student_id)
    alongside date ranges: enrollments use it so a student can't be in two
    classes at once. Installed once, in public, from this shared app: every
    tenant schema sees it through search_path (tenant, public). Created from a
    tenant app it would land in the first tenant's schema and be invisible to
    the rest. Not dropped on reverse: other schemas may depend on it.
    """

    dependencies = [
        ('schools', '0012_school_colour_validators'),
    ]

    operations = [
        migrations.RunSQL(
            'CREATE EXTENSION IF NOT EXISTS btree_gist SCHEMA public;',
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
