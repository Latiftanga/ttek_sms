"""Every category goes in the default set, "All classes" (see 0026)."""
from django.db import migrations


def put_categories_in_default_set(apps, schema_editor):
    CategorySet = apps.get_model('gradebook', 'AssessmentCategorySet')
    Category = apps.get_model('gradebook', 'AssessmentCategory')
    if not Category.objects.exists():
        return  # a new school gets its default set when it adds categories
    default, _ = CategorySet.objects.get_or_create(name='All classes', defaults={'is_default': True})
    Category.objects.filter(category_set__isnull=True).update(category_set=default)


def remove_sets(apps, schema_editor):
    # Back to one school-wide list: only possible while names are unique school-wide
    Category = apps.get_model('gradebook', 'AssessmentCategory')
    Category.objects.update(category_set=None)
    apps.get_model('gradebook', 'AssessmentCategorySet').objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ("gradebook", "0026_category_sets"),
    ]

    operations = [
        migrations.RunPython(put_categories_in_default_set, remove_sets),
    ]
