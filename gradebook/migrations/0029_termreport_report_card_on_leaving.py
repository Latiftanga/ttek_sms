"""A student who left during a term gets no report card for it unless an admin gives one."""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("gradebook", "0028_category_set_required"),
    ]

    operations = [
        migrations.AddField(
            model_name='termreport',
            name='report_card_on_leaving',
            field=models.BooleanField(
                default=False,
                help_text='Give a report card for this term although the student left during it',
            ),
        ),
    ]
