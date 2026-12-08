"""
Start the teacher history: each class's current class teacher, and each
subject's current teacher, becomes their record for the current year from
the year's first day (the real start dates were never recorded). Earlier
years have no records. Runs once per school schema.
"""
from django.db import migrations


def record_current(apps, schema_editor):
    AcademicYear = apps.get_model('core', 'AcademicYear')
    Class = apps.get_model('academics', 'Class')
    ClassSubject = apps.get_model('academics', 'ClassSubject')
    ClassTeacherAssignment = apps.get_model('academics', 'ClassTeacherAssignment')
    SubjectTeacherAssignment = apps.get_model('academics', 'SubjectTeacherAssignment')

    year = AcademicYear.objects.filter(is_current=True).first()
    if year is None:
        return
    ClassTeacherAssignment.objects.bulk_create([
        ClassTeacherAssignment(
            class_assigned_id=cls.pk, teacher_id=cls.class_teacher_id,
            academic_year=year, start_date=year.start_date,
        )
        for cls in Class.objects.filter(class_teacher__isnull=False)
    ])
    SubjectTeacherAssignment.objects.bulk_create([
        SubjectTeacherAssignment(
            class_assigned_id=cs.class_assigned_id, subject_id=cs.subject_id,
            teacher_id=cs.teacher_id, academic_year=year, start_date=year.start_date,
        )
        for cs in ClassSubject.objects.filter(teacher__isnull=False)
    ], batch_size=500)


class Migration(migrations.Migration):

    dependencies = [
        ('academics', '0025_teacher_history'),
    ]

    operations = [
        migrations.RunPython(record_current, migrations.RunPython.noop),
    ]
