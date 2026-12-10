import json
import logging

from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponse
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.db.models import Count, Q
from django.contrib import messages
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.html import escape

from academics.models import Class, ClassSubject, StudentSubjectEnrollment
from core.models import AcademicYear, Term
from students import enrollment as records
from students.models import IN_SCHOOL_STATUSES, Enrollment, Student
from .utils import admin_required, htmx_render

logger = logging.getLogger(__name__)

# Ways a student can have left the school, as offered on the promotion form.
LEAVE_ACTIONS = tuple(records.LEAVING_CHOICES)

# What an admin can choose for each student on the promotion form.
ACTIONS = ('promote', 'repeat', 'graduate', 'skip', *LEAVE_ACTIONS)


# Highest level_number of each stage.
MAX_LEVEL = {
    'creche': 2,
    'nursery': 2,
    'kg': 2,
    'basic': 9,
    'shs': 3,
}

# Stages run into each other: Creche 2 -> Nursery 1 -> ... -> KG 2 -> Basic 1.
# Basic 9 and SHS 3 leave the school.
NEXT_STAGE = {
    'creche': 'nursery',
    'nursery': 'kg',
    'kg': 'basic',
}

# The early years in order, into Basic 1. Schools have only some of these
# (one creche class, then KG), so a class here moves up to the next one the
# school actually has. Basic and SHS keep strict steps: a missing B3 must not
# send B2 to B4.
EARLY_YEARS_LADDER = [
    (stage, number) for stage in ('creche', 'nursery', 'kg') for number in range(1, MAX_LEVEL[stage] + 1)
] + [('basic', 1)]

# Basic 6 ends primary: a primary-only school (no Basic 7-9) graduates it.
PRIMARY_END = 6


def _active_levels():
    """(level_type, level_number) of every active class in the school."""
    return set(Class.objects.filter(is_active=True).values_list('level_type', 'level_number'))


def _next_level(class_obj, levels=None):
    """
    The (level_type, level_number) students in ``class_obj`` move up to, or
    None when they leave the school (graduate). Pass ``levels`` from
    _active_levels() when checking many classes.

    Creche, Nursery and KG move up to the next of those classes the school
    has (Creche 1 -> KG 1 where there's no Creche 2 or Nursery), or Basic 1;
    with none of them, they graduate (a kindergarten-only school's KG 2).
    Basic 6 graduates in a school without Basic 7-9.
    """
    if levels is None:
        levels = _active_levels()
    level_type, number = class_obj.level_type, class_obj.level_number

    if (level_type, number) in EARLY_YEARS_LADDER[:-1]:
        later = EARLY_YEARS_LADDER[EARLY_YEARS_LADDER.index((level_type, number)) + 1:]
        return next((level for level in later if level in levels), None)
    if level_type == 'basic' and number == PRIMARY_END:
        has_jhs = any(t == 'basic' and n > PRIMARY_END for t, n in levels)
        return ('basic', number + 1) if has_jhs else None
    if number < MAX_LEVEL.get(level_type, number):
        return (level_type, number + 1)
    next_stage = NEXT_STAGE.get(level_type)
    if next_stage and (next_stage, 1) in levels:
        return (next_stage, 1)
    return None


def _is_final_level(class_obj, levels=None):
    """True when students in ``class_obj`` graduate instead of moving up."""
    return _next_level(class_obj, levels) is None


def _same_programme(classes, class_obj):
    """
    ``classes`` narrowed to ``class_obj``'s programme, for SHS classes: a
    class moves up (or a student repeats) within its programme. A student
    changing programme changes class, which isn't promotion.
    """
    if class_obj.programme_id:
        return classes.filter(programme_id=class_obj.programme_id)
    return classes


def _target_classes(class_obj):
    """Active classes students in ``class_obj`` can be promoted into."""
    nxt = _next_level(class_obj)
    if nxt is None:
        return Class.objects.none()
    return _same_programme(
        Class.objects.filter(level_type=nxt[0], level_number=nxt[1], is_active=True), class_obj,
    )


def _repeat_classes(class_obj):
    """Active classes students in ``class_obj`` can repeat in (its own included)."""
    return _same_programme(
        Class.objects.filter(
            level_type=class_obj.level_type, level_number=class_obj.level_number, is_active=True,
        ),
        class_obj,
    )


