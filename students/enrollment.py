"""
Every change to a student's class records (Enrollment) goes through here, so
the dates, entry/exit types and the student's ``current_class`` stay in step.
See docs/plans/enrollment-dates.md.

Records are dated: a student is in ``class_assigned`` from ``entry_date`` up
to, not including, ``exit_date`` (empty while still there).

Release A note: a student still has at most one record per academic year
(``unique_together``), so a change of class within a year edits the
year's record instead of closing it and opening another; release B lifts that.
"""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from students.models import Enrollment, Student

ExitType = Enrollment.ExitType
EntryType = Enrollment.EntryType

# Student statuses meaning they've left, and the exit each one records.
LEAVING_EXIT = {
    Student.Status.WITHDRAWN: ExitType.WITHDRAWN,
    Student.Status.TRANSFERRED: ExitType.TRANSFERRED_OUT,
    Student.Status.GRADUATED: ExitType.GRADUATED,
}
# Exits that mean the student left the school (as opposed to moving on).
LEFT_SCHOOL_EXITS = (ExitType.WITHDRAWN, ExitType.TRANSFERRED_OUT, ExitType.DROPPED_OUT)


def default_entry_date(class_obj, current_year, today=None, admitted=None, year=None):
    """
    The day a student newly placed in ``class_obj`` starts: their admission
    date (``admitted``, for a new student - often entered days after they
    started) or else today, kept within the current year; or next year's
    first day if the class has already moved on to next year
    (``Enrollment.joining_year``; pass ``year`` if already looked up).
    """
    today = today or timezone.localdate()
    year = year or Enrollment.joining_year(class_obj, current_year)
    if year != current_year:
        return year, year.start_date
    return year, min(max(admitted or today, year.start_date), year.end_date)


def latest_admission_date():
    """
    The latest admission date the school can give: the end of the last
    school year set up (the current one, or next year once it exists).
    Later than that is a slip of the year (2029 for 2026), and the student
    would be off every class list until then. None with no current year.
    """
    from core.models import AcademicYear

    current_year = AcademicYear.get_current()
    if current_year is None:
        return None
    return (
        AcademicYear.objects.filter(start_date__gte=current_year.start_date)
        .order_by('-end_date').values_list('end_date', flat=True).first()
    )


def follow_admission_date(student):
    """
    Move the start of a new student's class record to their admission date,
    after it's corrected. Only while that record is their one and only:
    once they've moved on, it's history, and the date admitted no longer
    says when they started in their class. Never later than a day they were
    already marked in the class, so a register they're on keeps them.
    Returns the record if its start moved, else None.
    """
    from django.db.models import Min
    from academics.models import AttendanceRecord
    from core.models import AcademicYear

    records = list(Enrollment.objects.filter(student=student).select_related('academic_year', 'class_assigned')[:2])
    if len(records) != 1 or not student.admission_date:
        return None
    record = records[0]
    if record.entry_type != EntryType.NEW_ADMISSION or record.exit_type is not None:
        return None
    _, start = default_entry_date(
        record.class_assigned, AcademicYear.get_current() or record.academic_year,
        admitted=student.admission_date, year=record.academic_year,
    )
    first_marked = AttendanceRecord.objects.filter(
        student=student, session__class_assigned=record.class_assigned,
    ).aggregate(day=Min('session__date'))['day']
    if first_marked and first_marked < start:
        start = max(first_marked, record.academic_year.start_date)
    if start == record.entry_date:
        return None
    record.entry_date = start
    record.save(update_fields=['entry_date', 'updated_at'])
    return record


def starts_later(student, today=None):
    """The student's open class record that hasn't started yet (so they're on no class list), or None."""
    today = today or timezone.localdate()
    return (
        open_records(student).filter(entry_date__gt=today)
        .select_related('class_assigned').order_by('entry_date').first()
    )


def close(enrollment, exit_type, *, on, reason='', by=None):
    """End ``enrollment`` on ``on`` (the first day they're no longer in the class)."""
    enrollment.exit_type = exit_type
    enrollment.exit_date = on
    if reason:
        enrollment.exit_reason = reason
    enrollment.closed_by = by
    enrollment.save()
    return enrollment


