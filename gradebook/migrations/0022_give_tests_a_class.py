"""
Tests used to be shared by every class taking the subject. Give each one
to a class, splitting shared ones, without losing a mark:

- each class with marks on a test gets its own copy, and its students'
  marks (and their change history) move onto it;
- for the current and coming terms, every class taking the subject also
  gets a copy, so a class that hadn't started marking a shared test (say
  the end-of-term exam) still finds its column;
- for earlier terms, only classes with marks get one (no empty columns
  on old sheets);
- a test with no marks that no class takes is removed - nothing is lost.
"""
import uuid
from collections import defaultdict

from django.db import migrations


def _class_during_term(apps, student_ids, term):
    """{student id: the class they were in during ``term``}."""
    Enrollment = apps.get_model('students', 'Enrollment')
    Student = apps.get_model('students', 'Student')

    best = {}
    for rec in Enrollment.objects.filter(
        student_id__in=student_ids, academic_year_id=term.academic_year_id,
    ).values('student_id', 'class_assigned_id', 'entry_date', 'exit_date'):
        overlaps = (
            (rec['entry_date'] is None or rec['entry_date'] <= term.end_date)
            and (rec['exit_date'] is None or rec['exit_date'] > term.start_date)
        )
        key = (overlaps, rec['entry_date'] or term.start_date)
        current = best.get(rec['student_id'])
        if current is None or key > current[0]:
            best[rec['student_id']] = (key, rec['class_assigned_id'])
    classes = {sid: class_id for sid, (_, class_id) in best.items()}
    missing = set(student_ids) - set(classes)
    if missing:
        for sid, class_id in Student.objects.filter(pk__in=missing).values_list('pk', 'current_class_id'):
            if class_id:
                classes[sid] = class_id
    return classes


def give_tests_a_class(apps, schema_editor):
    Assignment = apps.get_model('gradebook', 'Assignment')
    Score = apps.get_model('gradebook', 'Score')
    ScoreAuditLog = apps.get_model('gradebook', 'ScoreAuditLog')
    ClassSubject = apps.get_model('academics', 'ClassSubject')
    Term = apps.get_model('core', 'Term')

    current = Term.objects.filter(is_current=True).first()
    taking = defaultdict(set)
    for subject_id, class_id in ClassSubject.objects.filter(
        class_assigned__is_active=True,
    ).values_list('subject_id', 'class_assigned_id'):
        taking[subject_id].add(class_id)

    for test in Assignment.objects.filter(class_assigned__isnull=True).select_related('term'):
        term = test.term
        scored = list(Score.objects.filter(assignment=test).values_list('student_id', flat=True))
        logged = set(ScoreAuditLog.objects.filter(assignment=test).values_list('student_id', flat=True))
        class_of = _class_during_term(apps, set(scored) | logged, term)

        marks_by_class = defaultdict(set)
        unplaced = set()
        for sid in scored:
            if class_of.get(sid):
                marks_by_class[class_of[sid]].add(sid)
            else:
                unplaced.add(sid)

        classes = set(marks_by_class)
        upcoming = current is not None and term.start_date >= current.start_date
        if upcoming or (not classes and unplaced):
            classes |= taking[test.subject_id]
        if not classes:
            if unplaced:  # marks whose class can't be found, no class taking the subject
                Class = apps.get_model('academics', 'Class')
                fallback = Class.objects.order_by('-is_active', 'pk').values_list('pk', flat=True).first()
                classes = {fallback}
            else:
                test.delete()
                continue

        # The class with most marks keeps the original; the rest get copies.
        ordered = sorted(classes, key=lambda c: (-len(marks_by_class.get(c, ())), c))
        home = ordered[0]
        marks_by_class[home] |= unplaced
        test.class_assigned_id = home
        test.save(update_fields=['class_assigned'])
        for class_id in ordered[1:]:
            copy = Assignment.objects.create(
                id=uuid.uuid4(), assessment_category_id=test.assessment_category_id,
                subject_id=test.subject_id, term_id=test.term_id, class_assigned_id=class_id,
                name=test.name, points_possible=test.points_possible, date=test.date,
            )
            students = [sid for sid in set(scored) | logged if class_of.get(sid) == class_id]
            Score.objects.filter(assignment=test, student_id__in=students).update(assignment=copy)
            ScoreAuditLog.objects.filter(assignment=test, student_id__in=students).update(assignment=copy)


class Migration(migrations.Migration):

    dependencies = [
        ('gradebook', '0021_assignment_class_assigned'),
        ('students', '0028_backfill_enrollment_dates'),
        ('core', '0030_term_catch_up'),
    ]

    operations = [
        migrations.RunPython(give_tests_a_class, migrations.RunPython.noop),
    ]