def _next_year_after(current_year):
    """The academic year promotions move students into."""
    return AcademicYear.objects.filter(
        start_date__gt=current_year.end_date
    ).order_by('start_date').first()


def _promotion_blockers(class_obj, current_year):
    """
    Reasons it's too early to promote ``class_obj``, or [] when it's ready:
    no current term, or not yet the year's last term. Schools that need to
    can promote anyway.

    Missing report cards don't block: the gradebook, report cards and
    sending them to parents use the class students were in that term, so
    they can still be done after promotion (see _promotion_reminders).
    """
    term = Term.get_current()
    if term is None or term.academic_year_id != current_year.pk:
        return [(
            f'No current term is set for {current_year}, so it can\'t be checked that '
            f'the last term\'s report cards are done.'
        )]

    if not term.is_last_of_year:
        return [f'It\'s still {term.name}. Promote after the last term\'s report cards are done.']
    return []


def _promotion_reminders(class_obj, current_year):
    """Things best finished before promoting, which don't stop it."""
    term = Term.get_current()
    if term is None or term.academic_year_id != current_year.pk:
        return []

    # Report cards are only made for active students; a suspended one is
    # still promoted with the class but can't be expected to have one.
    students = _students_to_process(class_obj, current_year).filter(status=Student.Status.ACTIVE)
    without_report = students.exclude(term_reports__term=term).count()
    if without_report:
        return [(
            f'{without_report} student{"s" if without_report != 1 else ""} in {class_obj.name} '
            f'{"have" if without_report != 1 else "has"} no {term.name} report card yet. '
            f'It\'s tidier to finish them first (Gradebook → Reports), but they can '
            f'still be made and sent after promoting.'
        )]
    return []


def _waiting_enrollments(class_obj, current_year):
    """This year's enrollments in ``class_obj`` still to be processed."""
    return Enrollment.objects.filter(
        class_assigned=class_obj,
        academic_year=current_year,
        status=Enrollment.Status.ACTIVE,
        student__status__in=IN_SCHOOL_STATUSES,
    )


def _students_to_process(class_obj, current_year):
    """Students waiting in ``class_obj`` who are actually in it."""
    return Student.objects.filter(
        enrollments__in=_waiting_enrollments(class_obj, current_year),
        current_class=class_obj,
    )


def _unplaced(class_obj, current_year):
    """
    Students recorded in ``class_obj`` this year who are no longer in it
    (removed from it, or moved without their record following). They can't
    be promoted from here until they're put in a class.
    """
    return Student.objects.filter(
        enrollments__in=_waiting_enrollments(class_obj, current_year),
    ).exclude(current_class=class_obj).select_related('current_class')


PROCESSED_STATUSES = (
    Enrollment.Status.PROMOTED,
    Enrollment.Status.REPEATED,
    Enrollment.Status.GRADUATED,
)


def _progress_label(left, done):
    """How far a class's promotion has got, for the class picker."""
    if left and done:
        return f"{left} left, {done} done"
    if left:
        return f"{left} student{'s' if left != 1 else ''}"
    if done:
        return f"all {done} done ✓"
    return "no students"


def _find_natural_target(class_obj):
    """The next-level class with the same section (and programme), e.g. KG2-A -> B1-A."""
    return _target_classes(class_obj).filter(
        programme=class_obj.programme,
        section=class_obj.section,
    ).first()


