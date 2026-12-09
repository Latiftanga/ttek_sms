"""
Report card marks layout. New schools get Class Score + Exam; schools that
already exist keep a column per category, as their report cards showed until
now (first-term report cards may be half sent when this is deployed). They can
switch under Gradebook settings, Report Card.
"""
from django.db import migrations, models


def keep_existing_layout(apps, schema_editor):
    SchoolSettings = apps.get_model('core', 'SchoolSettings')
    SchoolSettings.objects.update(rc_score_layout='per_category')


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0030_term_catch_up"),
    ]

    operations = [
        migrations.AddField(
            model_name="schoolsettings",
            name="rc_score_layout",
            field=models.CharField(
                choices=[
                    ("class_exam", "Class Score + Exam"),
                    ("per_category", "A column per category"),
                ],
                default="class_exam",
                help_text="Marks on report cards and results pages: formative categories added up as Class Score and summative as Exam, or a column for each category",
                max_length=20,
            ),
        ),
        migrations.RunPython(keep_existing_layout, migrations.RunPython.noop),
    ]
