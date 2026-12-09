"""
Every assessment category is formative (CLASS_SCORE) or summative (EXAM);
OTHER goes.

- Categories set to OTHER get a type from their name: summative for an
  end-of-term exam (exam, final, terminal, termly, end of term), formative
  for the rest, including mid-term and mid-semester exams.
- Saved grade breakdowns (SubjectTermGrade.category_scores) whose entries
  say OTHER, or don't give a type, take the category's type, and the
  grade's class_score / exam_score are filled in from the breakdown. Only
  saved numbers are used: no grade is recalculated and total_score doesn't
  change.
"""
from decimal import Decimal

from django.db import migrations, models

FORMATIVE, SUMMATIVE = 'CLASS_SCORE', 'EXAM'


SUMMATIVE_HINTS = ('end of term', 'end-of-term', 'end of semester', 'final', 'terminal', 'termly')


def guess(name, short_name=''):
    """End-of-term exams are summative; mid-term / mid-semester exams and the rest formative."""
    text = f'{name} {short_name}'.lower()
    if 'mid' in text:
        return FORMATIVE
    if 'exam' in text or any(hint in text for hint in SUMMATIVE_HINTS):
        return SUMMATIVE
    return FORMATIVE


def forwards(apps, schema_editor):
    AssessmentCategory = apps.get_model('gradebook', 'AssessmentCategory')
    SubjectTermGrade = apps.get_model('gradebook', 'SubjectTermGrade')

    for category in AssessmentCategory.objects.exclude(category_type__in=[FORMATIVE, SUMMATIVE]):
        category.category_type = guess(category.name, category.short_name)
        category.save(update_fields=['category_type'])
    type_of = {str(pk): kind for pk, kind in AssessmentCategory.objects.values_list('pk', 'category_type')}

    changed = []
    for grade in SubjectTermGrade.objects.exclude(category_scores={}).only(
            'pk', 'category_scores', 'class_score', 'exam_score').iterator(chunk_size=2000):
        data = grade.category_scores
        if not isinstance(data, dict) or not all(
                isinstance(entry, dict) and 'score' in entry for entry in data.values()):
            continue  # an old format; report cards work these out from the scores
        retyped = False
        for key, entry in data.items():
            if entry.get('category_type') not in (FORMATIVE, SUMMATIVE):
                entry['category_type'] = type_of.get(key) or guess(entry.get('name', ''), entry.get('short_name', ''))
                retyped = True
        if not retyped:
            continue
        sums = {FORMATIVE: Decimal('0'), SUMMATIVE: Decimal('0')}
        for entry in data.values():
            if entry.get('score') is not None:
                sums[entry['category_type']] += Decimal(str(entry['score']))
        grade.category_scores = data
        grade.class_score = round(sums[FORMATIVE], 2)
        grade.exam_score = round(sums[SUMMATIVE], 2)
        changed.append(grade)
        if len(changed) >= 1000:
            SubjectTermGrade.objects.bulk_update(changed, ['category_scores', 'class_score', 'exam_score'])
            changed = []
    if changed:
        SubjectTermGrade.objects.bulk_update(changed, ['category_scores', 'class_score', 'exam_score'])


class Migration(migrations.Migration):

    dependencies = [
        ("gradebook", "0024_category_tests_default_unlimited"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="assessmentcategory",
            name="category_type",
            field=models.CharField(
                choices=[
                    ("CLASS_SCORE", "Formative (class work / CA)"),
                    ("EXAM", "Summative (end-of-term exam)"),
                ],
                help_text="Formative counts in the Class Score, summative in the Exam score",
                max_length=15,
            ),
        ),
    ]
