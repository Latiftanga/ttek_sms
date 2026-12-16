"""
Who was in a class on a date, or during a stretch of dates - from the
dated class records (Enrollment), not ``Student.current_class``.

``current_class`` jumps to next year's class the moment a student is
promoted, while the school is still in the current year. Lists built from it
mixed the two years between promotion and the year switch: a promoted
student vanished from the old class's attendance and was billed at the new
class's fees. Records keep them in the old class until next year's first
day, and newcomers admitted for next year out until it starts.

This is the one place that decides who is in a class: the attendance
register asks for a day, the gradebook for a term, and both read the same
records, so anyone on the register during a term is in that term's gradebook
and the other way round. Lists don't filter on ``Student.status``: a student
who leaves keeps the record of the days they were there (it's closed on
their last day, not removed), so they stay on that term's gradebook and on
the register up to their last day, and are on neither from the next term.
"""
from django.db.models import Q
from django.utils import timezone

from students.models import IN_SCHOOL_STATUSES, Enrollment, Student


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
    """
    Students still at the school with no class records at all (data from
    before records): placed by ``current_class``. With no dates to go by, a
    leaver among them can't be placed in any term, so they're left out.
    """
    return Student.objects.filter(enrollments__isnull=True, status__in=IN_SCHOOL_STATUSES)


def students_in_class(class_obj, on=None, *, until=None, classes=None):
    """
    Students in ``class_obj`` (or any of ``classes``) on the date ``on``
    (default today), or at any point from ``on`` to ``until``. Leavers are
    in it for the days up to their last day; no status filter is needed.
    """
    start = on or timezone.localdate()
    end = until or start
    if classes is None:
        classes = [class_obj]
    records = _placed(_covering(start, end).filter(class_assigned__in=classes))
    legacy = _without_records().filter(current_class__in=classes)
    return Student.objects.filter(Q(pk__in=records.values('student_id')) | Q(pk__in=legacy.values('pk')))


def starting_later(class_obj, after=None):
    """
    Records of students placed in ``class_obj`` who aren't on its list yet:
    their record starts after ``after`` (default today) - a future admission
    date, or a place in next year's class. Soonest first. Students already
    on the list (e.g. repeating the class next year) aren't repeated here.
    """
    day = after or timezone.localdate()
    return list(
        _placed(Enrollment.objects.filter(class_assigned=class_obj, entry_date__gt=day, exit_date__isnull=True))
        .exclude(student__in=students_in_class(class_obj, day))
        .select_related('student', 'academic_year')
        .order_by('entry_date', 'student__first_name', 'student__last_name')
    )


def students_in_term(class_obj, term):
    """Students in ``class_obj`` at any point during ``term``: its gradebook list."""
    return students_in_class(class_obj, term.start_date, until=term.end_date)


def left_during(class_obj, term):
    """
    {student id: last day at school} for students who left the school (moved
    to another school, withdrawn, stopped coming) part-way through ``term``,
    from ``class_obj``: their record there ended inside the term. Left on
    or after the term's last day: they finished it, and aren't here.
    """
    from datetime import timedelta

    from students.enrollment import LEFT_SCHOOL_EXITS

    return {
        student_id: exit_date - timedelta(days=1)  # records end the day after their last day
        for student_id, exit_date in Enrollment.objects.filter(
            class_assigned=class_obj, exit_type__in=LEFT_SCHOOL_EXITS,
            exit_date__gt=term.start_date, exit_date__lte=term.end_date,
        ).values_list('student_id', 'exit_date')
    }


def last_days(student_ids, term):
    """{student id: last day at school} for those of ``student_ids`` who left during ``term`` (any class)."""
    from datetime import timedelta

    from students.enrollment import LEFT_SCHOOL_EXITS

    return {
        student_id: exit_date - timedelta(days=1)
        for student_id, exit_date in Enrollment.objects.filter(
            student_id__in=student_ids, exit_type__in=LEFT_SCHOOL_EXITS,
            exit_date__gt=term.start_date, exit_date__lte=term.end_date,
        ).values_list('student_id', 'exit_date')
    }


def class_counts(classes, on=None):
    """{class id: number of students in it on ``on`` (default today)}."""
    from collections import Counter

    start = on or timezone.localdate()
    counts = Counter(
        _placed(_covering(start, start))
        .filter(class_assigned__in=classes)
        .values_list('class_assigned_id', flat=True)
    )
    counts.update(
        _without_records()
        .filter(current_class__in=classes)
        .values_list('current_class_id', flat=True)
    )
    return dict(counts)


def class_during(student, start, end=None, *, fallback=True):
    """
    The class ``student`` was in during ``start``..``end`` (the latest
    record overlapping it, e.g. the term being billed), else their class
    today (or None with ``fallback=False``).
    """
    record = (
        _covering(start, end or start).filter(student=student)
        .select_related('class_assigned').order_by('-entry_date').first()
    )
    if record:
        return record.class_assigned
    return student.current_class if fallback else None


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


def subject_takers(class_subject_ids, start, end):
    """
    {ClassSubject id: set of student ids} taking each subject at any point
    from ``start`` to ``end``: in its class then (``members_during``), with
    an active subject enrollment - or any, for those whose class is no
    longer that one, since promotion or a change of class switches theirs
    off. Score entry, imports and the missing-marks checks all use this.
    """
    from academics.models import StudentSubjectEnrollment

    takers = {cs_id: set() for cs_id in class_subject_ids}
    if not class_subject_ids:
        return takers
    rows = list(StudentSubjectEnrollment.objects.filter(class_subject_id__in=class_subject_ids).values(
        'class_subject_id', 'class_subject__class_assigned_id', 'student_id', 'is_active',
    ))
    members = members_during({row['class_subject__class_assigned_id'] for row in rows}, start, end)
    class_now = dict(
        Student.objects.filter(pk__in={row['student_id'] for row in rows}).values_list('pk', 'current_class_id')
    )
    for row in rows:
        class_id, student_id = row['class_subject__class_assigned_id'], row['student_id']
        if student_id not in members[class_id]:
            continue
        if row['is_active'] or class_now.get(student_id) != class_id:
            takers[row['class_subject_id']].add(student_id)
    return takers
