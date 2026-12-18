from decimal import Decimal
import json
import logging

from django.shortcuts import render, get_object_or_404
from django.urls import reverse
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.db import transaction
from django.db.models import Max

from .base import (
    teacher_or_admin_required, htmx_render, is_school_admin,
    can_edit_scores, get_client_ip, admin_required, ratelimit
)
from ..categories import categories_for, outside_set_refusal, set_for
from ..sheet import build_score_sheet
from ..staleness import mark_changed
from ..models import (
    AssessmentCategory, Assignment, Score, ScoreAuditLog
)
from ..utils import validate_score
from .. import config
from ..term_scope import after_leaving_refusal, scope_for_term, term_scope
from academics.models import Class, Subject, ClassSubject
from students.models import Student
from core.models import Term

logger = logging.getLogger(__name__)


def _build_error_response(
    message: str,
    student_id: str,
    assignment_id: str,
    old_value: str = '',
    error_code: str = 'error',
    hint: str = '',
    max_value: float = None
) -> HttpResponse:
    """
    Build a standardized error response for score save operations.

    Returns an HttpResponse with HX-Trigger header containing detailed error info
    for the frontend to display helpful feedback to teachers.
    """
    trigger_data = {
        'showToast': {
            'message': message,
            'type': 'error'
        },
        'revertScore': {
            'student': student_id,
            'assignment': assignment_id,
            'value': old_value
        },
        'scoreError': {
            'student': student_id,
            'assignment': assignment_id,
            'message': message,
            'code': error_code,
            'hint': hint,
        }
    }
    if max_value is not None:
        trigger_data['scoreError']['max'] = max_value

    response = HttpResponse(status=200)
    response['HX-Trigger'] = json.dumps(trigger_data)
    return response


def _get_score_entry_base_context(request, class_id, subject_id):
    """
    Shared helper to build base context for score entry views.

    Returns dict with common data needed by both table and student views:
    - class_obj, subject, current_term
    - students (filtered by enrollment if SHS)
    - assignments
    - can_edit, grades_locked, editing_allowed

    This eliminates duplication between score_entry_form and score_entry_student.
    """
    scope = term_scope(request)
    current_term = scope.term if scope else None
    class_obj = get_object_or_404(Class, pk=class_id)
    subject = get_object_or_404(Subject, pk=subject_id)
    grades_locked = current_term.grades_locked if current_term else False
    change_refusal = scope.change_refusal(request.user) if scope else 'No current term set'

    # Single ClassSubject query — used for both permission check and enrollment filtering
    class_subject = ClassSubject.objects.filter(
        class_assigned=class_obj,
        subject=subject
    ).select_related('teacher').first()

    # Check if user can edit scores using the prefetched class_subject
    user = request.user
    if user.is_superuser or getattr(user, 'is_school_admin', False):
        can_edit = True
    elif class_subject and hasattr(user, 'teacher_profile') and user.teacher_profile:
        can_edit = class_subject.teacher_id == user.teacher_profile.id
    else:
        can_edit = False
    editing_allowed = can_edit and not change_refusal

    # Only students taking this subject in this class during the term
    # (for an earlier year: last year's class list, not today's).
    students = list(scope.subject_students(class_subject).only(
        'id', 'first_name', 'last_name', 'admission_number'
    ).order_by('last_name', 'first_name')) if class_subject and scope else []

    # This class's tests in this subject for the term
    assignments = list(Assignment.objects.filter(
        class_assigned=class_obj,
        subject=subject,
        term=current_term
    ).select_related('assessment_category').order_by('assessment_category__order', 'date', 'name'))

    # Check if user is the class teacher (form master) for this class
    # This determines if they can enter remarks for student reports
    is_class_teacher = False
    if getattr(user, 'is_teacher', False) and hasattr(user, 'teacher_profile'):
        is_class_teacher = class_obj.class_teacher_id == user.teacher_profile.id
    elif is_school_admin(user):
        is_class_teacher = True

    return {
        'class_obj': class_obj,
        'subject': subject,
        'current_term': current_term,
        'students': students,
        'assignments': assignments,
        'grades_locked': grades_locked,
        'change_refusal': change_refusal,
        'can_edit': can_edit,
        'editing_allowed': editing_allowed,
        'is_class_teacher': is_class_teacher,
        **add_assessment_context(class_obj, subject, current_term, assignments),
        'is_admin': is_school_admin(user),
    }


