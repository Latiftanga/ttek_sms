"""
Getting next year's fees ready from this year's: fee structures copied for
review (amounts usually change), and scholarships carried over for review
(they're usually reviewed each year). Nothing is copied without an admin
seeing the list first.
"""
from decimal import Decimal, InvalidOperation

from django.db import transaction

from core.models import AcademicYear, Term
from students.models import IN_SCHOOL_STATUSES

from .models import FeeStructure, StudentScholarship


def default_years():
    """(from year, to year) to offer: the current year into the next, if there is one."""
    current = AcademicYear.get_current()
    if current is None:
        return None, None
    following = AcademicYear.objects.filter(start_date__gt=current.end_date).order_by('start_date').first()
    if following:
        return current, following
    previous = AcademicYear.objects.filter(end_date__lt=current.start_date).order_by('-start_date').first()
    return previous, current


def _same_fee(structure, term):
    """The fields that make two fee structures the same fee, with ``term``."""
    return dict(
        category=structure.category, class_assigned_id=structure.class_assigned_id,
        level_type=structure.level_type, programme_id=structure.programme_id, term=term,
        applies_to_boarding=structure.applies_to_boarding, applies_to_day=structure.applies_to_day,
    )


def fees_to_copy(source, target):
    """
    Each active fee of ``source`` year, as it would be in ``target``: a row
    with the fee, the matching term of ``target`` (by term number; None for
    full-year fees) and why it can't be copied, if it can't.
    """
    terms = {t.term_number: t for t in Term.objects.filter(academic_year=target)}
    rows = []
    for structure in FeeStructure.objects.filter(academic_year=source, is_active=True).select_related(
        'class_assigned', 'programme', 'term',
    ).order_by('class_assigned__level_type', 'class_assigned__level_number', 'level_type', 'term__term_number', 'category'):
        term, problem = None, ''
        if structure.term:
            term = terms.get(structure.term.term_number)
            if term is None:
                problem = f'{target} has no term {structure.term.term_number} yet'
        if not problem and structure.class_assigned and not structure.class_assigned.is_active:
            problem = f'{structure.class_assigned.name} is no longer active'
        if not problem and FeeStructure.objects.filter(academic_year=target, **_same_fee(structure, term)).exists():
            problem = f'already set for {target}'
        rows.append({'fee': structure, 'term': term, 'problem': problem})
    return rows


def parse_amount(value):
    """A positive amount from the form, or None."""
    try:
        amount = Decimal(str(value).strip()).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        return None
    return amount if amount > 0 else None


@transaction.atomic
def copy_fees(source, target, amounts):
    """
    Create in ``target`` the fees of ``source`` whose ids are keys of
    ``amounts`` ({fee id: new amount}), skipping any that can't be copied.
    Due dates are left blank to be set for the new year. Returns how many
    were created.
    """
    created = 0
    for row in fees_to_copy(source, target):
        fee = row['fee']
        if row['problem'] or fee.pk not in amounts:
            continue
        FeeStructure.objects.create(
            academic_year=target, amount=amounts[fee.pk], is_mandatory=fee.is_mandatory,
            **_same_fee(fee, row['term']),
        )
        created += 1
    return created


def scholarships_to_carry(source, target):
    """
    Active scholarships held in ``source`` year by students still at the
    school, that they don't already hold in ``target``.
    """
    held = set(StudentScholarship.objects.filter(academic_year=target).values_list('student_id', 'scholarship_id'))
    awards = StudentScholarship.objects.filter(
        academic_year=source, is_active=True, scholarship__is_active=True,
        student__status__in=IN_SCHOOL_STATUSES,
    ).select_related('student', 'student__current_class', 'scholarship').order_by(
        'student__last_name', 'student__first_name',
    )
    return [award for award in awards if (award.student_id, award.scholarship_id) not in held]


@transaction.atomic
def carry_scholarships(source, target, award_ids, by):
    """Give again in ``target`` the ``source`` awards listed in ``award_ids``. Returns how many."""
    carried = 0
    for award in scholarships_to_carry(source, target):
        if award.pk not in award_ids:
            continue
        StudentScholarship.objects.create(
            student=award.student, scholarship=award.scholarship, academic_year=target,
            reason=award.reason or f'Carried over from {source}', approved_by=by,
            start_date=target.start_date,
        )
        carried += 1
    return carried
