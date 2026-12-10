"""
Who was in a class on a date, or during a stretch of dates - from the
dated class records (Enrollment), not ``Student.current_class``.

``current_class`` jumps to next year's class the moment a student is
promoted, while the school is still in the current year. Lists built from it
mixed the two years between promotion and the year switch: a promoted
student vanished from the old class's attendance and was billed at the new
class's fees. Records keep them in the old class until next year's first
day, and newcomers admitted for next year out until it starts.
"""
from django.db.models import Q
from django.utils import timezone

from students.models import Enrollment, Student


def _covering(start, end):
    """
    Records overlapping ``start``..``end`` (inclusive dates). A record with
    no start date (none should be left after the backfill) counts as having
    always been there, rather than dropping the student from every list.
    """
    return Enrollment.objects.filter(Q(entry_date__isnull=True) | Q(entry_date__lte=end)).filter(
        Q(exit_date__isnull=True) | Q(exit_date__gt=start)
    )


def _placed(records):
    """
    ``records`` without those of students taken out of a class and not put
    in another yet: their record stays open (promotion flags them as needing
    a class), but they shouldn't be on that class's registers, mark sheets
    or report cards. Like a change of class, which moves the whole year's
    record, being taken out counts as never having been in it. Leavers'
    records are closed, so they stay on the lists for the days they were there.
    """
    return records.exclude(Q(exit_date__isnull=True) & Q(student__current_class__isnull=True))


def _without_records():
    """Students with no class records at all (data from before records)."""
    return Student.objects.filter(enrollments__isnull=True)


def students_in_class(class_obj, on=None, *, until=None, classes=None):
    """
    Students in ``class_obj`` (or any of ``classes``) on the date ``on``
    (default today), or at any point from ``on`` to ``until``. Callers add
    their own status filter, e.g. ``.filter(status='active')``.
    """
    start = on or timezone.localdate()
    end = until or start
    if classes is None:
        classes = [class_obj]
    records = _placed(_covering(start, end).filter(class_assigned__in=classes))
    legacy = _without_records().filter(current_class__in=classes)
    return Student.objects.filter(Q(pk__in=records.values('student_id')) | Q(pk__in=legacy.values('pk')))


def class_counts(classes, on=None, *, status='active'):
    """{class id: number of students (with ``status``) in it on ``on``}."""
    from collections import Counter

    start = on or timezone.localdate()
    counts = Counter(
        _placed(_covering(start, start))
        .filter(class_assigned__in=classes, student__status=status)
        .values_list('class_assigned_id', flat=True)
    )
    counts.update(
        _without_records()
        .filter(current_class__in=classes, status=status)
        .values_list('current_class_id', flat=True)
    )
    return dict(counts)


def class_during(student, start, end=None):
    """
    The class ``student`` was in during ``start``..``end`` (the latest
    record overlapping it, e.g. the term being billed), else their class
    today.
    """
    record = (
        _covering(start, end or start).filter(student=student)
        .select_related('class_assigned').order_by('-entry_date').first()
    )
    return record.class_assigned if record else student.current_class


def members_during(class_ids, start, end):
    """{class id: set of student ids} in each class at any point from ``start`` to ``end``."""
    members = {class_id: set() for class_id in class_ids}
    for class_id, student_id in (
        _placed(_covering(start, end)).filter(class_assigned_id__in=class_ids)
        .values_list('class_assigned_id', 'student_id')
    ):
        members[class_id].add(student_id)
    for class_id, student_id in (
        _without_records().filter(current_class_id__in=class_ids).values_list('current_class_id', 'pk')
    ):
        members[class_id].add(student_id)
    return members
