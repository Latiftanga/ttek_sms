"""
Teachers over time: who was class teacher of a class, and who taught each
subject in it, as dated records (ClassTeacherAssignment,
SubjectTeacherAssignment).

Each record runs from ``start_date`` up to, not including, ``end_date``
(empty while current). A change ends the old record and starts a new one the
same day, so both stay in the history; a second change on the same day
corrects the first instead of leaving a one-day record. When a new academic
year becomes current, everyone carries over into it.

The current teacher also stays where the rest of the app reads it
(``Class.class_teacher``, ``ClassSubject.teacher``).
"""
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from academics.models import Class, ClassTeacherAssignment, SubjectTeacherAssignment


def _start_day(year, today=None):
    """Today, kept within ``year`` (e.g. a year made current before it starts)."""
    today = today or timezone.localdate()
    return min(max(today, year.start_date), year.end_date)


def _record(model, where, teacher_id, *, by=None, today=None):
    """
    Make ``teacher_id`` (None for nobody) the current teacher in ``model``'s
    history for the class (and subject) in ``where``, from today.
    """
    from core.models import AcademicYear

    year = AcademicYear.get_current()
    current = model.objects.select_for_update().filter(end_date__isnull=True, **where).first()
    if current is not None and current.teacher_id == teacher_id:
        return
    start = _start_day(year, today) if year else None

    if current is not None and start is not None and current.start_date >= start:
        # Changed again the day it was set: a correction.
        if teacher_id is None:
            current.delete()
        else:
            current.teacher_id = teacher_id
            current.assigned_by = by
            current.save(update_fields=['teacher', 'assigned_by', 'updated_at'])
        return

    if current is not None:
        current.end_date = start or _start_day(current.academic_year, today)
        current.save(update_fields=['end_date', 'updated_at'])
    if teacher_id is not None and year is not None:
        model.objects.create(
            teacher_id=teacher_id, academic_year=year, start_date=start, assigned_by=by, **where,
        )


@transaction.atomic
def set_class_teacher(class_obj, teacher, *, by=None, today=None):
    """Make ``teacher`` (or nobody) the class teacher of ``class_obj`` from today."""
    _record(
        ClassTeacherAssignment, {'class_assigned_id': class_obj.pk},
        teacher.pk if teacher else None, by=by, today=today,
    )
    Class.objects.filter(pk=class_obj.pk).update(class_teacher=teacher)
    class_obj.class_teacher = teacher


@transaction.atomic
def record_subject_teacher(class_subject, *, by=None, today=None):
    """
    Record ``class_subject.teacher`` (or nobody) as teaching that subject in
    that class from today. Called by ClassSubject.save() and when the
    subject is removed from the class, so every way of setting a subject
    teacher is covered.
    """
    _record(
        SubjectTeacherAssignment,
        {'class_assigned_id': class_subject.class_assigned_id, 'subject_id': class_subject.subject_id},
        class_subject.teacher_id, by=by, today=today,
    )


@transaction.atomic
def carry_into_year(year):
    """
    When ``year`` becomes the current year, class and subject teachers carry
    over: their record for the earlier year ends the day ``year`` starts and
    a new one starts that day. Admins change teachers for the new year as
    usual. Inactive classes just close. Switching back to an earlier year
    changes nothing (their records already belong to a later year).
    """
    for model, keys in (
        (ClassTeacherAssignment, ('class_assigned_id',)),
        (SubjectTeacherAssignment, ('class_assigned_id', 'subject_id')),
    ):
        earlier = model.objects.select_for_update().filter(
            end_date__isnull=True, academic_year__start_date__lt=year.start_date,
        ).select_related('class_assigned')
        for record in earlier:
            # Started within its own (earlier) year, so before year.start_date.
            record.end_date = year.start_date
            record.save(update_fields=['end_date', 'updated_at'])
            if record.class_assigned.is_active:
                model.objects.create(
                    teacher_id=record.teacher_id, academic_year=year, start_date=year.start_date,
                    **{key: getattr(record, key) for key in keys},
                )


def _teacher_at_term_end(records, term):
    """The teacher in ``records`` at the end of ``term``, or the last one that term."""
    in_term = records.filter(
        academic_year_id=term.academic_year_id, start_date__lte=term.end_date,
    ).select_related('teacher').order_by('-start_date')
    covering = in_term.filter(Q(end_date__isnull=True) | Q(end_date__gt=term.end_date)).first()
    covering = covering or in_term.first()
    return covering.teacher if covering else None


def teacher_for_term(class_obj, term):
    """Who was class teacher of ``class_obj`` at the end of ``term`` (what its report cards print)."""
    return _teacher_at_term_end(ClassTeacherAssignment.objects.filter(class_assigned=class_obj), term)


def subject_teacher_for_term(class_obj, subject, term):
    """Who taught ``subject`` in ``class_obj`` at the end of ``term``."""
    return _teacher_at_term_end(
        SubjectTeacherAssignment.objects.filter(class_assigned=class_obj, subject=subject), term,
    )