def reopen(enrollment):
    """Undo ``close``: the student is back in the class as if they never left it."""
    enrollment.exit_type = None
    enrollment.exit_date = None
    enrollment.exit_reason = ''
    enrollment.closed_by = None
    enrollment.save()
    return enrollment


def move_up(enrollment, target_class, next_year, *, repeat=False, remarks='', by=None):
    """
    Promote (or, with ``repeat``, hold back) the student of ``enrollment``:
    this record ends the day next year starts, and a record in
    ``target_class`` starts that same day. The caller moves ``current_class``.
    """
    close(
        enrollment, ExitType.REPEATED if repeat else ExitType.PROMOTED,
        on=next_year.start_date, by=by,
    )
    return Enrollment.objects.create(
        student=enrollment.student,
        academic_year=next_year,
        class_assigned=target_class,
        class_name=target_class.name,
        entry_date=next_year.start_date,
        entry_type=EntryType.REPEATED if repeat else EntryType.PROMOTED,
        promoted_from=enrollment,
        remarks=remarks,
        created_by=by,
    )


def graduate(enrollment, *, by=None):
    """Close ``enrollment`` as graduated, the day after its year ends."""
    return close(
        enrollment, ExitType.GRADUATED,
        on=enrollment.academic_year.end_date + timedelta(days=1), by=by,
    )


def open_records(student):
    return Enrollment.objects.filter(student=student, exit_type__isnull=True)


@transaction.atomic
def leave_school(student, exit_type, *, on=None, reason='', by=None):
    """
    Close the student's open records because they left (withdrawn,
    transferred out, dropped out, graduated). A record that hasn't started
    yet (next year's, after promotion) is removed instead: they never
    joined that class. Returns how many records were closed.
    """
    on = on or timezone.localdate()
    closed = 0
    for enrollment in open_records(student).select_for_update():
        if enrollment.entry_date and enrollment.entry_date >= on:
            if not enrollment.promoted_to.exists():
                # Never started (e.g. left over the holidays after promotion):
                # the record goes, but why they left is kept on the one before.
                earlier = enrollment.promoted_from
                if earlier is not None:
                    note = (
                        f'Left before starting {enrollment.class_name or enrollment.class_assigned}: '
                        f'{ExitType(exit_type).label}' + (f' - {reason}' if reason else '') + f' ({on:%d %b %Y}).'
                    )
                    earlier.remarks = f'{earlier.remarks}\n{note}'.strip()
                    earlier.save(update_fields=['remarks', 'updated_at'])
                enrollment.delete()
            continue
        close(enrollment, exit_type, on=on, reason=reason, by=by)
        closed += 1
    return closed


# Ways of leaving the school an admin can record, with the status each sets.
LEAVING_CHOICES = {
    ExitType.TRANSFERRED_OUT: ('Moved to another school', Student.Status.TRANSFERRED),
    ExitType.WITHDRAWN: ('Withdrawn by parents', Student.Status.WITHDRAWN),
    ExitType.DROPPED_OUT: ('Stopped coming', Student.Status.WITHDRAWN),
}


def record_leaving(student, exit_type, last_day=None, note='', *, by=None, record=None, report_card=False):
    """
    Record that ``student`` left the school (``exit_type`` a key of
    LEAVING_CHOICES), their last day at school being ``last_day`` (a date,
    or None for today). Their class records are closed, not removed, so
    scores, attendance and fees stay. ``record`` is the record to check the
    date against (default: their record for today). ``report_card``: give
    them a report card for the term they left in (see
    ``set_report_card_on_leaving``). Returns an error message, or None
    when done.
    """
    today = timezone.localdate()
    if record is None:
        record = open_records(student).filter(entry_date__lte=today).order_by('-entry_date').first()
    entry = record.entry_date if record else None
    if last_day:
        if last_day > today:
            return 'last day at school is in the future'
        if entry and last_day < entry:
            return f'last day at school is before they joined the class ({entry:%d %b %Y})'
        left_on = last_day + timedelta(days=1)  # records end on the first day they're gone
    else:
        left_on = today
    if entry and left_on <= entry:
        left_on = entry + timedelta(days=1)  # keep a record that started today

    with transaction.atomic():
        leave_school(student, exit_type, on=left_on, reason=note, by=by)
        student.status = LEAVING_CHOICES[exit_type][1]
        student.save(update_fields=['status', 'updated_at'])
        set_report_card_on_leaving(student, report_card, left_on=left_on)
    return None


