"""
Out-of-date report cards: what changed a class's grades since they were
last calculated (ClassTermCalculation).

Saving a score recalculates that subject's total straight away, but a
student's average, positions and aggregate only change on "Calculate", so a
report card printed after late changes can disagree with itself. Every
change that affects totals marks the class; calculating clears it, and the
report card pages warn while it's set.
"""
from django.db.models import Q
from django.utils import timezone

from .models import ClassTermCalculation


def mark_changed(class_ids, term):
    """Scores of ``class_ids`` for ``term`` changed (a score, an import...)."""
    now = timezone.now()
    for class_id in set(class_ids):
        ClassTermCalculation.objects.update_or_create(
            class_assigned_id=class_id, term=term, defaults={'changed_at': now},
        )


def mark_subject_changed(subject, term):
    """A test of ``subject`` for ``term`` changed: every class taking it."""
    from academics.models import ClassSubject

    mark_changed(ClassSubject.objects.filter(subject=subject).values_list('class_assigned_id', flat=True), term)


def mark_all_changed():
    """
    Assessment categories or grade scales changed: every class's grades for
    every term not yet locked would come out differently.
    """
    from academics.models import Class
    from core.models import Term

    now = timezone.now()
    ClassTermCalculation.objects.filter(term__grades_locked=False).update(changed_at=now)
    current = Term.get_current()
    if current and not current.grades_locked:
        mark_changed(Class.objects.filter(is_active=True).values_list('pk', flat=True), current)


def mark_calculated(class_obj, term):
    ClassTermCalculation.objects.update_or_create(
        class_assigned=class_obj, term=term, defaults={'calculated_at': timezone.now()},
    )


def needs_recalculation(class_obj, term):
    """
    True when ``class_obj``'s report cards for ``term`` exist but are out of
    date. (Never calculated with no reports yet isn't "out of date".)
    """
    from .models import TermReport

    status = ClassTermCalculation.objects.filter(class_assigned=class_obj, term=term).first()
    if status is None or not status.is_stale:
        return False
    if status.calculated_at is not None:
        return True
    # Never calculated here, e.g. data from before this check existed:
    # out of date only if there are report cards to be out of date.
    return TermReport.objects.filter(term=term, student__enrollments__class_assigned=class_obj).exists()
