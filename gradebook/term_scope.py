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

Who was in a class during a term comes from enrollments for the term's
academic year, so last year's Basic 4 still lists last year's Basic 4 after
those students have moved up.
"""
from dataclasses import dataclass

from django.db.models import Q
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
        Everyone who was in ``class_obj`` during this term: for this year,
        students in it now plus those already promoted, repeated or graduated
        out of it; for an earlier year, everyone enrolled in it that year.
        """
        from students.models import Enrollment, Student

        in_class_that_year = Q(
            enrollments__academic_year_id=self.term.academic_year_id,
            enrollments__class_assigned=class_obj,
        )
        if not self.in_current_year:
            return Student.objects.filter(in_class_that_year).distinct()
        processed = (
            Enrollment.Status.PROMOTED, Enrollment.Status.REPEATED, Enrollment.Status.GRADUATED,
        )
        moved_on = in_class_that_year & Q(enrollments__status__in=processed)
        # Promoted (or repeated) into this class from another this year:
        # their term was spent in that class, so they count there, not here
        # (or recalculating this class would rewrite their report cards).
        arrived = Enrollment.objects.filter(
            academic_year_id=self.term.academic_year_id, status__in=processed,
        ).exclude(class_assigned=class_obj).values('student_id')
        # Admitted for next year (placed in a class whose promotion had
        # started): no record this year, so they weren't here this term.
        this_year = Enrollment.objects.filter(
            academic_year_id=self.term.academic_year_id,
        ).values('student_id')
        joining_later = Enrollment.objects.filter(
            academic_year__start_date__gt=self.term.academic_year.start_date,
        ).exclude(student_id__in=this_year).values('student_id')
        in_class_now = (
            Q(current_class=class_obj, status=Student.Status.ACTIVE)
            & ~Q(pk__in=arrived) & ~Q(pk__in=joining_later)
        )
        return Student.objects.filter(in_class_now | moved_on).distinct()

    def subject_students(self, class_subject):
        """
        ``students`` taking ``class_subject``. Students still in the class
        need an active subject enrollment; for those who have moved on,
        promotion switched theirs off, so any enrollment counts.
        """
        from academics.models import StudentSubjectEnrollment

        taking = StudentSubjectEnrollment.objects.filter(class_subject=class_subject)
        active = taking.filter(is_active=True).values('student_id')
        ever = taking.values('student_id')
        roster = self.students(class_subject.class_assigned)
        if not self.in_current_year:
            return roster.filter(pk__in=ever)
        return roster.filter(
            Q(pk__in=active) | (~Q(current_class=class_subject.class_assigned) & Q(pk__in=ever))
        )

    def students_taking_subjects(self, class_obj):
        """
        ``students`` of ``class_obj``, leaving out anyone taking none of its
        subjects when the class uses subject enrollments (SHS electives).
        """
        from academics.models import StudentSubjectEnrollment

        taking = StudentSubjectEnrollment.objects.filter(class_subject__class_assigned=class_obj)
        roster = self.students(class_obj)
        if not taking.exists():
            return roster
        active = taking.filter(is_active=True).values('student_id')
        ever = taking.values('student_id')
        if not self.in_current_year:
            return roster.filter(pk__in=ever)
        return roster.filter(Q(pk__in=active) | (~Q(current_class=class_obj) & Q(pk__in=ever)))

    def class_of(self, student):
        """The class ``student`` was in during this term, or None."""
        from students.models import Enrollment

        if self.in_current_year and student.current_class_id:
            enrolled_elsewhere = Enrollment.objects.filter(
                student=student, academic_year_id=self.term.academic_year_id,
            ).exclude(status=Enrollment.Status.ACTIVE).select_related('class_assigned').first()
            # Promoted/repeated this year: their term was spent in the old class.
            return enrolled_elsewhere.class_assigned if enrolled_elsewhere else student.current_class
        enrollment = Enrollment.objects.filter(
            student=student, academic_year_id=self.term.academic_year_id,
        ).select_related('class_assigned').first()
        return enrollment.class_assigned if enrollment else None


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
