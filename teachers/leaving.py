"""
A teacher leaving the school, and coming back.

Private schools lose and regain teachers often. Leaving does everything at
once, so nothing is forgotten: their login stops working, each class they
were class teacher of and each subject they taught goes to the teacher the
admin chose (or to nobody yet), and they're marked as left on their last
day. Nothing is deleted: who taught what, their marks and remarks, and past
report cards stay, because changes go through academics.teacher_history,
which keeps the dated records report cards read.
"""
import logging
from dataclasses import dataclass

from django.db import transaction

from academics.models import Class, ClassSubject
from academics.teacher_history import set_class_teacher

from .models import Teacher, TeacherInvitation

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Duty:
    """Something a teacher does that someone else takes over: a class's register or a subject."""
    key: str             # form field name for who takes it over
    label: str           # "Class teacher of B1", "B1 Mathematics"
    class_obj: Class
    class_subject: ClassSubject = None


def current_duties(teacher):
    """What ``teacher`` does now in active classes: class teacher first, then subjects."""
    duties = [
        Duty(key=f'class_{c.pk}', label=f'Class teacher of {c.name}', class_obj=c)
        for c in Class.objects.filter(class_teacher=teacher, is_active=True).order_by('level_type', 'level_number', 'name')
    ]
    duties += [
        Duty(key=f'subject_{cs.pk}', label=f'{cs.class_assigned.name} {cs.subject.name}',
             class_obj=cs.class_assigned, class_subject=cs)
        for cs in ClassSubject.objects.filter(teacher=teacher, class_assigned__is_active=True)
        .select_related('class_assigned', 'subject')
        .order_by('class_assigned__level_type', 'class_assigned__level_number', 'class_assigned__name', 'subject__name')
    ]
    return duties


def other_teachers(teacher):
    """Teachers still at the school who could take over from ``teacher``."""
    return Teacher.objects.filter(status=Teacher.Status.ACTIVE).exclude(pk=teacher.pk).order_by('first_name', 'last_name')


@transaction.atomic
def record_leaving(teacher, last_day, takers, *, by=None):
    """
    ``teacher`` has left on ``last_day``. ``takers`` maps each duty key to the
    Teacher taking it over, or None for nobody yet (a missing key is nobody).
    Returns how many duties were handed to someone.
    """
    handed = 0
    for duty in current_duties(teacher):
        taker = takers.get(duty.key)
        if duty.class_subject is None:
            set_class_teacher(duty.class_obj, taker, by=by)
        else:
            duty.class_subject.teacher = taker
            duty.class_subject.save()  # records the change in the subject's history
        handed += taker is not None

    teacher.status = Teacher.Status.INACTIVE
    teacher.left_on = last_day
    teacher.save(update_fields=['status', 'left_on', 'updated_at'])
    if teacher.user_id:
        teacher.user.is_active = False
        teacher.user.save(update_fields=['is_active'])
    # A pending invite would let them make a new login
    teacher.invitations.filter(status=TeacherInvitation.Status.PENDING).update(
        status=TeacherInvitation.Status.CANCELLED,
    )
    logger.info('Teacher %s left on %s (by %s); %d duties handed over',
                teacher.pk, last_day, getattr(by, 'pk', None), handed)
    return handed


@transaction.atomic
def record_return(teacher, *, by=None):
    """``teacher`` has come back: active again, and their login works again (with the same password)."""
    teacher.status = Teacher.Status.ACTIVE
    teacher.left_on = None
    teacher.save(update_fields=['status', 'left_on', 'updated_at'])
    if teacher.user_id:
        teacher.user.is_active = True
        teacher.user.save(update_fields=['is_active'])
    logger.info('Teacher %s came back (by %s)', teacher.pk, getattr(by, 'pk', None))
