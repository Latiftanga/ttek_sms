import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('academics', '0027_subject_paused_by_promotion'),
        ('gradebook', '0020_class_term_calculation'),
    ]

    operations = [
        # Copies of a shared test (made next) share its name.
        migrations.AlterUniqueTogether(name='assignment', unique_together=set()),
        migrations.AddField(
            model_name='assignment',
            name='class_assigned',
            field=models.ForeignKey(
                help_text='The class that sat it', null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name='assessments', to='academics.class',
            ),
        ),
    ]
