from collections import Counter
import logging
import json

from django.shortcuts import render, get_object_or_404
from django.urls import reverse
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpResponse, JsonResponse
from django.db.models import OuterRef, Subquery
from django.db import IntegrityError
from django.conf import settings
from django.core.cache import cache

from django.utils import timezone

from .base import (
    htmx_render, is_school_admin, teacher_or_admin_required, toast_redirect
)
from core.utils import admin_required
from ..staleness import needs_recalculation
from ..models import (
    GradingSystem,
    SubjectTermGrade, TermReport,
    ReportDistributionLog,
)
from ..utils import get_school_context, build_result_columns
from ..term_scope import (
    left_without_report_card, parse_term_id, report_class, scope_for_term, term_scope, without_report_card,
)
from academics.models import Class
from students.models import Student, Enrollment
from core.models import SchoolSettings, Term


logger = logging.getLogger(__name__)

# Whose report cards are sent to parents: students at the school, and a
# final class's students after they graduate (their last report card).
REPORT_RECIPIENT_STATUSES = ('active', 'graduated')


def _get_cached_grading_system():
    """Return the active grading system, cached for 5 minutes."""
    cache_key = 'active_grading_system'
    grading_system = cache.get(cache_key)
    if grading_system is None:
        grading_system = GradingSystem.objects.filter(
            is_active=True
        ).prefetch_related('scales').first()
        if grading_system:
            cache.set(cache_key, grading_system, timeout=300)
    return grading_system


def _report_scope(request):
    """
    (term, scope) for a report page: an explicit ?term= (a link to one
    term's report) wins, else the term the user is working on. scope is
    None only when the school has no current term.
    """
    if request.GET.get('term'):
        term = get_object_or_404(Term, pk=parse_term_id(request.GET['term']))
        return term, scope_for_term(term)
    scope = term_scope(request)
    return (scope.term if scope else None), scope


def _is_form_teacher_of(user, scope, student):
    """Is ``user`` the form teacher of the class ``student`` was in during the term?"""
    teacher = getattr(user, 'teacher_profile', None)
    if not (getattr(user, 'is_teacher', False) and teacher):
        return False
    term_class = scope.class_of(student) if scope else student.current_class
    return bool(term_class) and term_class.class_teacher_id == teacher.pk


def _get_student_report_data(student, current_term):
    """Shared helper to build report card data for a student.

    Returns dict with subject_grades, core_grades, elective_grades,
    term_report, grade_summary, categories, grading_system, show_core_elective.
    """
    subject_grades = list(SubjectTermGrade.objects.filter(
        student=student, term=current_term
    ).select_related('subject').order_by('-subject__is_core', 'subject__name'))

    school_ctx = get_school_context()
    school = school_ctx.get('school')
    term_class, term_class_teacher = report_class(student, current_term)
    is_shs_class = term_class and term_class.level_type == 'shs'

    if school:
        show_core_elective = school.education_system == 'shs' or (school.has_shs_levels and is_shs_class)
    else:
        show_core_elective = is_shs_class

    if show_core_elective:
        core_grades = [sg for sg in subject_grades if sg.subject.is_core]
        elective_grades = [sg for sg in subject_grades if not sg.subject.is_core]
    else:
        core_grades = []
        elective_grades = []

    term_report = TermReport.objects.filter(
        student=student, term=current_term
    ).first()

    grade_summary = dict(Counter(sg.grade for sg in subject_grades if sg.grade))

    # Marks columns as this term was calculated (sets grade.result_scores)
    categories = build_result_columns(subject_grades)

    grading_system = _get_cached_grading_system()

    return {
        'subject_grades': subject_grades,
        'core_grades': core_grades,
        'elective_grades': elective_grades,
        'term_report': term_report,
        'grade_summary': grade_summary,
        'categories': categories,
        'grading_system': grading_system,
        'is_shs': show_core_elective,
        'school': school,
        'term_class': term_class,
        'term_class_teacher': term_class_teacher,
    }