def term_left_in(student, left_on=None):
    """
    The term ``student`` left the school part-way through, and the class
    they left: (term, class) or (None, None). ``left_on``: the day their
    record ended (default: from their records).
    """
    from core.models import Term

    if left_on is None:
        record = Enrollment.objects.filter(
            student=student, exit_type__in=LEFT_SCHOOL_EXITS,
        ).select_related('class_assigned').order_by('-exit_date').first()
        if record is None or record.exit_date is None:
            return None, None
        left_on, class_obj = record.exit_date, record.class_assigned
    else:
        record = Enrollment.objects.filter(
            student=student, exit_type__in=LEFT_SCHOOL_EXITS, exit_date=left_on,
        ).select_related('class_assigned').first()
        class_obj = record.class_assigned if record else None
    term = Term.objects.filter(start_date__lt=left_on, end_date__gte=left_on).first()
    return (term, class_obj) if term and class_obj else (None, None)


def last_day_in(student, term):
    """``student``'s last day at school if they left during ``term``, else None."""
    from students.rosters import last_days
    return last_days([student.pk], term).get(student.pk)


def set_report_card_on_leaving(student, give, *, left_on=None):
    """
    Give (or don't) ``student`` a report card for the term they left in.
    Their class's results for that term are marked out of date, as its
    positions and "out of" change. Returns the term, or None if they didn't
    leave part-way through one.
    """
    from gradebook.models import TermReport
    from gradebook.staleness import mark_changed

    term, class_obj = term_left_in(student, left_on)
    if term is None:
        return None
    if give:
        TermReport.objects.update_or_create(
            student=student, term=term, defaults={'report_card_on_leaving': True},
        )
    else:
        TermReport.objects.filter(student=student, term=term).update(report_card_on_leaving=False)
    mark_changed([class_obj.pk], term)
    return term


@transaction.atomic
def readmit(student, *, by=None):
    """
    The student is back at the school (status set to Active again).

    Reopens this year's record if they left during it - one record per
    year until release B - or starts a new "re-admitted" record in their
    class. Returns the open record, or None without a class or current year.
    """
    from core.models import AcademicYear
    from gradebook.models import TermReport

    # Back at school: they get report cards like everyone else
    TermReport.objects.filter(student=student, report_card_on_leaving=True).update(report_card_on_leaving=False)

    current_year = AcademicYear.get_current()
    if current_year is None or student.current_class is None:
        return None
    if open_records(student).exists():
        return Enrollment.sync_with_current_class(student)[0]

    left = Enrollment.objects.select_for_update().filter(
        student=student,
        academic_year__start_date__gte=current_year.start_date,
        exit_type__in=LEFT_SCHOOL_EXITS + (ExitType.GRADUATED,),
    ).order_by('-academic_year__start_date').first()
    if left is not None:
        reopen(left)
        if left.class_assigned_id != student.current_class_id:
            left.class_assigned = student.current_class
            left.class_name = student.current_class.name
            left.save(update_fields=['class_assigned', 'class_name', 'updated_at'])
        return left

    year, entry_date = default_entry_date(student.current_class, current_year)
    if Enrollment.objects.filter(student=student, academic_year=year).exists():
        return None  # this year's record was closed out by promotion: nothing to reopen
    return Enrollment.objects.create(
        student=student, academic_year=year, class_assigned=student.current_class,
        class_name=student.current_class.name, entry_date=entry_date,
        entry_type=EntryType.READMITTED, created_by=by,
    )


def status_changed(student, old_status, *, by=None):
    """
    Keep the records in step with a change of ``student.status`` made on the
    student form: leaving closes them, coming back reopens or starts one.
    (Step 2 replaces this with profile actions that take a date and reason.)
    """
    in_school = (Student.Status.ACTIVE, Student.Status.SUSPENDED)
    new_status = student.status
    if old_status == new_status:
        return
    if new_status in LEAVING_EXIT and old_status in in_school:
        leave_school(student, LEAVING_EXIT[new_status], by=by)
    elif new_status in in_school and old_status in LEAVING_EXIT:
        readmit(student, by=by)
