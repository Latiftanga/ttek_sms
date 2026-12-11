"""
Which term the gradebook is working on, who may change it, and who was in a
class during it.

The gradebook normally works on the school's current term. To clear a
backlog, a user can pick an earlier term (remembered for their session, with
a banner on every gradebook page) while the rest of the school carries on in
the current one. Rules:

- Locked terms can't be changed by anyone (an admin unlocks them first).
- The current term: as before.
- Earlier terms: admins may change them; teachers only while an admin has
  opened the term for catch-up (``Term.catch_up_until``, inclusive).

Who was in a class during a term comes from the dated class records
(students.rosters), the same ones the attendance register reads, so last
year's Basic 4 still lists last year's Basic 4 after those students have
moved up, and a student who left during a term stays on that term's lists.
"""
from dataclasses import dataclass

from django.utils import timezone

from core.models import Term
from core.utils import is_school_admin

SESSION_KEY = 'gradebook_term'


def parse_term_id(value):
    """``value`` as a term id (Term keys are UUIDs), or None if it isn't one."""
    import uuid
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None

LOCKED_REASON = 'Grades are locked for this term. An admin can unlock them.'
CLOSED_REASON = 'This term is closed. Ask an admin to open it for catch-up.'


def selectable_terms():
    """The current term and every earlier one, newest first."""
    current = Term.get_current()
    if current is None:
        return Term.objects.none()
    return (
        Term.objects.filter(start_date__lte=current.start_date)
        .select_related('academic_year')
        .order_by('-start_date')
    )


@dataclass(frozen=True)
class TermScope:
    term: Term
    current: Term

    @property
    def is_current(self):
        return self.term.pk == self.current.pk

    @property
    def in_current_year(self):
        return self.term.academic_year_id == self.current.academic_year_id

    @property
    def catch_up_open(self):
        until = self.term.catch_up_until
        return bool(until) and until >= timezone.localdate()

    def change_refusal(self, user):
        """Why ``user`` can't change scores, remarks or reports here, or ''."""
        if self.term.grades_locked:
            return LOCKED_REASON
        if self.is_current or is_school_admin(user) or self.catch_up_open:
            return ''
        return CLOSED_REASON

    def can_change(self, user):
        return not self.change_refusal(user)

    def students(self, class_obj):
        """
        Everyone in ``class_obj`` at any point during this term, from the
        dated class records (students.rosters) - the same records the
        attendance register reads. Includes students promoted, graduated or
        gone since, and anyone who left during the term.
        """
        from students.rosters import students_in_term
        return students_in_term(class_obj, self.term)

    def subject_students(self, class_subject):
        """``students`` of its class taking ``class_subject`` during this term."""
        from students.models import Student
        from students.rosters import subject_takers

        takers = subject_takers([class_subject.pk], self.term.start_date, self.term.end_date)
        return Student.objects.filter(pk__in=takers[class_subject.pk])

    def students_taking_subjects(self, class_obj):
        """
        ``students`` of ``class_obj``, leaving out anyone taking none of its
        subjects when the class uses subject enrollments (SHS electives).
        """
        from academics.models import ClassSubject, StudentSubjectEnrollment
        from students.rosters import subject_takers

        roster = self.students(class_obj)
        if not StudentSubjectEnrollment.objects.filter(class_subject__class_assigned=class_obj).exists():
            return roster
        cs_ids = list(ClassSubject.objects.filter(class_assigned=class_obj).values_list('pk', flat=True))
        taking = set().union(*subject_takers(cs_ids, self.term.start_date, self.term.end_date).values())
        return roster.filter(pk__in=taking)

    def class_of(self, student):
        """The class ``student`` was in during this term, or None."""
        from students.rosters import class_during
        return class_during(
            student, self.term.start_date, self.term.end_date, fallback=self.in_current_year,
        )


def report_class(student, term):
    """
    (class, class teacher) to print on ``student``'s report for ``term``: the
    class they were in that term (their class today if no record says), and
    who was its class teacher at the end of that term. Before class
    teachers were recorded by year, an earlier year has no name (today's
    teacher would be the wrong one).
    """
    from academics.teacher_history import teacher_for_term

    scope = scope_for_term(term) if term is not None else None
    term_class = (scope.class_of(student) if scope else None) or student.current_class
    if term_class is None:
        return None, None
    if term is None:
        return term_class, term_class.class_teacher
    teacher = teacher_for_term(term_class, term)
    if teacher is None and scope is not None and scope.in_current_year:
        teacher = term_class.class_teacher  # set before history was kept
    return term_class, teacher


def scope_for_term(term):
    """The scope of a specific term (e.g. an assessment's), or None without a current term."""
    current = Term.get_current()
    if current is None:
        return None
    return TermScope(term=term, current=current)


def term_scope(request):
    """
    The term this user is working on: the one they picked, if it's still
    selectable, else the current term. None when the school has no current term.
    """
    current = Term.get_current()
    if current is None:
        return None
    picked = request.session.get(SESSION_KEY)
    if picked and picked != str(current.pk):
        term = selectable_terms().filter(pk=picked).first()
        if term is not None:
            return TermScope(term=term, current=current)
        request.session.pop(SESSION_KEY, None)
    return TermScope(term=current, current=current)