# ============ Report Cards ============

@login_required
def report_cards(request):
    """Report cards page - select class/term.

    OPTIMIZED: Uses dict lookup for O(1) report access per student.

    For teachers: Only show classes where they are the form master (class_teacher).
    For admins: Show all classes. Admins can also filter by student status to view
    transcripts for past students (graduated, withdrawn, etc.).
    """
    scope = term_scope(request)
    current_term = scope.term if scope else None
    user = request.user
    is_admin = is_school_admin(user)

    # Filter classes based on user role
    if is_admin:
        # Admins see all classes
        classes = Class.objects.filter(is_active=True).only(
            'id', 'name', 'level_number'
        ).order_by('level_number', 'name')
    elif getattr(user, 'is_teacher', False) and hasattr(user, 'teacher_profile'):
        # Teachers only see classes where they are the form master
        teacher = user.teacher_profile
        classes = Class.objects.filter(
            class_teacher=teacher,
            is_active=True
        ).only(
            'id', 'name', 'level_number'
        ).order_by('level_number', 'name')
    else:
        classes = Class.objects.none()

    # Get filters
    class_id = request.GET.get('class')
    status_filter = request.GET.get('status', 'active')  # Default to active
    students = []
    left_without_card = []
    class_obj = None

    if class_id:
        class_obj = get_object_or_404(Class, pk=class_id)

        # Verify teacher has permission to view this class
        if not is_admin:
            if getattr(user, 'is_teacher', False) and hasattr(user, 'teacher_profile'):
                teacher = user.teacher_profile
                if class_obj.class_teacher != teacher:
                    return toast_redirect(
                        request, 'You can only view reports for classes you are the form master of.',
                        'gradebook:reports'
                    )
            else:
                return toast_redirect(
                    request, 'You do not have permission to view reports.', 'core:index'
                )

        if status_filter == 'active' and scope:
            # Everyone in the class during the selected term - the same list
            # as score entry and the attendance register - including anyone
            # who has left since (marked as such). For classes with subject
            # enrollments (SHS), leave out students taking no subjects.
            # Anyone who left during the term gets no report card unless
            # one was given (listed apart, to give one).
            qs = scope.report_students_taking_subjects(class_obj)
            left = without_report_card(class_obj, current_term)
            left_without_card = [
                {'student': student, 'last_day': left[student.pk]}
                for student in Student.objects.filter(pk__in=list(left)).order_by('last_name', 'first_name')
            ]

            students = list(qs.only(
                'id', 'first_name', 'last_name', 'admission_number', 'status'
            ).order_by('last_name', 'first_name'))
        elif is_admin:
            # Non-active students (graduated, etc.): find via enrollment history
            # Get student IDs who were enrolled in this class with the selected status
            student_ids = Enrollment.objects.filter(
                class_assigned=class_obj,
                student__status=status_filter
            ).values_list('student_id', flat=True).distinct()

            students = list(Student.objects.filter(
                pk__in=student_ids,
                status=status_filter
            ).only(
                'id', 'first_name', 'last_name', 'admission_number', 'status'
            ).order_by('last_name', 'first_name'))

        if students:
            # Get term reports in single query - O(1) lookup per student
            student_ids = [s.id for s in students]
            reports = {
                r.student_id: r
                for r in TermReport.objects.filter(
                    student_id__in=student_ids,
                    term=current_term
                ).only(
                    'id', 'student_id', 'average', 'position', 'out_of',
                    'subjects_passed', 'subjects_failed', 'aggregate'
                )
            }
            for s in students:
                s.term_report = reports.get(s.id)

    class_options = [(c.pk, c.name) for c in classes]
    selected_class_pk = str(class_obj.pk) if class_obj else ''

    reports_url = reverse('gradebook:reports')
    htmx_attrs = {
        'hx-get': reports_url,
        'hx-target': '#main-content',
        'hx-push-url': 'true',
        'hx-include': '#reports-filter-form',
    }

    context = {
        'current_term': current_term,
        'classes': classes,
        'class_options': class_options,
        'selected_class_pk': selected_class_pk,
        'reports_class_attrs': htmx_attrs,
        'reports_status_attrs': htmx_attrs,
        'selected_class': class_obj,
        'students': students,
        'left_without_card': left_without_card,
        'is_admin': is_admin,
        # 'active' lists the class during the term, leavers included; the
        # other statuses find past students for their transcripts.
        'status_choices': [
            (value, 'In the class this term' if value == Student.Status.ACTIVE else label)
            for value, label in Student.Status.choices
        ] if is_admin else [],
        'status_filter': status_filter,
        'grades_locked': current_term.grades_locked if current_term else False,
        'needs_recalculation': bool(
            class_obj and current_term and needs_recalculation(class_obj, current_term)
        ),
        # Navigation
        'breadcrumbs': [
            {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
            {'label': 'Gradebook', 'url': '/gradebook/'},
            {'label': 'Report Cards'},
        ],
    }

    return htmx_render(
        request,
        'gradebook/reports.html',
        'gradebook/partials/reports_content.html',
        context
    )


def _no_report_card(request, student, term):
    """The page saying ``student`` gets no report card for ``term`` (they left during it), or None."""
    last_day = left_without_report_card(student, term) if term else None
    if last_day is None:
        return None
    context = {
        'student': student, 'current_term': term, 'last_day': last_day,
        'is_admin': is_school_admin(request.user),
    }
    return htmx_render(
        request, 'gradebook/student_report.html', 'gradebook/partials/no_report_card.html', context,
    )


@login_required
@teacher_or_admin_required
def student_report(request, student_id):
    """View individual student report card with Ghana-specific data.

    OPTIMIZED: Uses select_related and computes grade summary in-memory.

    For teachers: Only allow viewing reports for students in their homeroom classes.
    For admins: Allow viewing all reports.

    Accepts optional ?term=<uuid> query parameter to view a past term's report.
    """
    current_term, scope = _report_scope(request)
    student = get_object_or_404(Student.objects.select_related('current_class'), pk=student_id)
    user = request.user

    # Permission check for teachers
    if not is_school_admin(user):
        if getattr(user, 'is_teacher', False) and hasattr(user, 'teacher_profile'):
            # Teacher must be the form master of the class the student was in that term
            if not _is_form_teacher_of(user, scope, student):
                return toast_redirect(
                    request, 'You can only view reports for students in your homeroom class.',
                    'gradebook:reports'
                )
        else:
            return toast_redirect(
                request, 'You do not have permission to view this report.', 'core:index'
            )

    response = _no_report_card(request, student, current_term)
    if response:
        return response

    report_data = _get_student_report_data(student, current_term)
    rc_config = SchoolSettings.load()

    # Term-over-term trend data
    term_trends = list(
        TermReport.objects.filter(
            student=student,
            average__gt=0,
        ).select_related('term').order_by('term__academic_year', 'term__term_number')
        .values_list('term__name', 'average', 'position', 'out_of')
    )
    term_trend_json = json.dumps([
        {'term': name, 'average': float(avg), 'position': pos, 'out_of': out_of}
        for name, avg, pos, out_of in term_trends
    ]) if term_trends else '[]'

    context = {
        'student': student,
        'current_term': current_term,
        'is_admin': is_school_admin(request.user),
        **report_data,
        'term_trend_json': term_trend_json,
        'term_trends': term_trends,
        'rc_config': rc_config,
    }

    return htmx_render(
        request,
        'gradebook/student_report.html',
        'gradebook/partials/report_card.html',
        context
    )


@login_required
@teacher_or_admin_required
def report_remarks_edit(request, student_id):
    """Edit teacher remarks for a student's term report."""
    current_term, scope = _report_scope(request)
    student = get_object_or_404(Student.objects.select_related('current_class'), pk=student_id)

    if not current_term or scope is None:
        return HttpResponse('No current term set', status=400)
    refusal = scope.change_refusal(request.user)
    if request.method == 'POST' and refusal:
        response = HttpResponse(status=204)
        response['HX-Trigger'] = json.dumps({'showToast': {'message': refusal, 'type': 'error'}})
        return response

    if request.method == 'GET':
        # On GET, only fetch existing report — don't create one
        term_report = TermReport.objects.filter(
            student=student, term=current_term
        ).first()
        if not term_report:
            term_report = TermReport(student=student, term=current_term, out_of=0)
    else:
        # On POST, get or create
        term_report, _created = TermReport.objects.get_or_create(
            student=student,
            term=current_term,
            defaults={'out_of': 0}
        )

    if request.method == 'GET':
        # Check if user can edit remarks
        can_edit_class_remark = False
        can_edit_head_remark = False

        # Class teacher (of the class the student was in that term) can
        # edit the class teacher remark
        if _is_form_teacher_of(request.user, scope, student):
            can_edit_class_remark = True

        # School admin can edit both
        if is_school_admin(request.user):
            can_edit_class_remark = True
            can_edit_head_remark = True

        if refusal:
            can_edit_class_remark = can_edit_head_remark = False

        return render(request, 'gradebook/partials/remarks_edit.html', {
            'student': student,
            'term_report': term_report,
            'current_term': current_term,
            'can_edit_class_remark': can_edit_class_remark,
            'can_edit_head_remark': can_edit_head_remark,
            'school': get_school_context().get('school'),
        })

    if request.method != 'POST':
        return HttpResponse(status=405)

    # Save remarks
    remark_type = request.POST.get('remark_type')
    remark_text = request.POST.get('remark', '').strip()

    saved = False
    if remark_type == 'class_teacher':
        can_edit = is_school_admin(request.user) or _is_form_teacher_of(request.user, scope, student)

        if can_edit:
            term_report.class_teacher_remark = remark_text
            term_report.save(update_fields=['class_teacher_remark'])
            saved = True

    elif remark_type == 'head_teacher':
        if is_school_admin(request.user):
            term_report.head_teacher_remark = remark_text
            term_report.save(update_fields=['head_teacher_remark'])
            saved = True

    if saved:
        response = HttpResponse(status=204)
        response['HX-Trigger'] = json.dumps({
            'showToast': {'message': 'Remark saved successfully', 'type': 'success'},
            'closeModal': True,
        })
        return response
    else:
        response = HttpResponse(status=204)
        response['HX-Trigger'] = json.dumps({
            'showToast': {'message': 'You do not have permission to edit this remark', 'type': 'error'},
        })
        return response


@login_required
@teacher_or_admin_required
def report_card_print(request, student_id):
    """Print-friendly report card with Ghana-specific data.

    OPTIMIZED: Uses select_related and computes grade summary in-memory.

    For teachers: Only allow printing reports for students in their homeroom classes.
    For admins: Allow printing all reports.

    Accepts optional ?term=<uuid> query parameter to view a past term's report.
    """
    current_term, scope = _report_scope(request)
    student = get_object_or_404(Student.objects.select_related('current_class'), pk=student_id)
    user = request.user

    # Permission check for teachers
    if not is_school_admin(user):
        if getattr(user, 'is_teacher', False) and hasattr(user, 'teacher_profile'):
            # Teacher must be the form master of the class the student was in that term
            if not _is_form_teacher_of(user, scope, student):
                return toast_redirect(
                    request, 'You can only print reports for students in your homeroom class.',
                    'gradebook:reports'
                )
        else:
            return toast_redirect(
                request, 'You do not have permission to print this report.', 'core:index'
            )

    response = _no_report_card(request, student, current_term)
    if response:
        return response

    report_data = _get_student_report_data(student, current_term)
    school = report_data['school']

    # Reuse or create verification record and generate QR code
    verification = None
    qr_code_base64 = None
    try:
        from core.models import DocumentVerification
        from core.utils import generate_verification_qr
        from datetime import timedelta

        # Reuse an existing verification for the same student+term if created
        # within the last 24 hours to avoid cluttering the DB on page refreshes.
        recent_cutoff = timezone.now() - timedelta(hours=24)
        verification = DocumentVerification.objects.filter(
            document_type=DocumentVerification.DocumentType.REPORT_CARD,
            student_id=str(student.pk),
            term_id=str(current_term.pk) if current_term else '',
            generated_at__gte=recent_cutoff,
        ).first()

        if not verification:
            verification = DocumentVerification.create_for_document(
                document_type=DocumentVerification.DocumentType.REPORT_CARD,
                student=student,
                title=f"Report Card - {current_term.name}" if current_term else "Report Card",
                user=request.user,
                term=current_term,
                academic_year=current_term.academic_year.name if current_term and current_term.academic_year else '',
            )
        qr_code_base64 = generate_verification_qr(verification.verification_code, request=request)
    except (ValidationError, IntegrityError) as e:
        logger.warning(f"Could not create verification record: {e}")

    rc_config = SchoolSettings.load()

    # Get next term start date if available
    next_term = None
    next_term_date = None
    if current_term:
        next_term = Term.objects.filter(
            start_date__gt=current_term.end_date
        ).order_by('start_date').first()
        next_term_date = next_term.start_date if next_term else None

    context = {
        'student': student,
        'current_term': current_term,
        **report_data,
        'school': school,
        'verification': verification,
        'qr_code_base64': qr_code_base64,
        'rc_config': rc_config,
        'next_term_date': next_term_date,
    }

    return render(request, 'gradebook/report_card_print.html', context)


# ============ Report Distribution ============

@login_required
@teacher_or_admin_required
def report_distribution(request, class_id):
    """
    Report distribution page for a class.
    Shows students with their contact info and distribution status.
    """
    current_term = Term.get_current()
    class_obj = get_object_or_404(Class, pk=class_id)
    user = request.user

    # Permission check - must be class teacher or admin
    if not is_school_admin(user):
        if not (getattr(user, 'is_teacher', False) and hasattr(user, 'teacher_profile')):
            return toast_redirect(
                request, 'You do not have permission to access this page.', 'gradebook:reports'
            )
        if class_obj.class_teacher != user.teacher_profile:
            return toast_redirect(
                request, 'You can only distribute reports for your homeroom class.', 'gradebook:reports'
            )

    # Students in the class during this term - still there after promotion
    # moves them to next year's class (students.rosters) - including a final
    # class's students once they've graduated.
    from students.rosters import students_in_class
    # Not anyone who left during the term without a report card.
    students = list(students_in_class(
        class_obj, current_term.start_date, until=current_term.end_date,
    ).filter(status__in=REPORT_RECIPIENT_STATUSES).exclude(
        pk__in=list(without_report_card(class_obj, current_term)),
    ).order_by('last_name', 'first_name')) if current_term else []

    if not students:
        return toast_redirect(
            request, 'No students found in this class this term.', 'gradebook:reports', toast_type='info'
        )

    # Prefetch primary guardians to avoid N+1 on guardian_phone/guardian_email
    from students.models import StudentGuardian
    sg_qs = StudentGuardian.objects.filter(
        student__in=students, is_primary=True
    ).select_related('guardian')
    guardian_map = {sg.student_id: sg.guardian for sg in sg_qs}
    for student in students:
        student._cached_primary_guardian = guardian_map.get(student.id)

    # Prefetch term reports and distribution logs
    student_ids = [s.id for s in students]
    reports = {
        r.student_id: r for r in TermReport.objects.filter(
            student_id__in=student_ids,
            term=current_term
        )
    }

    # Get latest distribution log per student via subquery (returns 1 row per student)
    latest_log_id = Subquery(
        ReportDistributionLog.objects.filter(
            term_report__student_id=OuterRef('term_report__student_id'),
            term_report__term=current_term
        ).order_by('-created_at').values('pk')[:1]
    )
    distribution_logs = {
        log.term_report.student_id: log
        for log in ReportDistributionLog.objects.filter(
            term_report__student_id__in=student_ids,
            term_report__term=current_term,
            pk=latest_log_id
        ).select_related('term_report')
    }

    # Calculate stats
    with_email = 0
    with_phone = 0
    already_sent = 0

    for student in students:
        student.term_report = reports.get(student.id)
        student.last_distribution = distribution_logs.get(student.id)

        # Check for guardian contact (use different attr names to avoid conflict with properties)
        contact_email = getattr(student, 'guardian_email', None) or getattr(student, 'parent_email', None)
        contact_phone = getattr(student, 'guardian_phone', None) or getattr(student, 'parent_phone', None)

        student.has_email = bool(contact_email)
        student.has_phone = bool(contact_phone)
        student.contact_email = contact_email
        student.contact_phone = contact_phone

        if student.has_email:
            with_email += 1
        if student.has_phone:
            with_phone += 1
        if student.last_distribution:
            already_sent += 1

    context = {
        'class_obj': class_obj,
        'students': students,
        'current_term': current_term,
        'is_admin': is_school_admin(user),
        'stats': {
            'total': len(students),
            'with_email': with_email,
            'with_phone': with_phone,
            'already_sent': already_sent,
        },
        'distribution_types': [
            ('EMAIL', 'Email with PDF'),
            ('SMS', 'SMS Summary'),
            ('BOTH', 'Email and SMS'),
        ],
        # Navigation
        'breadcrumbs': [
            {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
            {'label': 'Gradebook', 'url': '/gradebook/'},
            {'label': 'Reports', 'url': '/gradebook/reports/'},
            {'label': f'{class_obj.name} Distribution'},
        ],
    }

    return htmx_render(
        request,
        'gradebook/report_distribution.html',
        'gradebook/partials/report_distribution_content.html',
        context
    )


@login_required
@teacher_or_admin_required
def send_single_report(request, student_id):
    """Send report to a single student's guardian."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    current_term = Term.get_current()
    if not current_term:
        return JsonResponse({'success': False, 'error': 'No current term'})

    student = get_object_or_404(Student.objects.select_related('current_class'), pk=student_id)
    user = request.user

    # Permission check
    if not is_school_admin(user) and not _is_form_teacher_of(user, scope_for_term(current_term), student):
        return JsonResponse({'success': False, 'error': 'Permission denied'})

    last_day = left_without_report_card(student, current_term)
    if last_day:
        return JsonResponse({'success': False, 'error': (
            f'{student.full_name} left on {last_day:%d %b %Y} and gets no report card for {current_term}.'
        )})

    # Get term report
    try:
        term_report = TermReport.objects.get(student=student, term=current_term)
    except TermReport.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'No report found for this student'})

    distribution_type = request.POST.get('type', 'EMAIL')
    sms_template = request.POST.get('sms_template', '').strip() or None

    # Queue the task
    from ..tasks import distribute_single_report
    from django.db import connection

    distribute_single_report.delay(
        str(term_report.pk),
        distribution_type,
        connection.schema_name,
        user.pk,
        sms_template
    )

    response = HttpResponse(status=200)
    response['HX-Trigger'] = json.dumps({
        'showToast': {
            'message': f'Report queued for {student.first_name}',
            'type': 'success'
        },
        'refreshRow': str(student_id)
    })
    return response


@login_required
@teacher_or_admin_required
def send_bulk_reports(request, class_id):
    """Send reports for all students in a class."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    current_term = Term.get_current()
    if not current_term:
        return JsonResponse({'success': False, 'error': 'No current term'})

    class_obj = get_object_or_404(Class, pk=class_id)
    user = request.user

    # Permission check
    if not is_school_admin(user):
        if not (getattr(user, 'is_teacher', False) and hasattr(user, 'teacher_profile')):
            return JsonResponse({'success': False, 'error': 'Permission denied'})
        if class_obj.class_teacher != user.teacher_profile:
            return JsonResponse({'success': False, 'error': 'Permission denied'})

    distribution_type = request.POST.get('type', 'EMAIL')
    sms_template = request.POST.get('sms_template', '').strip() or None

    # Queue the bulk task
    from ..tasks import distribute_bulk_reports
    from django.db import connection

    distribute_bulk_reports.delay(
        class_obj.pk,
        distribution_type,
        connection.schema_name,
        user.pk,
        sms_template
    )

    response = HttpResponse(status=200)
    response['HX-Trigger'] = json.dumps({
        'showToast': {
            'message': f'Reports queued for all students in {class_obj.name}',
            'type': 'success'
        }
    })
    return response


@login_required
@teacher_or_admin_required
def download_report_pdf(request, student_id):
    """Download PDF report for a student.

    Accepts optional ?term=<uuid> query parameter to download a past term's report.
    """
    current_term, scope = _report_scope(request)
    if not current_term:
        return toast_redirect(request, 'No current term set.', 'gradebook:reports')

    student = get_object_or_404(Student.objects.select_related('current_class'), pk=student_id)
    user = request.user

    # Permission check
    if not is_school_admin(user) and not _is_form_teacher_of(user, scope, student):
        return toast_redirect(request, 'Permission denied.', 'gradebook:reports')

    last_day = left_without_report_card(student, current_term)
    if last_day:
        return toast_redirect(
            request, f'{student.full_name} left on {last_day:%d %b %Y} and gets no report card for {current_term}.',
            'gradebook:reports',
        )

    try:
        term_report = TermReport.objects.get(student=student, term=current_term)
    except TermReport.DoesNotExist:
        return toast_redirect(request, 'No report found for this student.', 'gradebook:reports')

    # Generate PDF
    from ..tasks import generate_report_pdf
    from django.db import connection

    try:
        pdf_buffer = generate_report_pdf(term_report, connection.schema_name)

        response = HttpResponse(pdf_buffer.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="report_card_{student.admission_number}.pdf"'
        return response

    except (ValueError, ValidationError, IOError) as e:
        logger.error(f"Failed to generate PDF: {str(e)}")
        return toast_redirect(
            request, 'Failed to generate PDF. Please try again or contact support.', 'gradebook:reports'
        )


# ============ Bulk PDF Export ============

@login_required
@teacher_or_admin_required
def export_class_reports(request, class_id):
    """Queue a Celery task to generate a ZIP of all report PDFs for a class."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    class_obj = get_object_or_404(Class, pk=class_id)
    user = request.user

    # Permission check - must be class teacher or admin
    if not is_school_admin(user):
        if not (getattr(user, 'is_teacher', False) and hasattr(user, 'teacher_profile')):
            return JsonResponse({'success': False, 'error': 'Permission denied'})
        if class_obj.class_teacher != user.teacher_profile:
            return JsonResponse({'success': False, 'error': 'Permission denied'})

    from ..tasks import export_class_reports_zip
    from django.db import connection

    result = export_class_reports_zip.delay(class_id, connection.schema_name)
    return JsonResponse({'success': True, 'task_id': result.id})


@login_required
@teacher_or_admin_required
def check_export_status(request, task_id):
    """Poll Celery task status for a ZIP export."""
    from celery.result import AsyncResult

    result = AsyncResult(task_id)
    state = result.state

    if state == 'PROGRESS':
        meta = result.info or {}
        return JsonResponse({
            'state': 'PROGRESS',
            'current': meta.get('current', 0),
            'total': meta.get('total', 0),
        })

    if state == 'SUCCESS':
        info = result.result or {}
        if not info.get('success'):
            return JsonResponse({
                'state': 'FAILURE',
                'error': info.get('error', 'Export failed'),
            })
        download_url = reverse(
            'gradebook:download_class_reports',
            kwargs={'filename': info['filename']},
        )
        return JsonResponse({
            'state': 'SUCCESS',
            'download_url': download_url,
            'total': info.get('total', 0),
            'errors': info.get('errors', []),
        })

    if state == 'FAILURE':
        return JsonResponse({
            'state': 'FAILURE',
            'error': str(result.result) if result.result else 'Task failed',
        })

    # PENDING / STARTED / other
    return JsonResponse({'state': state})


@login_required
@teacher_or_admin_required
def download_class_reports(request, filename):
    """Serve a generated ZIP file for download."""
    from pathlib import Path
    from django.db import connection
    from django.http import FileResponse

    # These ZIPs live on a shared, tenant-agnostic filesystem path
    # (MEDIA_ROOT/exports/<schema>/...), not the per-tenant storage backend -
    # nothing else here confirms the file belongs to the CURRENT tenant, so
    # without this check a user on one school's subdomain could download
    # another school's report cards just by knowing/guessing their filename.
    if not filename.startswith(f'{connection.schema_name}/'):
        return HttpResponse('Invalid path', status=400)

    media_root = Path(settings.MEDIA_ROOT).resolve()
    exports_root = media_root / 'exports'
    file_path = (exports_root / filename).resolve()

    # Path traversal protection
    if not str(file_path).startswith(str(exports_root)):
        return HttpResponse('Invalid path', status=400)

    if file_path.is_symlink():
        return HttpResponse('Invalid path', status=400)

    if not file_path.exists():
        return HttpResponse('File not found', status=404)

    return FileResponse(
        file_path.open('rb'),
        as_attachment=True,
        content_type='application/zip',
        filename=file_path.name,
    )


# ============ Report Approval ============

@login_required
@admin_required
def report_approve(request, student_id):
    """Approve a single student's term report (head teacher approval)."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    current_term, scope = _report_scope(request)
    if not current_term or scope is None:
        return HttpResponse('No current term set', status=400)
    refusal = scope.change_refusal(request.user)
    if refusal:
        return HttpResponse(refusal, status=403)

    student = get_object_or_404(Student, pk=student_id)

    try:
        term_report = TermReport.objects.get(student=student, term=current_term)
    except TermReport.DoesNotExist:
        return HttpResponse('No report found for this student', status=404)

    term_report.head_teacher_approved = True
    term_report.head_teacher_approved_at = timezone.now()
    term_report.save(update_fields=['head_teacher_approved', 'head_teacher_approved_at'])

    response = HttpResponse(status=200)
    response['HX-Trigger'] = json.dumps({
        'showToast': {
            'message': f'Report approved for {student.first_name} {student.last_name}',
            'type': 'success',
        },
        'closeModal': True,
    })
    return response


@login_required
@admin_required
def bulk_approve_reports(request, class_id):
    """Approve all term reports for students in a class for the selected term."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    scope = term_scope(request)
    if scope is None:
        return HttpResponse('No current term set', status=400)
    current_term = scope.term
    refusal = scope.change_refusal(request.user)
    if refusal:
        return HttpResponse(refusal, status=403)

    class_obj = get_object_or_404(Class, pk=class_id)

    now = timezone.now()
    updated = TermReport.objects.filter(
        student__in=scope.report_students(class_obj),
        term=current_term,
        head_teacher_approved=False,
    ).update(
        head_teacher_approved=True,
        head_teacher_approved_at=now,
    )

    response = HttpResponse(status=200)
    response['HX-Trigger'] = json.dumps({
        'showToast': {
            'message': f'{updated} report(s) approved for {class_obj.name}',
            'type': 'success',
        },
        'refreshReports': True,
    })
    return response
