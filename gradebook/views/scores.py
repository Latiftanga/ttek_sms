from collections import defaultdict
from decimal import Decimal
import json
import logging

from django.shortcuts import render, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.db import transaction

from .base import (
    teacher_or_admin_required, htmx_render, is_school_admin,
    can_edit_scores, get_client_ip, admin_required, ratelimit
)
from ..models import (
    AssessmentCategory, Assignment, Score, ScoreAuditLog
)
from ..utils import validate_score
from .. import config
from ..term_scope import scope_for_term, term_scope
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

    # Get assignments for this subject/term
    assignments = list(Assignment.objects.filter(
        subject=subject,
        term=current_term
    ).select_related('assessment_category').order_by('assessment_category__order', 'name'))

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
        **add_assessment_context(subject, current_term),
    }


# ============ Score Entry ============

@login_required
def score_entry(request):
    """Score entry page - select class and subject."""
    scope = term_scope(request)
    current_term = scope.term if scope else None
    user = request.user

    # Filter classes based on user role
    if is_school_admin(user):
        # Admins see all classes
        classes = Class.objects.filter(is_active=True).order_by('level_number', 'name')
    elif getattr(user, 'is_teacher', False) and hasattr(user, 'teacher_profile'):
        # Teachers see only classes they're assigned to
        teacher = user.teacher_profile
        assigned_class_ids = ClassSubject.objects.filter(
            teacher=teacher
        ).values_list('class_assigned_id', flat=True).distinct()
        classes = Class.objects.filter(
            id__in=assigned_class_ids,
            is_active=True
        ).order_by('level_number', 'name')
    else:
        classes = Class.objects.none()

    class_options = [(c.pk, c.name) for c in classes]

    context = {
        'current_term': current_term,
        'classes': classes,
        'class_options': class_options,
        'subject_options': [],
        'is_admin': is_school_admin(request.user),
        # Navigation
        'breadcrumbs': [
            {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
            {'label': 'Gradebook', 'url': '/gradebook/'},
            {'label': 'Score Entry'},
        ],
    }

    return htmx_render(
        request,
        'gradebook/score_entry.html',
        'gradebook/partials/score_entry_content.html',
        context
    )


def _render_student_score_view(request, context, student):
    """
    Shared rendering for the per-student card layout ("Student View").
    Called both for an explicit student pick (score_entry_student) and as
    the auto mobile default (score_entry_form, first enrolled student).
    """
    students = context['students']
    assignments = context['assignments']

    # Find current student index for prev/next navigation
    current_index = next((i for i, s in enumerate(students) if s.id == student.id), 0)
    prev_student = students[current_index - 1] if current_index > 0 else None
    next_student = students[current_index + 1] if current_index < len(students) - 1 else None

    # Get existing scores and feedback for this student
    scores_dict = {}
    feedback_dict = {}
    for score in Score.objects.filter(
        student=student,
        assignment__in=assignments
    ).only('assignment_id', 'points', 'feedback'):
        scores_dict[score.assignment_id] = score.points
        if score.feedback:
            feedback_dict[score.assignment_id] = score.feedback

    # Group assignments by category for better mobile display
    assignments_by_category = defaultdict(list)
    for assignment in assignments:
        assignments_by_category[assignment.assessment_category].append(assignment)

    # Score progress: filled / total assignments
    total_assignments = len(assignments)
    filled_scores = len(scores_dict)

    # Add student-view specific context
    context['student'] = student
    context['current_index'] = current_index
    context['prev_student'] = prev_student
    context['next_student'] = next_student
    context['assignments_by_category'] = dict(assignments_by_category)
    context['scores_dict'] = scores_dict
    context['feedback_dict'] = feedback_dict
    context['total_assignments'] = total_assignments
    context['filled_scores'] = filled_scores

    return htmx_render(
        request,
        'gradebook/score_entry_student.html',
        'gradebook/partials/score_form_student.html',
        context
    )


@login_required
@teacher_or_admin_required
def score_entry_form(request, class_id, subject_id):
    """Score entry form for a specific class/subject.

    OPTIMIZED: Uses select_related and builds lookup dict for O(1) score access.
    The table is responsive (sticky columns, compact sizing on small screens),
    but on narrow screens the client requests the per-student card view
    instead (?view=mobile) - this renders that view for the first enrolled
    student with no extra round-trip, since the student list is already
    loaded below either way.
    """
    # Get base context from shared helper (DRY)
    context = _get_score_entry_base_context(request, class_id, subject_id)
    students = context['students']
    assignments = context['assignments']

    if request.GET.get('view') == 'mobile' and students:
        return _render_student_score_view(request, context, students[0])

    # Get existing scores in single query - build nested dict for O(1) template lookup
    # Structure: {student_id: {assignment_id: points}}
    scores_dict = defaultdict(dict)
    if students and assignments:
        student_ids = [s.id for s in students]
        assignment_ids = [a.id for a in assignments]
        for score in Score.objects.filter(
            student_id__in=student_ids,
            assignment_id__in=assignment_ids
        ).only('student_id', 'assignment_id', 'points'):
            scores_dict[score.student_id][score.assignment_id] = score.points

    context['scores_dict'] = dict(scores_dict)  # Convert to regular dict for template

    return htmx_render(
        request,
        'gradebook/score_form.html',
        'gradebook/partials/score_form.html',
        context
    )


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
@ratelimit(key='user', rate='200/h')
def score_save(request):
    """
    Save scores via HTMX with audit logging and detailed validation feedback.

    Rate limited to 200 requests/hour per user.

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
    if not class_subject or not scope.subject_students(class_subject).filter(pk=student.pk).exists():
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

    # Get all assignments for this subject in current term
    assignments = Assignment.objects.filter(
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


# ============ Assignments ============

def _get_assignments_context(subject, term, error=None):
    """Helper to build consistent context for assignments list."""
    from django.db.models import Count

    assigns = Assignment.objects.filter(
        subject=subject,
        term=term
    ).select_related('assessment_category').order_by('assessment_category__order', '-date', 'name')

    categories = AssessmentCategory.objects.filter(is_active=True).order_by('order')

    # Get assignment counts per category for this subject/term
    category_counts = dict(
        Assignment.objects.filter(
            subject=subject,
            term=term
        ).values('assessment_category').annotate(
            count=Count('id')
        ).values_list('assessment_category', 'count')
    )

    # Add count to each category
    categories_with_counts = []
    for cat in categories:
        count = category_counts.get(cat.pk, 0)
        categories_with_counts.append({
            'obj': cat,
            'count': count,
        })

    # Categories already at their max_assessments limit are shown disabled
    # (rather than just left out) so a teacher can see why a category isn't
    # pickable instead of wondering where it went - this is the proactive
    # side of preventing the "one assignment per category" mistake; the
    # server-side check in assignment_create is what actually enforces it.
    category_options = []
    for cat in categories_with_counts:
        obj = cat['obj']
        count = cat['count']
        at_limit = obj.max_assessments > 0 and count >= obj.max_assessments
        if obj.max_assessments > 0:
            label = f"{obj.name} ({count}/{obj.max_assessments})"
            if at_limit:
                label += ' - Full'
        else:
            label = f"{obj.name} ({count})" if count > 0 else obj.name
        opt = {'value': obj.pk, 'label': label}
        attrs = {}
        if obj.default_max_marks is not None:
            attrs['data-default-marks'] = str(obj.default_max_marks)
        if at_limit:
            attrs['disabled'] = 'disabled'
        if attrs:
            opt['attrs'] = attrs
        category_options.append(opt)

    return {
        'subject': subject,
        'assignments': assigns,
        'categories': categories_with_counts,
        'category_options': category_options,
        'current_term': term,
        'error': error,
    }


def add_assessment_context(subject, term):
    """Choices for the "+" (add assessment) beside a score table."""
    from django.utils import timezone

    if subject is None or term is None:
        return {}
    today = timezone.localdate()
    in_term = term.start_date <= today <= term.end_date
    return {
        'new_assessment_categories': _get_assignments_context(subject, term)['category_options'],
        # Today, or the nearest day of the term when working on another term
        'new_assessment_date': today if in_term else (term.start_date if today < term.start_date else term.end_date),
    }


@login_required
@teacher_or_admin_required
def assignments(request, subject_id):
    """List assignments for a subject in the selected term."""
    scope = term_scope(request)
    current_term = scope.term if scope else None
    subject = get_object_or_404(Subject, pk=subject_id)

    context = _get_assignments_context(subject, current_term)
    return render(request, 'gradebook/partials/assignments_list.html', context)


@login_required
@teacher_or_admin_required
def assignment_create(request):
    """Create a new assignment with auto-generated name based on category."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    scope = term_scope(request)
    if scope is None:
        return HttpResponse('No current term set', status=400)
    current_term = scope.term

    subject_id = request.POST.get('subject_id')
    subject = get_object_or_404(Subject, pk=subject_id) if subject_id else None
    # From the "+" beside the score table rather than the assignments dialog:
    # answer with a toast (and a table refresh on success) instead of the list.
    inline = request.POST.get('inline') == '1'

    def _error(message, status=200):
        if inline:
            response = HttpResponse(status=204)
            response['HX-Trigger'] = json.dumps({'showToast': {'message': message, 'type': 'error'}})
            return response
        # Re-render the list with the error inline instead of a bare 400/403
        # response - htmx only surfaces a toast for 5xx responses (see
        # htmx:responseError in base.html), so a plain error status here
        # would fail the submission with no visible feedback at all, the
        # same silent-failure shape as the attendance save bug fixed
        # earlier. subject may be None if subject_id itself was missing/
        # invalid, in which case there's no list to re-render into - only
        # that one case still needs a bare response.
        if subject is None:
            return HttpResponse(message, status=400)
        context = _get_assignments_context(subject, current_term, error=message)
        return render(request, 'gradebook/partials/assignments_list.html', context, status=status)

    if subject is None:
        return _error('Missing required fields')

    if current_term.grades_locked and not is_school_admin(request.user):
        return _error('Grades are locked for this term')
    if not scope.can_change(request.user):
        return _error(scope.change_refusal(request.user))

    category_id = request.POST.get('category_id')
    date_str = request.POST.get('date', '').strip()
    points_possible = request.POST.get('points_possible', '100')

    if not all([category_id, date_str]):
        return _error('Missing required fields')

    # Parse date
    from datetime import datetime
    try:
        assignment_date = datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        return _error('Invalid date format')

    # select_for_update + wrapping the max_assessments check through the
    # create in one transaction closes a race where two concurrent
    # submissions (e.g. a double-tap, or two teachers on the same subject)
    # both read the same existing_count before either commits, letting both
    # past a category already at its limit.
    with transaction.atomic():
        category = get_object_or_404(
            AssessmentCategory.objects.select_for_update(), pk=category_id
        )

        # Enforce max_assessments (single-vs-multiple-assignments-per-category) -
        # the option for an at-limit category is already shown disabled in the
        # dropdown, but that's a UI nicety, not the actual guard - re-check here
        # since the request could be replayed/tampered with a disabled option's
        # value regardless.
        if category.max_assessments > 0:
            existing_count = category.get_assessment_count(subject, current_term)
            if existing_count >= category.max_assessments:
                limit_word = 'assignment' if category.max_assessments == 1 else 'assignments'
                return _error(
                    f'"{category.name}" already has the maximum of {category.max_assessments} '
                    f'{limit_word} allowed for {subject.name} this term.'
                )

        # Auto-generate name: "CA (Jan 10)", "EXAM (Feb 15)"
        # If collision (same category+date), append number: "CA (Jan 10) 2"
        category_label = category.short_name if len(category.short_name) <= 6 else category.name
        date_display = assignment_date.strftime('%b %d')
        base_name = f"{category_label} ({date_display})"
        name = base_name
        counter = 2
        while Assignment.objects.filter(
            assessment_category=category,
            subject=subject,
            term=current_term,
            name=name
        ).exists():
            name = f"{base_name} {counter}"
            counter += 1
            if counter > 100:
                return _error('Too many assignments with the same name')

        # Falls back to the category's default marks when the field was left
        # blank - the input still pre-fills client-side via JS, but a teacher
        # could clear it, and this keeps the same default authoritative
        # server-side rather than silently rejecting an empty submission.
        if not points_possible.strip() and category.default_max_marks is not None:
            points_possible = str(category.default_max_marks)

        try:
            points = Decimal(points_possible)
            if points < 1 or points > 9999:
                return _error('Points must be between 1 and 9999')
        except Exception:
            return _error('Invalid points value')

        Assignment.objects.create(
            assessment_category=category,
            subject=subject,
            term=current_term,
            name=name,
            points_possible=points,
            date=assignment_date,
        )

    if inline:
        response = HttpResponse(status=204)
        response['HX-Trigger'] = json.dumps({
            'assignmentsChanged': {'subject_id': subject.pk},
            'showToast': {'message': f'Added {name}', 'type': 'success'},
        })
        return response

    # Return updated assignments list
    context = _get_assignments_context(subject, current_term)
    response = render(request, 'gradebook/partials/assignments_list.html', context)
    response['HX-Trigger'] = '{"assignmentsChanged": {"subject_id": %d}}' % subject.pk
    return response


@login_required
@teacher_or_admin_required
def assignment_edit(request, pk):
    """Edit an assignment."""
    assignment = get_object_or_404(Assignment.objects.select_related('subject', 'term', 'assessment_category'), pk=pk)
    subject = assignment.subject
    current_term = assignment.term

    is_admin = is_school_admin(request.user)

    if current_term.grades_locked and not is_admin:
        return HttpResponse('Grades are locked for this term', status=403)
    edit_scope = scope_for_term(current_term)
    if edit_scope and not edit_scope.can_change(request.user):
        return HttpResponse(edit_scope.change_refusal(request.user), status=403)

    # Verify teacher is assigned to this subject in at least one class
    if not is_admin:
        teacher = getattr(request.user, 'teacher_profile', None)
        if not teacher or not ClassSubject.objects.filter(subject=subject, teacher=teacher).exists():
            return HttpResponse("Not authorized to edit this assignment", status=403)

    if request.method == 'POST':
        date_str = request.POST.get('date', '').strip()
        points_possible = request.POST.get('points_possible', '').strip()

        # Parse date if provided
        if date_str:
            from datetime import datetime
            try:
                assignment.date = datetime.strptime(date_str, '%Y-%m-%d').date()
            except ValueError:
                return HttpResponse('Invalid date format', status=400)

        # All users can update points_possible
        if points_possible:
            try:
                points = Decimal(points_possible)
                if points < 1 or points > 9999:
                    return HttpResponse('Points must be between 1 and 9999', status=400)
            except Exception:
                return HttpResponse('Invalid points value', status=400)
            assignment.points_possible = points

        # Admins can also edit name and category
        if is_admin:
            name = request.POST.get('name', '').strip()
            category_id = request.POST.get('category_id')

            if not name:
                return HttpResponse('Name is required', status=400)

            assignment.name = name
            if category_id and str(category_id) != str(assignment.assessment_category_id):
                # Reassigning into a different category can push it over its
                # own max_assessments cap - assignment_create enforces this
                # on creation, but moving an existing assignment in via edit
                # bypassed it entirely. select_for_update + atomic closes the
                # same check-then-create race described there.
                with transaction.atomic():
                    category = get_object_or_404(
                        AssessmentCategory.objects.select_for_update(), pk=category_id
                    )
                    if category.max_assessments > 0:
                        existing_count = category.get_assessment_count(subject, current_term)
                        if existing_count >= category.max_assessments:
                            limit_word = 'assignment' if category.max_assessments == 1 else 'assignments'
                            return HttpResponse(
                                f'"{category.name}" already has the maximum of {category.max_assessments} '
                                f'{limit_word} allowed for {subject.name} this term.',
                                status=400
                            )
                    assignment.assessment_category = category

        assignment.save()

        # Return updated assignments list
        context = _get_assignments_context(subject, current_term)
        response = render(request, 'gradebook/partials/assignments_list.html', context)
        response['HX-Trigger'] = '{"assignmentsChanged": {"subject_id": %d}}' % subject.pk
        return response

    # GET request - return edit form
    categories = AssessmentCategory.objects.filter(is_active=True).order_by('order')
    category_options = [(cat.pk, cat.name) for cat in categories]
    return render(request, 'gradebook/partials/assignment_edit_form.html', {
        'assignment': assignment,
        'categories': categories,
        'category_options': category_options,
        'selected_category_pk': str(assignment.assessment_category.pk),
        'assignment_date_str': assignment.date.strftime('%Y-%m-%d') if assignment.date else '',
        'is_admin': is_admin,
    })


@login_required
@teacher_or_admin_required
def assignment_delete(request, pk):
    """Delete an assignment and all associated scores."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    assignment = get_object_or_404(Assignment, pk=pk)
    subject = assignment.subject
    current_term = assignment.term

    # Only admins or the assigned teacher can delete assignments
    is_admin = is_school_admin(request.user)

    if current_term.grades_locked and not is_admin:
        return HttpResponse('Grades are locked for this term', status=403)
    edit_scope = scope_for_term(current_term)
    if edit_scope and not edit_scope.can_change(request.user):
        return HttpResponse(edit_scope.change_refusal(request.user), status=403)
    if not is_admin:
        teacher = getattr(request.user, 'teacher_profile', None)
        if not teacher or not ClassSubject.objects.filter(subject=subject, teacher=teacher).exists():
            return HttpResponse("Not authorized to delete this assignment", status=403)

    # Check for existing scores (they will be cascade deleted)
    score_count = Score.objects.filter(assignment=assignment).count()
    if score_count > 0:
        logger.warning(
            f"Assignment '{assignment.name}' deleted by {request.user}. "
            f"{score_count} scores were cascade deleted."
        )

    assignment.delete()

    # Return updated assignments list
    context = _get_assignments_context(subject, current_term)
    response = render(request, 'gradebook/partials/assignments_list.html', context)
    response['HX-Trigger'] = '{"assignmentsChanged": {"subject_id": %d}}' % subject.pk
    return response