@admin_required
def promotion(request):
    """Show classes grouped by level for class-level promotion."""
    breadcrumbs = [
        {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
        {'label': 'Students', 'url': '/students/'},
        {'label': 'Promotion'},
    ]

    current_year = AcademicYear.get_current()
    if not current_year:
        return render(request, 'students/promotion.html', {
            'error': 'No current academic year set. Please configure the academic year first.',
            'breadcrumbs': breadcrumbs,
            'back_url': '/students/',
        })

    next_year = _next_year_after(current_year)

    # Per class: students still to process this year, and those already
    # promoted/repeated/graduated out of it (so a finished class reads as
    # done, not as empty).
    this_year = Q(enrollments__academic_year=current_year)
    classes = Class.objects.filter(is_active=True).annotate(
        enrolled_count=Count('enrollments', filter=this_year & Q(
            enrollments__status=Enrollment.Status.ACTIVE,
            enrollments__student__status__in=IN_SCHOOL_STATUSES,
        )),
        processed_count=Count('enrollments', filter=this_year & Q(
            enrollments__status__in=PROCESSED_STATUSES,
        )),
    ).select_related('programme').order_by(
        'level_type', '-level_number', 'programme__name', 'section'
    )

    # Build flat options list for select_input: [(url, label), ...]
    class_options = []
    levels = _active_levels()
    for c in classes:
        label = f"{c.name} ({_progress_label(c.enrolled_count, c.processed_count)})"
        if _is_final_level(c, levels):
            label += " - Final year"
        if not (c.enrolled_count or c.processed_count):
            label += " - Empty"
        url = reverse('students:promotion_detail', args=[c.pk])
        class_options.append((url, label))

    return htmx_render(
        request,
        'students/promotion.html',
        'students/partials/promotion_content.html',
        {
            'current_year': current_year,
            'next_year': next_year,
            'class_options': class_options,
            'breadcrumbs': breadcrumbs,
            'back_url': '/students/',
        }
    )


@admin_required
def promotion_detail(request, pk):
    """Show per-class promotion form with student list."""
    class_obj = get_object_or_404(Class, pk=pk)
    return _render_promotion_detail(request, class_obj)


def _render_promotion_detail(request, class_obj):
    """Build and render the promotion detail partial for a class.

    Shared by promotion_detail (initial load) and promotion_revert (so
    reverting a class re-renders it ready to be processed again, instead of
    leaving the admin looking at a static confirmation message).
    """
    current_year = AcademicYear.get_current()
    if not current_year:
        return HttpResponse(
            '<div class="alert alert-error">No current academic year set.</div>'
        )

    next_year = _next_year_after(current_year)

    if not next_year:
        return HttpResponse(
            '<div class="alert alert-warning">No next academic year configured.</div>'
        )

    is_final = _is_final_level(class_obj)

    # Find natural target and all target classes at next level
    natural_target = None
    target_classes = Class.objects.none()
    if not is_final:
        natural_target = _find_natural_target(class_obj)
        target_classes = _target_classes(class_obj).select_related('programme').order_by('name')

    # Get students with active enrollment in this class for current year
    students = _students_to_process(class_obj, current_year).order_by('last_name', 'first_name')
    unplaced = list(_unplaced(class_obj, current_year).order_by('last_name', 'first_name'))
    moved_elsewhere = [s for s in unplaced if s.current_class_id]
    without_class = [s for s in unplaced if not s.current_class_id]

    # Students already promoted/repeated/graduated out of this class this
    # cycle - surfaced so an admin who mis-processed a class can revert it
    # instead of it just silently vanishing from the list once fully done.
    processed_count = Enrollment.objects.filter(
        class_assigned=class_obj,
        academic_year=current_year,
        status__in=PROCESSED_STATUSES,
    ).count()

    # Get same-level classes for repeater target (include source class)
    repeat_target_classes = _repeat_classes(class_obj).select_related('programme').order_by('name')

    # Build options lists for select_input tags
    target_options = [(str(tc.pk), tc.name) for tc in target_classes]
    # Hidden (with JSON) when there's only one class to go to
    can_split = len(target_options) > 1
    repeat_options = [
        (str(rc.pk), f"{rc.name} (same class)" if rc.pk == class_obj.pk else rc.name)
        for rc in repeat_target_classes
    ]
    natural_target_pk = str(natural_target.pk) if natural_target else ''

    return render(request, 'students/partials/promotion_detail.html', {
        'class': class_obj,
        'students': students,
        'is_final': is_final,
        'natural_target_pk': natural_target_pk,
        'target_options': target_options,
        'can_split': can_split,
        'has_target': target_classes.exists(),
        'current_year': current_year,
        'next_year': next_year,
        'repeat_options': repeat_options,
        'default_repeat_pk': str(class_obj.pk),
        'processed_count': processed_count,
        'blockers': _promotion_blockers(class_obj, current_year) if students else [],
        'reminders': _promotion_reminders(class_obj, current_year) if students else [],
        'moved_elsewhere': moved_elsewhere,
        'without_class': without_class,
        'today': timezone.localdate(),
    })


def _htmx_toast_or_redirect(request, message, toast_type='error'):
    """For HTMX: show toast + error alert in detail area. Otherwise: redirect."""
    if request.htmx:
        icon = 'circle-xmark' if toast_type == 'error' else 'triangle-exclamation'
        alert_type = 'error' if toast_type == 'error' else 'warning'
        response = HttpResponse(
            f'<div class="alert alert-{alert_type} shadow-sm">'
            f'<i class="fa-solid fa-{icon}"></i>'
            f'<span>{escape(message)}</span></div>'
        )
        response['HX-Trigger'] = json.dumps({
            'showToast': {'message': message, 'type': toast_type}
        })
        response['HX-Retarget'] = '#promotion-detail-area'
        response['HX-Reswap'] = 'innerHTML'
        return response
    messages.error(request, message)
    return redirect('students:promotion')


def _move_subjects(student, from_class, to_class, compulsory):
    """
    Move ``student``'s subjects from ``from_class`` to ``to_class``: the new
    class's compulsory subjects (``compulsory``: its auto-enroll subjects),
    plus the electives they were taking where the new class teaches the same
    subject - so SHS electives don't have to be chosen again every year.
    Returns the names of electives the new class doesn't teach.
    """
    electives = list(StudentSubjectEnrollment.objects.filter(
        student=student, class_subject__class_assigned=from_class,
        class_subject__auto_enroll=False, is_active=True,
    ).select_related('class_subject__subject'))

    _pause_subjects(student, from_class)
    taught = {
        cs.subject_id: cs
        for cs in ClassSubject.objects.filter(class_assigned=to_class, auto_enroll=False)
    }
    carried = [taught[e.class_subject.subject_id] for e in electives if e.class_subject.subject_id in taught]
    StudentSubjectEnrollment.enroll_student_in_class_subjects(
        student, to_class, class_subjects=list(compulsory) + carried,
    )
    compulsory_ids = {cs.subject_id for cs in compulsory}
    return [
        e.class_subject.subject.name for e in electives
        if e.class_subject.subject_id not in taught and e.class_subject.subject_id not in compulsory_ids
    ]


def _pause_subjects(student, class_obj):
    """Switch off ``student``'s subjects in ``class_obj`` as they move out of it."""
    StudentSubjectEnrollment.objects.filter(
        student=student, class_subject__class_assigned=class_obj, is_active=True,
    ).update(is_active=False, paused_by_promotion=True)


def _resume_subjects(student, class_obj):
    """
    Undo _pause_subjects: switch back on the subjects promotion switched off,
    leaving off any the student had dropped. (Promotions from before subjects
    were marked switch them all back on, as before.)
    """
    subjects = StudentSubjectEnrollment.objects.filter(student=student, class_subject__class_assigned=class_obj)
    paused = subjects.filter(paused_by_promotion=True)
    if paused.exists():
        paused.update(is_active=True, paused_by_promotion=False)
    elif not subjects.filter(is_active=True).exists():
        subjects.update(is_active=True)


def _record_leaving(student, enrollment, action, last_day, note, *, by):
    """Record a leaver chosen on the form (``last_day``: YYYY-MM-DD, blank for today)."""
    last = None
    if last_day:
        last = parse_date(last_day)
        if last is None:
            return 'last day at school isn\'t a valid date'
    return records.record_leaving(student, action, last, note, by=by, record=enrollment)


@admin_required
def promotion_process(request):
    """Process class-level promotion for a single class."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    class_id = request.POST.get('class_id')
    next_year_id = request.POST.get('next_year')
    target_class_id = request.POST.get('target_class_id')

    if not class_id or not next_year_id:
        return _htmx_toast_or_redirect(request, 'Missing required parameters.')

    class_obj = get_object_or_404(Class, pk=class_id)
    next_year = get_object_or_404(AcademicYear, pk=next_year_id)
    current_year = AcademicYear.get_current()

    if not current_year:
        return _htmx_toast_or_redirect(request, 'No current academic year set.')
    if next_year.start_date <= current_year.end_date:
        return _htmx_toast_or_redirect(request, f'{next_year} doesn\'t come after {current_year}.')

    is_final = _is_final_level(class_obj)

    # Guard: only block if nothing is left to process. Checking for ANY
    # already-actioned enrollment (rather than whether any ACTIVE ones
    # remain) would permanently strand students marked "skip" in an earlier
    # run - skip is meant to defer a student to a later pass, but the class
    # itself would never be submittable again to catch them.
    has_remaining = _students_to_process(class_obj, current_year).exists()
    if not has_remaining:
        return _htmx_toast_or_redirect(
            request,
            f'{class_obj.name} has already been fully processed for {current_year}.',
            'warning'
        )

    blockers = _promotion_blockers(class_obj, current_year)
    if blockers and request.POST.get('promote_anyway') != '1':
        return _htmx_toast_or_redirect(request, ' '.join(blockers), 'warning')

    # Resolve target class for non-final promotions. Validated against the
    # source class's next level (same way repeat_class is validated below) -
    # the dropdown only ever offers those classes, but without this check a
    # tampered or buggy request could promote students into an unrelated or
    # inactive class.
    target_class = None
    targets = {}
    if not is_final:
        if not target_class_id:
            return _htmx_toast_or_redirect(request, 'No target class selected.')
        # Every class at the next level: a class can be split between them,
        # each student promoted to their own (promote_target_<id>), the
        # chosen class being everyone else's.
        targets = {str(c.pk): c for c in _target_classes(class_obj)}
        target_class = targets.get(str(target_class_id))
        if target_class is None:
            return _htmx_toast_or_redirect(request, 'Invalid target class selected.')

    # Parse student actions
    student_actions = {}
    for key, value in request.POST.items():
        if key.startswith('action_'):
            student_id = key.replace('action_', '')
            student_actions[student_id] = {
                'action': value,
                'repeat_target_id': request.POST.get(f'repeat_target_{student_id}'),
                'promote_target_id': request.POST.get(f'promote_target_{student_id}', '').strip(),
                'leave_date': request.POST.get(f'leave_date_{student_id}', '').strip(),
                'leave_note': request.POST.get(f'leave_note_{student_id}', '').strip(),
            }

    # Locked for the rest of the request: a second submission of the same
    # class (another tab, a double click) waits, then finds them processed.
    enrollments = _waiting_enrollments(class_obj, current_year).select_related(
        'student'
    ).select_for_update(of=('self',)).order_by('pk')

    promoted_count = 0
    promoted_to = {}  # class -> how many promoted into it
    repeated_count = 0
    graduated_count = 0
    left_count = 0
    skipped_count = 0
    unseen_count = 0
    unplaced_count = 0
    errors = []

    # Auto-enroll subjects are looked up once per destination class rather
    # than once per student - the class's auto_enroll subject list is the
    # same for every student promoted/repeated into it.
    class_subjects_cache = {}

    # Electives a student took that their new class doesn't teach.
    missing_electives = []

    def _note_missing(student, names):
        if names:
            missing_electives.append(f'{student.full_name}: {", ".join(names)}')

    def _class_subjects(target):
        if target.pk not in class_subjects_cache:
            class_subjects_cache[target.pk] = list(
                ClassSubject.objects.filter(class_assigned=target, auto_enroll=True)
            )
        return class_subjects_cache[target.pk]

    with transaction.atomic():
        for enrollment in enrollments:
            student = enrollment.student
            sid = str(student.pk)
            if student.current_class_id != class_obj.pk:
                # Recorded here but taken out of the class: needs a class first.
                unplaced_count += 1
                continue
            action_data = student_actions.get(sid)
            if action_data is None:
                # Not on the form the admin submitted (e.g. added to the class
                # since the page was opened): never move someone unseen.
                unseen_count += 1
                continue
            action = action_data['action']

            if action not in ACTIONS:
                errors.append(f'{student.full_name}: unknown action "{action}", left in place')
                continue
            if action == 'skip':
                skipped_count += 1
                continue
            if action in LEAVE_ACTIONS:
                try:
                    with transaction.atomic():  # own savepoint, as for the others below
                        error = _record_leaving(
                            student, enrollment, action, action_data['leave_date'],
                            action_data['leave_note'], by=request.user,
                        )
                except Exception:
                    logger.exception('Recording leaving failed for student %s in class %s', student.pk, class_obj.pk)
                    error = 'unexpected error, nothing changed for them'
                if error:
                    errors.append(f'{student.full_name}: {error}, left in place')
                else:
                    left_count += 1
                continue
            graduating = action == 'graduate' or (action == 'promote' and is_final)
            if graduating and student.status == Student.Status.SUSPENDED:
                errors.append(f'{student.full_name}: suspended - lift the suspension before graduating')
                continue

            try:
                # Each student gets their own savepoint. Without this, an
                # unexpected failure for one student (e.g. a duplicate
                # Enrollment from a data edge case) poisons the whole
                # transaction on Postgres - every student processed after
                # them in the loop would then also fail, with a misleading
                # "transaction aborted" error instead of their own real
                # outcome, and the class's entire batch would 500 instead
                # of reporting a clear per-student error.
                with transaction.atomic():
                    if action == 'repeat':
                        repeat_target_id = action_data.get('repeat_target_id')
                        if not repeat_target_id:
                            errors.append(f'{student.full_name}: No repeat target class selected')
                            continue

                        try:
                            repeat_class = _repeat_classes(class_obj).get(pk=repeat_target_id)
                        except Class.DoesNotExist:
                            errors.append(f'{student.full_name}: Invalid repeat target class')
                            continue

                        # This year's record ends as repeated; next year's
                        # starts in the repeat class.
                        records.move_up(
                            enrollment, repeat_class, next_year,
                            repeat=True, remarks='Repeated', by=request.user,
                        )
                        student.current_class = repeat_class
                        student.save(update_fields=['current_class', 'updated_at'])

                        # Repeating in the same class keeps every subject,
                        # electives included; a different class gets its own.
                        if repeat_class.pk != class_obj.pk:
                            _note_missing(student, _move_subjects(
                                student, class_obj, repeat_class, _class_subjects(repeat_class),
                            ))

                        repeated_count += 1
                        continue

                    if graduating:
                        # "Graduate", or "Promote" from a final class.
                        if not is_final:
                            errors.append(f'{student.full_name}: Cannot graduate from non-final class')
                            continue

                        records.graduate(enrollment, by=request.user)

                        student.status = Student.Status.GRADUATED
                        student.current_class = None
                        student.save(update_fields=['status', 'current_class', 'updated_at'])

                        _pause_subjects(student, class_obj)

                        graduated_count += 1
                    else:
                        # Their own class when the class is being split,
                        # otherwise the one chosen for everyone
                        chosen = action_data['promote_target_id']
                        destination = targets.get(chosen) if chosen else target_class
                        if destination is None:
                            errors.append(f'{student.full_name}: Invalid class to promote to')
                            continue

                        # This year's record ends as promoted; next year's
                        # starts in the class they're promoted to.
                        records.move_up(enrollment, destination, next_year, by=request.user)

                        student.current_class = destination
                        student.save(update_fields=['current_class', 'updated_at'])

                        # Old class's subjects off; the new class's compulsory
                        # subjects on, and the electives they were taking.
                        _note_missing(student, _move_subjects(
                            student, class_obj, destination, _class_subjects(destination),
                        ))

                        promoted_count += 1
                        promoted_to[destination.name] = promoted_to.get(destination.name, 0) + 1
            except IntegrityError:
                errors.append(f'{student.full_name}: already has a class for {next_year}, left in place')
            except Exception:
                logger.exception('Promotion failed for student %s in class %s', student.pk, class_obj.pk)
                errors.append(f'{student.full_name}: unexpected error, nothing changed for them')

    # Build summary parts
    parts = []
    if promoted_count:
        # "46 promoted: 23 to Basic 2 Gold, 23 to Basic 2 Pink" when split
        if len(promoted_to) > 1:
            parts.append(f'{promoted_count} promoted: ' + ', '.join(
                f'{n} to {name}' for name, n in sorted(promoted_to.items())))
        else:
            parts.append(f'{promoted_count} promoted to {next(iter(promoted_to))}')
    if repeated_count:
        parts.append(f'{repeated_count} set to repeat')
    if graduated_count:
        parts.append(f'{graduated_count} graduated')
    if left_count:
        parts.append(f'{left_count} recorded as left the school')
    if skipped_count:
        parts.append(f'{skipped_count} skipped')
    if unplaced_count:
        parts.append(f'{unplaced_count} with no class left in place (put them in a class first)')
    if unseen_count:
        parts.append(
            f'{unseen_count} not on your list left in place (added since you opened the page; '
            f'open the class again to process them)'
        )

    summary = f'{class_obj.name}: ' + ', '.join(parts) + '.' if parts else f'{class_obj.name}: nobody processed.'
    toast_type = 'warning' if errors else 'success'
    if errors:
        summary += f' {len(errors)} not processed - see the list on the page.'
    if missing_electives:
        summary += f' {len(missing_electives)} need a replacement elective - see the list on the page.'

    if request.htmx:
        revert_button = ''
        if promoted_count or repeated_count or graduated_count:
            revert_url = reverse('students:promotion_revert', args=[class_obj.pk])
            safe_class_name = escape(class_obj.name)
            revert_button = (
                f'<div class="mt-2">'
                f'<button type="button" class="btn btn-xs btn-ghost gap-1"'
                f' hx-post="{revert_url}" hx-target="#promotion-detail-area" hx-swap="innerHTML"'
                f' hx-confirm="Made a mistake? This moves those students back to {safe_class_name}'
                f' and removes the enrollment just created for them.">'
                f'<i class="fa-solid fa-rotate-left text-xs"></i> Undo this promotion'
                f'</button></div>'
            )
        done = escape(f'{class_obj.name}: ' + ', '.join(parts) + '.') if parts else ''
        if missing_electives:
            done += (
                '<p class="font-semibold mt-1">Electives their new class doesn\'t teach - choose a '
                'replacement on each student\'s Subjects:</p><ul class="list-disc ml-5 text-sm">'
                + ''.join(f'<li>{escape(line)}</li>' for line in missing_electives) + '</ul>'
            )
        if errors:
            # Some students weren't processed: say so plainly and list them all.
            problems = ''.join(f'<li>{escape(error)}</li>' for error in errors)
            response = HttpResponse(
                f'<div class="alert alert-warning shadow-sm items-start">'
                f'<i class="fa-solid fa-triangle-exclamation mt-0.5"></i>'
                f'<div><p>{done}</p>'
                f'<p class="font-semibold mt-1">{len(errors)} student{"s" if len(errors) != 1 else ""} '
                f'not processed:</p><ul class="list-disc ml-5 text-sm">{problems}</ul>'
                f'<p class="text-sm mt-1">Fix these, then open the class again to process them.</p>'
                f'{revert_button}</div></div>'
            )
        else:
            response = HttpResponse(
                f'<div class="alert alert-success shadow-sm">'
                f'<i class="fa-solid fa-circle-check"></i>'
                f'<div><div>{done}</div>{revert_button}</div></div>'
            )
        response['HX-Trigger'] = json.dumps({
            'showToast': {'message': summary, 'type': toast_type}
        })
        response['HX-Retarget'] = '#promotion-detail-area'
        response['HX-Reswap'] = 'innerHTML'
        return response

    if errors:
        messages.warning(request, summary + ' ' + '; '.join(errors))
    else:
        messages.success(request, summary)
    return redirect('students:promotion')


@admin_required
def promotion_follow_moves(request, pk):
    """
    Move the yearly class records of students recorded in ``pk`` but now in
    another class to the class they're in, so they're promoted from there.
    (Records made before changes of class moved them along.)
    """
    if request.method != 'POST':
        return HttpResponse(status=405)
    class_obj = get_object_or_404(Class, pk=pk)
    current_year = AcademicYear.get_current()
    if not current_year:
        return _htmx_toast_or_redirect(request, 'No current academic year set.')

    with transaction.atomic():
        moved = list(_unplaced(class_obj, current_year).exclude(current_class=None))
        for student in moved:
            Enrollment.sync_with_current_class(student)

    response = _render_promotion_detail(request, class_obj)
    response['HX-Trigger'] = json.dumps({'showToast': {
        'message': f'Moved {len(moved)} record{"s" if len(moved) != 1 else ""} to the class '
                   f'{"they are" if len(moved) != 1 else "the student is"} in now.',
        'type': 'success',
    }})
    return response


@admin_required
def promotion_revert(request, pk):
    """Undo class-level promotion for the current academic year.

    Reverses promote/repeat/graduate actions taken against this class: moves
    each affected student back into it, restores the source enrollment to
    ACTIVE, and removes the follow-on enrollment the original run created.
    Only reverses students who haven't moved on further since (e.g. already
    promoted again, withdrawn) - those are reported as skipped rather than
    silently discarding whatever happened to them since.
    """
    if request.method != 'POST':
        return HttpResponse(status=405)

    class_obj = get_object_or_404(Class, pk=pk)
    current_year = AcademicYear.get_current()
    if not current_year:
        return _htmx_toast_or_redirect(request, 'No current academic year set.')

    processed_enrollments = Enrollment.objects.filter(
        class_assigned=class_obj,
        academic_year=current_year,
        status__in=PROCESSED_STATUSES,
    ).select_related('student').order_by('pk')

    if not processed_enrollments.exists():
        return _htmx_toast_or_redirect(
            request,
            f'{class_obj.name} has no promotion actions to revert.',
            'warning',
        )

    reverted_count = 0
    errors = []

    from finance.models import Invoice

    with transaction.atomic():
        # Locked so two undos (or an undo racing a promotion) can't interleave.
        for enrollment in processed_enrollments.select_for_update(of=('self',)):
            student = enrollment.student
            try:
                # Per-student savepoint, mirroring promotion_process: one
                # student's data surprise shouldn't sink the whole revert.
                with transaction.atomic():
                    if enrollment.status == Enrollment.Status.GRADUATED:
                        if student.status != Student.Status.GRADUATED or student.current_class_id is not None:
                            errors.append(
                                f'{student.full_name}: status changed since graduation, skipped'
                            )
                            continue

                        records.reopen(enrollment)

                        student.status = Student.Status.ACTIVE
                        student.current_class = class_obj
                        student.save(update_fields=['status', 'current_class', 'updated_at'])

                        _resume_subjects(student, class_obj)
                    else:
                        # Promoted/repeated: the run created exactly one
                        # follow-on enrollment pointing back at this one.
                        new_enrollment = Enrollment.objects.filter(
                            promoted_from=enrollment
                        ).select_related('class_assigned').first()

                        if new_enrollment is None:
                            errors.append(f'{student.full_name}: no follow-on enrollment found, skipped')
                            continue

                        # Only safe to undo if nothing has happened to the
                        # student since - otherwise deleting the follow-on
                        # enrollment would silently discard that history.
                        if (new_enrollment.status != Enrollment.Status.ACTIVE
                                or student.status not in IN_SCHOOL_STATUSES
                                or student.current_class_id != new_enrollment.class_assigned_id):
                            errors.append(
                                f'{student.full_name}: already moved on since promotion, skipped'
                            )
                            continue
                        if Invoice.objects.filter(
                            student=student, academic_year=new_enrollment.academic_year,
                        ).exists():
                            errors.append(
                                f'{student.full_name}: already billed for {new_enrollment.academic_year} '
                                f'in {new_enrollment.class_assigned.name}, skipped'
                            )
                            continue

                        moved_to_class = new_enrollment.class_assigned
                        new_enrollment.delete()
                        records.reopen(enrollment)

                        student.current_class = class_obj
                        student.save(update_fields=['current_class', 'updated_at'])

                        # Mirror the forward operation in reverse: drop the
                        # subject enrollments the promotion activated in the
                        # destination class, restore the ones it switched off
                        # here (electives included, but not subjects dropped
                        # before). A same-class repeat changed no subjects.
                        if moved_to_class.pk != class_obj.pk:
                            StudentSubjectEnrollment.objects.filter(
                                student=student,
                                class_subject__class_assigned=moved_to_class,
                            ).update(is_active=False)
                            _resume_subjects(student, class_obj)

                    reverted_count += 1
            except Exception:
                logger.exception('Promotion undo failed for student %s in class %s', student.pk, class_obj.pk)
                errors.append(f'{student.full_name}: unexpected error, nothing changed for them')

    summary = f'{class_obj.name}: {reverted_count} student{"s" if reverted_count != 1 else ""} moved back into {class_obj.name}.'
    toast_type = 'warning' if errors else 'success'
    if errors:
        summary += f' Skipped: {"; ".join(errors[:5])}'

    if request.htmx:
        # Re-render the class's detail view (now with the reverted students
        # back as ACTIVE) rather than a dead-end confirmation - the admin
        # can immediately re-process the class correctly.
        response = _render_promotion_detail(request, class_obj)
        response['HX-Trigger'] = json.dumps({
            'showToast': {'message': summary, 'type': toast_type}
        })
        response['HX-Retarget'] = '#promotion-detail-area'
        response['HX-Reswap'] = 'innerHTML'
        return response

    messages.success(request, summary)
    return redirect('students:promotion')
