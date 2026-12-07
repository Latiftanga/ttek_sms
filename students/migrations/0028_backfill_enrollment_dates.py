"""
Fill in the dated fields of every existing enrollment (release A of
docs/plans/enrollment-dates.md). Runs once per school schema.

- entry: promoted/repeated records start on their year's first day; others
  on the admission date, kept within the year.
- exit: promoted/repeated records end the day their follow-on record starts
  (or the day after their year ends if it's gone); graduated ones the day
  after the year ends.
- Records left open for students already marked Withdrawn, Transferred or
  Graduated (they were never closed: the bug this fixes) are closed. The
  real leaving date wasn't recorded, so it's estimated from when the student
  was last changed and noted in the remarks.
"""
from datetime import timedelta

from django.db import migrations

ESTIMATED_NOTE = 'Exit date estimated when dated class records were introduced.'

EXIT_FOR_STATUS = {
    'promoted': 'promoted',
    'repeated': 'repeated',
    'graduated': 'graduated',
    'transferred': 'transferred_out',
    'withdrawn': 'withdrawn',
}
# A student who has left, by their student status: (exit type, enrollment status).
LEFT_SCHOOL = {
    'withdrawn': ('withdrawn', 'withdrawn'),
    'transferred': ('transferred_out', 'transferred'),
    'graduated': ('graduated', 'graduated'),
}


def backfill(apps, schema_editor):
    Enrollment = apps.get_model('students', 'Enrollment')
    records = list(
        Enrollment.objects.select_related('academic_year', 'student', 'promoted_from')
    )
    successor_start = {
        e.promoted_from_id: e.academic_year.start_date for e in records if e.promoted_from_id
    }

    for e in records:
        year = e.academic_year
        day_after_year = year.end_date + timedelta(days=1)

        if e.promoted_from_id:
            e.entry_type = 'repeated' if e.promoted_from.status == 'repeated' else 'promoted'
            e.entry_date = year.start_date
        else:
            e.entry_type = 'new_admission'
            e.entry_date = min(max(e.student.admission_date, year.start_date), year.end_date)

        if e.status in ('promoted', 'repeated'):
            e.exit_type = EXIT_FOR_STATUS[e.status]
            e.exit_date = successor_start.get(e.pk, day_after_year)
        elif e.status != 'active':
            e.exit_type = EXIT_FOR_STATUS[e.status]
            e.exit_date = day_after_year
        elif e.student.status in LEFT_SCHOOL:
            e.exit_type, e.status = LEFT_SCHOOL[e.student.status]
            last_changed = e.student.updated_at.date()
            e.exit_date = last_changed if last_changed <= day_after_year else day_after_year
            e.remarks = f'{e.remarks}\n{ESTIMATED_NOTE}'.strip()
        else:
            e.exit_type = None
            e.exit_date = None

        if e.exit_date is not None and e.exit_date <= e.entry_date:
            e.exit_date = e.entry_date + timedelta(days=1)

    Enrollment.objects.bulk_update(
        records,
        ['entry_type', 'entry_date', 'exit_type', 'exit_date', 'status', 'remarks'],
        batch_size=500,
    )


class Migration(migrations.Migration):

    dependencies = [
        ('students', '0027_enrollment_dates'),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
