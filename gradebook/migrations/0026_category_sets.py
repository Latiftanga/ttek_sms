"""
Category sets: groups of assessment categories used by some class levels.

Every school gets one default set, "All classes", holding every category it
has (in use or retired), so nothing changes until it makes another set. No
assessment, mark or saved grade is touched.

0027 puts the categories in it, and 0028 makes the set required and names
unique within a set. (Separate migrations: PostgreSQL won't alter a table
in the transaction that just updated its rows.)
"""
import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("gradebook", "0025_category_formative_summative"),
    ]

    operations = [
        migrations.CreateModel(
            name='AssessmentCategorySet',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('name', models.CharField(max_length=100, unique=True)),
                ('is_default', models.BooleanField(
                    default=False, help_text='Used by every class level not given to another set')),
                ('order', models.PositiveSmallIntegerField(default=0)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'db_table': 'assessment_category_set',
                'ordering': ['-is_default', 'order', 'name'],
                'constraints': [models.UniqueConstraint(
                    condition=models.Q(is_default=True), fields=('is_default',), name='one_default_category_set')],
            },
        ),
        migrations.CreateModel(
            name='CategorySetLevel',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('level_type', models.CharField(max_length=20)),
                ('level_number', models.PositiveSmallIntegerField()),
                ('category_set', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, related_name='levels',
                    to='gradebook.assessmentcategoryset')),
            ],
            options={
                'db_table': 'assessment_category_set_level',
                'constraints': [models.UniqueConstraint(
                    fields=('level_type', 'level_number'), name='one_category_set_per_level')],
            },
        ),
        migrations.AddField(
            model_name='assessmentcategory',
            name='category_set',
            field=models.ForeignKey(
                null=True, on_delete=django.db.models.deletion.PROTECT, related_name='categories',
                to='gradebook.assessmentcategoryset'),
        ),
    ]
