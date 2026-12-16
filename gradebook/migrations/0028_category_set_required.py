"""Every category is in a set (0027 put them all in "All classes"); names are unique within a set."""
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("gradebook", "0027_categories_into_default_set"),
    ]

    operations = [
        migrations.AlterField(
            model_name='assessmentcategory',
            name='category_set',
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT, related_name='categories',
                to='gradebook.assessmentcategoryset'),
        ),
        migrations.AlterUniqueTogether(
            name='assessmentcategory',
            unique_together=set(),
        ),
        migrations.AddConstraint(
            model_name='assessmentcategory',
            constraint=models.UniqueConstraint(fields=('category_set', 'name'), name='unique_category_name_in_set'),
        ),
    ]