# ============ Score Entry ============

def _score_entry_page_context(request, class_obj=None, subject=None):
    """
    The admin's score page around the marks: term line, header, and the
    class and subject pickers (already picked when a class's marks are
    opened by link or refreshed).
    """
    scope = term_scope(request)
    user = request.user

    # Admins see every class; teachers the classes they teach
    if is_school_admin(user):
        classes = Class.objects.filter(is_active=True).order_by('level_number', 'name')
    elif getattr(user, 'is_teacher', False) and hasattr(user, 'teacher_profile'):
        assigned_class_ids = ClassSubject.objects.filter(
            teacher=user.teacher_profile
        ).values_list('class_assigned_id', flat=True).distinct()
        classes = Class.objects.filter(id__in=assigned_class_ids, is_active=True).order_by('level_number', 'name')
    else:
        classes = Class.objects.none()

    # The picked class's subjects, as the pickers' API lists them
    subject_options = []
    if class_obj is not None:
        class_subjects = ClassSubject.objects.filter(class_assigned=class_obj).select_related('subject')
        if not is_school_admin(user):
            class_subjects = class_subjects.filter(teacher=getattr(user, 'teacher_profile', None))
        subject_options = [(cs.subject.pk, cs.subject.name) for cs in class_subjects]

    return {
        'current_term': scope.term if scope else None,
        'classes': classes,
        'class_options': [(c.pk, c.name) for c in classes],
        'subject_options': subject_options,
        'picked_class': class_obj.pk if class_obj else '',
        'picked_subject': subject.pk if subject else '',
        'is_admin': is_school_admin(user),
        'breadcrumbs': [
            {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
            {'label': 'Gradebook', 'url': '/gradebook/'},
            {'label': 'Score Entry'},
        ],
    }


def _render_score_area(request, partial, context):
    """
    A class's marks (the tabs, or one student's card): just that part for
    the page's own requests, else the whole score page around it, with the
    class and subject picked.
    """
    if request.htmx:
        return render(request, partial, context)
    page = _score_entry_page_context(request, context['class_obj'], context['subject'])
    # The marks' own term wins (the page's is the same term scope)
    page.pop('current_term')
    return render(request, 'gradebook/score_entry.html', {**page, **context, 'score_area': partial})


@login_required
def score_entry(request):
    """Score entry page: pick a class and subject."""
    return htmx_render(
        request,
        'gradebook/score_entry.html',
        'gradebook/partials/score_entry_content.html',
        _score_entry_page_context(request),
    )


SCORE_LAYOUTS = ('test', 'table', 'student')

# The page's two tabs (gradebook/includes/score_tabs.html)
SCORE_TABS = [
    ('test', 'Enter marks', 'fa-pen-to-square'),
    ('table', 'All marks', 'fa-table-cells'),
]


def score_layout(request):
    """
    How the score entry page shows marks: 'test' (one test at a time, find
    the student, enter the mark: the phone default), 'table' (the whole
    sheet: the default on bigger screens) or 'student' (one student's
    marks). ?view= picks; otherwise the teacher's last pick on this device
    (the score_layout cookie, set by the page's switcher), else by device.
    """
    chosen = request.GET.get('view')
    if chosen in SCORE_LAYOUTS:
        return chosen
    saved = request.COOKIES.get('score_layout')
    if saved in ('test', 'table'):
        return saved
    phone = (request.headers.get('Sec-CH-UA-Mobile') == '?1'
             or 'Mobi' in request.headers.get('User-Agent', ''))
    return 'test' if phone else 'table'


def student_card_context(students, student, row, url_for, back_url):
    """
    One student's marks card (gradebook/includes/student_marks.html), the
    same on the teacher's page and the admin's: reached by tapping a name
    in All marks, with Previous/Next, a jump list and "All marks" to go
    back. ``row`` is the student's score sheet row; ``url_for(student)``
    the card's address for another student.
    """
    index = next((i for i, s in enumerate(students) if s.pk == student.pk), 0)
    cells = [cell for group in row['groups'] for cell in group['cells']] if row else []
    return {
        'card_student': student,
        'current_row': row,
        'card_number': index + 1,
        'card_count': len(students),
        'card_links': [(s, url_for(s)) for s in students],
        'card_prev_url': url_for(students[index - 1]) if index > 0 else '',
        'card_next_url': url_for(students[index + 1]) if index < len(students) - 1 else '',
        'card_back_url': back_url,
        'card_marked': sum(1 for cell in cells if cell['points'] is not None),
        'card_total': len(cells),
    }


def _render_student_score_view(request, context, student):
    """One student's card on the admin's score page (score_entry_student)."""
    students = context['students']
    class_obj, subject = context['class_obj'], context['subject']
    context.update(student_card_context(
        students, student,
        build_score_sheet(
            subject, context['assignments'], [student],
            class_obj=class_obj, term=context['current_term'],
        )['rows'][0],
        url_for=lambda s: reverse('gradebook:score_entry_student', args=[class_obj.pk, subject.pk, s.pk]),
        back_url=reverse('gradebook:score_entry_form', args=[class_obj.pk, subject.pk]) + '?view=table',
    ))
    context['student'] = student
    context['view_mode'] = 'student'
    context['score_tabs'] = SCORE_TABS

    return _render_score_area(request, 'gradebook/partials/score_form_student.html', context)


@login_required
@teacher_or_admin_required
def score_entry_form(request, class_id, subject_id):
    """Score entry form for a specific class/subject.

    OPTIMIZED: Uses select_related and builds lookup dict for O(1) score access.
    ?view=mobile renders the one-student view for the first enrolled student
    (old links; phones are no longer sent there automatically, since
    teachers enter one test for the whole class, not one student at a time).
    """
    # Get base context from shared helper (DRY)
    context = _get_score_entry_base_context(request, class_id, subject_id)
    students = context['students']
    assignments = context['assignments']

    if request.GET.get('view') == 'mobile' and students:
        return _render_student_score_view(request, context, students[0])

    class_obj, subject = context['class_obj'], context['subject']
    # Mark a test (phones) or the table; one student is score_entry_student
    context['view_mode'] = 'table' if score_layout(request) == 'student' else score_layout(request)
    context['score_tabs'] = SCORE_TABS
    context['sheet'] = build_score_sheet(
        subject, assignments, students,
        student_url=lambda s: reverse('gradebook:score_entry_student', args=[class_obj.pk, subject.pk, s.pk]),
        class_obj=class_obj, term=context['current_term'],
    )

    return _render_score_area(request, 'gradebook/partials/score_form.html', context)


@login_required
@teacher_or_admin_required
def score_entry_student(request, class_id, subject_id, student_id):
    """Mobile-optimized score entry for a single student.

    Shows all assignments for one student in a vertical card layout,
    optimized for touch input on mobile devices.
    """
    # Get base context from shared helper (DRY)
    context = _get_score_entry_base_context(request, class_id, subject_id)
    students = context['students']

    # Only students on this term's class list for the subject (which
    # respects subject enrollment, and last year's class for past terms).
    student = next((s for s in students if s.pk == student_id), None)
    if student is None:
        raise Http404("Student is not enrolled in this subject.")

    return _render_student_score_view(request, context, student)


@login_required
@teacher_or_admin_required
@ratelimit(key='user', rate='5000/h')
def score_save(request):
    """
    Save scores via HTMX with audit logging and detailed validation feedback.

    Every score box is its own save, so a teacher marking one test for a few
    classes makes hundreds in an evening: the limit (5000/hour per user)
    only stops runaway scripts, not marking.

    Returns detailed error information via HX-Trigger header so the frontend
    can display helpful feedback to teachers about validation issues.
    """
    if request.method != 'POST':
        return HttpResponse(status=405)

    student_id = request.POST.get('student_id', '')
    assignment_id = request.POST.get('assignment_id', '')
    points = request.POST.get('points', '').strip()

    if not all([student_id, assignment_id]):
        return _build_error_response(
            message="Missing required data",
            student_id=student_id,
            assignment_id=assignment_id,
            error_code='missing_data',
            hint="Please refresh the page and try again"
        )

    # Fetch student and assignment
    try:
        student = Student.objects.select_related('current_class').get(pk=student_id)
    except Student.DoesNotExist:
        return _build_error_response(
            message="Invalid request",
            student_id=student_id,
            assignment_id=assignment_id,
            error_code='invalid_request',
            hint="Please refresh the page and try again"
        )

    try:
        assignment = Assignment.objects.select_related('term', 'subject').get(pk=assignment_id)
    except Assignment.DoesNotExist:
        return _build_error_response(
            message="Invalid request",
            student_id=student_id,
            assignment_id=assignment_id,
            error_code='invalid_request',
            hint="Please refresh the page and try again"
        )

    # The score belongs to the assessment's term: check the student took the
    # subject in the class they were in then (last year's, for a past term).
    scope = scope_for_term(assignment.term)
    term_class = scope.class_of(student) if scope else None
    class_subject = ClassSubject.objects.filter(
        class_assigned=term_class,
        subject=assignment.subject
    ).first() if term_class else None
    if (not class_subject or assignment.class_assigned_id != term_class.pk
            or not scope.subject_students(class_subject).filter(pk=student.pk).exists()):
        return _build_error_response(
            message="Student is not enrolled in this subject",
            student_id=student_id,
            assignment_id=assignment_id,
            error_code='not_enrolled',
            hint="Ensure the student is enrolled in this subject for this term"
        )

    # Early check for authorization (before transaction)
    if not can_edit_scores(request.user, term_class, assignment.subject):
        return _build_error_response(
            message="Not authorized to edit scores for this subject",
            student_id=student_id,
            assignment_id=assignment_id,
            error_code='unauthorized',
            hint="Contact your administrator if you need access"
        )

    # Given after they left the school: not theirs (clearing is allowed)
    refusal = after_leaving_refusal(student, assignment) if points else None
    if refusal:
        return _build_error_response(
            message=refusal,
            student_id=student_id,
            assignment_id=assignment_id,
            error_code='left_school',
            hint="Clear the mark if it was entered by mistake"
        )

    # Left in a category set the class no longer uses (clearing is allowed)
    refusal = outside_set_refusal(assignment) if points else None
    if refusal:
        return _build_error_response(
            message=refusal,
            student_id=student_id,
            assignment_id=assignment_id,
            error_code='not_in_categories',
            hint="Move the assessment into one of the class's categories first"
        )

    refusal = scope.change_refusal(request.user)
    if refusal:
        return _build_error_response(
            message=refusal,
            student_id=student_id,
            assignment_id=assignment_id,
            error_code='grades_locked' if assignment.term.grades_locked else 'term_closed',
            hint="Scores for this term can't be changed right now"
        )

    # Get audit context
    client_ip = get_client_ip(request)
    user_agent = request.META.get('HTTP_USER_AGENT', '')[:255]

    # Get existing score for reverting on error
    existing_score = Score.objects.filter(student=student, assignment=assignment).first()
    old_value = existing_score.points if existing_score else None
    old_value_str = str(old_value) if old_value is not None else ''
    max_points = assignment.points_possible

    # Handle empty value (deletion)
    if points == '':
        try:
            with transaction.atomic():
                # Re-check grade lock inside transaction with row lock
                term = Term.objects.select_for_update().get(pk=assignment.term_id)
                if term.grades_locked:
                    return _build_error_response(
                        message="Grades are locked for this term",
                        student_id=student_id,
                        assignment_id=assignment_id,
                        old_value=old_value_str,
                        error_code='grades_locked',
                        hint="Contact admin to unlock grades if needed"
                    )

                if existing_score:
                    # Log deletion first
                    ScoreAuditLog.objects.create(
                        score=None,
                        student=student,
                        assignment=assignment,
                        user=request.user,
                        action='DELETE',
                        old_value=old_value,
                        new_value=None,
                        ip_address=client_ip,
                        user_agent=user_agent
                    )
                    existing_score.delete()

            # Success - return 200 with no error trigger
            return HttpResponse(status=200)

        except Exception as e:
            logger.error(f"Error deleting score for student {student_id}, assignment {assignment_id}: {e}")
            return _build_error_response(
                message="Error removing score",
                student_id=student_id,
                assignment_id=assignment_id,
                old_value=old_value_str,
                error_code='delete_error',
                hint="Please try again"
            )

    # Validate the score using our utility
    points_decimal, validation_error = validate_score(
        value=points,
        max_points=max_points,
        allow_empty=False
    )

    if validation_error:
        return _build_error_response(
            message=validation_error.message,
            student_id=student_id,
            assignment_id=assignment_id,
            old_value=old_value_str,
            error_code=validation_error.error_code,
            hint=validation_error.hint,
            max_value=float(max_points)
        )

    # Save score with transaction handling and race condition protection
    try:
        with transaction.atomic():
            # Re-check grade lock inside transaction with row lock to prevent race condition
            term = Term.objects.select_for_update().get(pk=assignment.term_id)
            if term.grades_locked:
                return _build_error_response(
                    message="Grades are locked for this term",
                    student_id=student_id,
                    assignment_id=assignment_id,
                    old_value=old_value_str,
                    error_code='grades_locked',
                    hint="Contact admin to unlock grades if needed"
                )

            score, created = Score.objects.update_or_create(
                student=student,
                assignment=assignment,
                defaults={'points': points_decimal}
            )

            # Log the change
            ScoreAuditLog.objects.create(
                score=score,
                student=student,
                assignment=assignment,
                user=request.user,
                action='CREATE' if created else 'UPDATE',
                old_value=old_value,
                new_value=points_decimal,
                ip_address=client_ip,
                user_agent=user_agent
            )

        # Success response
        return HttpResponse(status=200)

    except Exception as e:
        logger.error(f"Error saving score for student {student_id}, assignment {assignment_id}: {e}")
        return _build_error_response(
            message="Error saving score",
            student_id=student_id,
            assignment_id=assignment_id,
            old_value=old_value_str,
            error_code='save_error',
            hint="Please try again. If the problem persists, contact support."
        )


# ============ Score Feedback ============

@login_required
@teacher_or_admin_required
def score_feedback_save(request):
    """Save teacher feedback for a score via HTMX."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    student_id = request.POST.get('student_id', '')
    assignment_id = request.POST.get('assignment_id', '')
    feedback = request.POST.get('feedback', '').strip()
    if len(feedback) > 200:
        return HttpResponse('Feedback must be 200 characters or less', status=400)

    if not all([student_id, assignment_id]):
        return HttpResponse(status=400)

    try:
        score = Score.objects.select_related(
            'assignment__subject', 'student__current_class'
        ).get(student_id=student_id, assignment_id=assignment_id)
    except Score.DoesNotExist:
        return HttpResponse(status=404)

    # Check enrollment and authorization
    assignment = score.assignment
    student = score.student

    scope = scope_for_term(assignment.term)
    term_class = scope.class_of(student) if scope else None
    class_subject = ClassSubject.objects.filter(
        class_assigned=term_class,
        subject=assignment.subject
    ).first() if term_class else None
    if not class_subject or not scope.subject_students(class_subject).filter(pk=student.pk).exists():
        return HttpResponse('Student is not enrolled in this subject', status=403)

    if not can_edit_scores(request.user, term_class, assignment.subject):
        return HttpResponse(status=403)

    refusal = scope.change_refusal(request.user)
    if refusal:
        return HttpResponse(refusal, status=403)

    score.feedback = feedback
    score.save(update_fields=['feedback', 'updated_at'])
    return HttpResponse(status=200)


# ============ Score Audit History ============

@login_required
@admin_required
def score_audit_history(request, student_id, assignment_id):
    """View audit history for a specific score."""
    student = get_object_or_404(Student, pk=student_id)
    assignment = get_object_or_404(Assignment, pk=assignment_id)

    logs = ScoreAuditLog.objects.filter(
        student=student,
        assignment=assignment
    ).select_related('user').order_by('-created_at')[:config.AUDIT_LOG_DISPLAY_LIMIT]

    return render(request, 'gradebook/partials/score_audit_history.html', {
        'student': student,
        'assignment': assignment,
        'logs': logs,
    })


@login_required
@teacher_or_admin_required
def score_changes_list(request, class_id, subject_id):
    """View all score changes for a class/subject in the selected term."""
    scope = term_scope(request)
    current_term = scope.term if scope else None
    class_obj = get_object_or_404(Class, pk=class_id)
    subject = get_object_or_404(Subject, pk=subject_id)

    # This class's tests in this subject for the term
    assignments = Assignment.objects.filter(
        class_assigned=class_obj,
        subject=subject,
        term=current_term
    ).select_related('assessment_category')

    # Everyone in this class during the term
    students = scope.students(class_obj) if scope else Student.objects.none()

    # Get all score changes for these students and assignments
    logs = ScoreAuditLog.objects.filter(
        student__in=students,
        assignment__in=assignments
    ).select_related(
        'student', 'assignment', 'assignment__assessment_category', 'user'
    ).order_by('-created_at')[:100]  # Limit to last 100 changes

    return render(request, 'gradebook/partials/score_changes_list.html', {
        'class_obj': class_obj,
        'subject': subject,
        'current_term': current_term,
        'logs': logs,
    })


# ============ Assessments (score sheet columns) ============
#
# Added, changed and deleted from the score sheet itself: the "Add
# assessment" button and each column header open short forms above the
# table. Every answer is a message, plus the assignmentsChanged event that
# reloads the table when something changed.

def _inline_message(message, kind='error', changed=None):
    """``changed``: the (class, subject) whose tests changed, to reload its sheet."""
    response = HttpResponse(status=204)
    trigger = {'showToast': {'message': message, 'type': kind}}
    if changed is not None:
        class_obj, subject = changed
        trigger['assignmentsChanged'] = {'class_id': class_obj.pk, 'subject_id': subject.pk}
    response['HX-Trigger'] = json.dumps(trigger)
    return response


def _category_options(class_obj, subject, term, moving=None):
    """
    Active categories for a select, with how many tests each has for this
    class's subject this term. A category at its limit is shown disabled ("Full") -
    the views re-check, this just shows why it can't be picked. ``moving``
    is an assessment being moved, whose own category stays selectable.
    """
    from django.db.models import Count

    counts = dict(
        Assignment.objects.filter(class_assigned=class_obj, subject=subject, term=term)
        .values('assessment_category').annotate(n=Count('id'))
        .values_list('assessment_category', 'n')
    )
    options = []
    # The class's categories (its set: gradebook.categories). The
    # assessment's own category is always listed, even if it has since been
    # deactivated: otherwise the form would quietly post another one.
    own_id = moving.assessment_category_id if moving is not None else None
    class_set = set_for(class_obj, term)
    for cat in categories_for(class_obj, term, include=[own_id] if own_id else ()):
        if not cat.is_active and cat.pk != own_id:
            continue  # retired, with tests still in it: not offered for new ones
        count = counts.get(cat.pk, 0)
        own = moving is not None and moving.assessment_category_id == cat.pk
        at_limit = cat.max_assessments > 0 and count >= cat.max_assessments and not own
        if cat.max_assessments > 0:
            label = f"{cat.name} ({count}/{cat.max_assessments})" + (' - Full' if at_limit else '')
        else:
            label = f"{cat.name} ({count})" if count else cat.name
        if not cat.is_active:
            label += ' - no longer used'
        if cat.category_set_id != class_set.pk:
            label += " - not this class's"
        attrs = {}
        if cat.default_max_marks is not None:
            attrs['data-default-marks'] = str(cat.default_max_marks)
        if at_limit:
            attrs['disabled'] = 'disabled'
        options.append({'value': cat.pk, 'label': label, 'attrs': attrs, 'selected': own})
    return options


def _other_set_message(category, class_obj):
    """Why an assessment in ``category`` can't be in ``class_obj`` this term."""
    return (
        f'"{category.name}" isn\'t one of {class_obj}\'s assessment categories this term. '
        'Choose one of the categories listed.'
    )


def _over_limit(category, class_obj, subject, term):
    """Why ``category`` can't take another test for this class's subject this term, or ''."""
    if (category.max_assessments > 0
            and category.get_assessment_count(class_obj, subject, term) >= category.max_assessments):
        limit_word = 'assessment' if category.max_assessments == 1 else 'assessments'
        return (
            f'"{category.name}" already has the maximum of {category.max_assessments} '
            f'{limit_word} allowed for {class_obj} {subject.name} this term.'
        )
    return ''


def _assessment_name(category, class_obj, subject, term, day, exclude=None):
    """Names like "CA (Jan 10)", numbered "CA (Jan 10) 2" when taken."""
    label = category.short_name if len(category.short_name) <= 6 else category.name
    base = f"{label} ({day.strftime('%b %d')})"
    taken = set(
        Assignment.objects.filter(
            assessment_category=category, class_assigned=class_obj, subject=subject, term=term,
        ).exclude(pk=getattr(exclude, 'pk', None)).values_list('name', flat=True)
    )
    name, counter = base, 2
    while name in taken:
        name = f"{base} {counter}"
        counter += 1
    return name


def _record_id(value):
    """A posted subject id as an int, or None when it isn't a number (filters then match nothing)."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _category_id(value):
    """A posted category id (categories have UUID keys), or None when it isn't one."""
    import uuid
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _parse_points(value):
    """(Decimal, '') or (None, why)."""
    try:
        points = Decimal(value)
    except Exception:
        return None, 'Invalid marks value'
    if points < 1 or points > 9999:
        return None, 'Marks must be between 1 and 9999'
    return points, ''


def _parse_day(value):
    from datetime import datetime
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except ValueError:
        return None


def _assessment_refusal(user, class_obj, subject, term):
    """Why ``user`` can't add/change/delete this class's tests in ``subject`` for ``term``, or ''."""
    scope = scope_for_term(term)
    if scope is not None:
        refusal = scope.change_refusal(user)
        if refusal:
            return refusal
    if is_school_admin(user):
        return ''
    teacher = getattr(user, 'teacher_profile', None)
    if not teacher or not ClassSubject.objects.filter(
        class_assigned=class_obj, subject=subject, teacher=teacher,
    ).exists():
        return f'You are not assigned to teach {subject.name} in {class_obj}.'
    return ''


def add_assessment_context(class_obj, subject, term, assignments=()):
    """
    What the score sheet's assessment forms need: the choices for adding
    one and, for each existing assessment, how many scores it has (shown
    before deleting it) and, for admins, the categories it can move to.
    """
    from django.db.models import Count
    from django.utils import timezone

    if class_obj is None or subject is None or term is None:
        return {}
    counts = dict(
        Score.objects.filter(assignment__in=assignments)
        .values('assignment').annotate(n=Count('id')).values_list('assignment', 'n')
    ) if assignments else {}
    for a in assignments:
        a.score_count = counts.get(a.pk, 0)
        a.category_options = _category_options(class_obj, subject, term, moving=a)
    today = timezone.localdate()
    in_term = term.start_date <= today <= term.end_date
    return {
        'new_assessment_categories': _category_options(class_obj, subject, term),
        # Today, or the nearest day of the term when working on another term
        'new_assessment_date': today if in_term else (term.start_date if today < term.start_date else term.end_date),
    }


@login_required
@teacher_or_admin_required
def assignment_create(request):
    """Add an assessment for the term being worked on; named from its category and day."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    scope = term_scope(request)
    if scope is None:
        return _inline_message('No current term set')
    term = scope.term
    subject = Subject.objects.filter(pk=_record_id(request.POST.get('subject_id'))).first()
    class_obj = Class.objects.filter(pk=_record_id(request.POST.get('class_id'))).first()
    if subject is None or class_obj is None:
        return _inline_message('Missing required fields')

    refusal = _assessment_refusal(request.user, class_obj, subject, term)
    if refusal:
        return _inline_message(refusal)

    day = _parse_day(request.POST.get('date', '').strip())
    if not request.POST.get('category_id') or day is None:
        return _inline_message('Choose a category and the date it was given.')

    # select_for_update + the limit check through the create in one
    # transaction closes a race where two submissions (a double-tap, or two
    # teachers on the same subject) both pass a category at its limit.
    with transaction.atomic():
        category = AssessmentCategory.objects.select_for_update().filter(
            pk=_category_id(request.POST['category_id']), is_active=True,
        ).first()
        if category is None:
            return _inline_message('Choose a category and the date it was given.')
        if category.category_set_id != set_for(class_obj, term).pk:
            return _inline_message(_other_set_message(category, class_obj))
        over = _over_limit(category, class_obj, subject, term)
        if over:
            return _inline_message(over)

        # Blank marks fall back to the category's usual marks (the form
        # pre-fills them, but a teacher could clear the field).
        marks = request.POST.get('points_possible', '').strip()
        if not marks and category.default_max_marks is not None:
            marks = str(category.default_max_marks)
        points, why = _parse_points(marks or '100')
        if why:
            return _inline_message(why)

        name = _assessment_name(category, class_obj, subject, term, day)
        Assignment.objects.create(
            assessment_category=category, class_assigned=class_obj, subject=subject, term=term,
            name=name, points_possible=points, date=day,
        )

    return _inline_message(f'Added {name}', 'success', (class_obj, subject))


@login_required
@teacher_or_admin_required
def assignment_edit(request, pk):
    """
    Change an assessment's day or marks; admins can also move it to another
    category. The name follows the category and day.
    """
    if request.method != 'POST':
        return HttpResponse(status=405)

    assignment = get_object_or_404(
        Assignment.objects.select_related('subject', 'term', 'assessment_category', 'class_assigned'), pk=pk,
    )
    subject, term, class_obj = assignment.subject, assignment.term, assignment.class_assigned
    refusal = _assessment_refusal(request.user, class_obj, subject, term)
    if refusal:
        return _inline_message(refusal)

    day = _parse_day(request.POST.get('date', '').strip()) if request.POST.get('date') else assignment.date
    if day is None:
        return _inline_message('Invalid date')

    marks = request.POST.get('points_possible', '').strip()
    points = assignment.points_possible
    if marks:
        points, why = _parse_points(marks)
        if why:
            return _inline_message(why)
        highest = Score.objects.filter(assignment=assignment).aggregate(m=Max('points'))['m']
        if highest is not None and highest > points:
            return _inline_message(
                f"A student already has {highest:g} on this assessment, "
                f"so its total marks can't be less than that."
            )

    with transaction.atomic():
        category = assignment.assessment_category
        new_category_id = request.POST.get('category_id')
        if new_category_id and str(new_category_id) != str(category.pk):
            if not is_school_admin(request.user):
                return _inline_message('Only an admin can move an assessment to another category.')
            # Moving in must respect the new category's limit, like adding.
            category = AssessmentCategory.objects.select_for_update().filter(
                pk=_category_id(new_category_id), is_active=True,
            ).first()
            if category is None:
                return _inline_message('Choose a category.')
            if category.category_set_id != set_for(class_obj, term).pk:
                return _inline_message(_other_set_message(category, class_obj))
            over = _over_limit(category, class_obj, subject, term)
            if over:
                return _inline_message(over)

        renamed = category.pk != assignment.assessment_category_id or day != assignment.date
        totals_change = (
            category.pk != assignment.assessment_category_id or points != assignment.points_possible
        )
        assignment.assessment_category = category
        assignment.date = day
        assignment.points_possible = points
        if renamed:
            assignment.name = _assessment_name(category, class_obj, subject, term, day, exclude=assignment)
        assignment.save()
        if totals_change:
            mark_changed([class_obj.pk], term)

    return _inline_message(f'Updated {assignment.name}', 'success', (class_obj, subject))


@login_required
@teacher_or_admin_required
def assignment_delete(request, pk):
    """
    Delete an assessment added by mistake or for practice - only while no
    marks are entered on it, for admins too: marks are cleared on the score
    sheet first, so deleting never takes marks with it.
    """
    if request.method != 'POST':
        return HttpResponse(status=405)

    assignment = get_object_or_404(Assignment.objects.select_related('subject', 'term', 'class_assigned'), pk=pk)
    subject, class_obj = assignment.subject, assignment.class_assigned
    refusal = _assessment_refusal(request.user, class_obj, subject, assignment.term)
    if refusal:
        return _inline_message(refusal)

    score_count = Score.objects.filter(assignment=assignment).count()
    if score_count:
        return _inline_message(
            f'{assignment.name} has {score_count} mark{"s" if score_count != 1 else ""} entered. '
            'Clear them on the score sheet first, then delete it.'
        )

    name = assignment.name
    assignment.delete()
    return _inline_message(f'Deleted {name}', 'success', (class_obj, subject))
