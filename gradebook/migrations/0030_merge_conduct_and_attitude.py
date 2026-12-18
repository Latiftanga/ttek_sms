"""
Report cards show one "Conduct and Attitude" rating instead of two. Each
report's attitude is merged into its conduct (joined with a comma when
they differ, so nothing a teacher entered is lost) and cleared; conduct is
lengthened to fit both.
"""
from django.db import migrations, models


def merge(apps, schema_editor):
    TermReport = apps.get_model('gradebook', 'TermReport')
    for report in TermReport.objects.exclude(attitude_rating='').only('pk', 'conduct_rating', 'attitude_rating'):
        conduct, attitude = report.conduct_rating.strip(), report.attitude_rating.strip()
        if not conduct or conduct.lower() == attitude.lower():
            merged = conduct or attitude
        else:
            merged = f'{conduct}, {attitude}'
        TermReport.objects.filter(pk=report.pk).update(conduct_rating=merged[:200], attitude_rating='')


class Migration(migrations.Migration):

    dependencies = [
        ('gradebook', '0029_termreport_report_card_on_leaving'),
    ]

    operations = [
        migrations.AlterField(
            model_name='termreport',
            name='conduct_rating',
            field=models.CharField(blank=True, help_text='Conduct and attitude (free text)', max_length=200),
        ),
        migrations.AlterField(
            model_name='termreport',
            name='attitude_rating',
            field=models.CharField(blank=True, help_text='No longer used: merged into conduct_rating', max_length=100),
        ),
        migrations.RunPython(merge, migrations.RunPython.noop),
    ]
