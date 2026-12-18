from collections import defaultdict
from decimal import Decimal
import html
import logging
import json

from django.shortcuts import render, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.db import IntegrityError, transaction

from .base import admin_required, htmx_render, is_school_admin, teacher_or_admin_required
from ..staleness import mark_calculated
from ..models import (
    GradingSystem, Assignment,
    Score, SubjectTermGrade, TermReport,
)
from ..signals import signals_disabled
from ..utils import calculate_category_scores, categories_counted, determine_grade_from_scales
from .. import config
from ..term_scope import term_scope, without_report_card
from django.db import connection

from academics.models import Class, ClassSubject, StudentSubjectEnrollment
from core.models import Term

logger = logging.getLogger(__name__)


# ============ Grade Calculation Helpers ============

def _prefetch_grade_data(class_obj, scope):
    """
    Phase 1: Bulk prefetch all data needed for grade calculation.

    Returns a dict with students, subjects, enrollments, assignments,
    scores, and categories — all fetched in minimal queries. Students are
    those in the class during the scope's term (last year's class list for
    an earlier year).
    """
    current_term = scope.term
    students = list(scope.students(class_obj).order_by('last_name', 'first_name'))

    if not students:
        return None

    student_ids = [s.id for s in students]

    class_subjects = ClassSubject.objects.filter(
        class_assigned=class_obj
    ).select_related('subject')
    subjects = [cs.subject for cs in class_subjects]

    if not subjects:
        return None

    subject_ids = [s.id for s in subjects]

    # Build student -> enrolled subjects map (respects SHS electives)
    student_subject_map = {}
    enrollments = StudentSubjectEnrollment.objects.filter(
        student_id__in=student_ids,
        class_subject__class_assigned=class_obj,
    ).select_related('class_subject__subject')
    # Students still in the class count their active subjects; promotion
    # switched off the subjects of those who've moved on, so all of theirs count.
    still_here = {s.id for s in students if s.current_class_id == class_obj.pk} if scope.in_current_year else set()

    for enrollment in enrollments:
        if enrollment.student_id in still_here and not enrollment.is_active:
            continue
        sid = enrollment.student_id
        subj_id = enrollment.class_subject.subject_id
        if sid not in student_subject_map:
            student_subject_map[sid] = set()
        student_subject_map[sid].add(subj_id)

    logger.info(
        f'Subject enrollments for {class_obj.name}: '
        f'{len(student_subject_map)} students with enrolled subjects'
    )

    assignments = list(Assignment.objects.filter(
        subject_id__in=subject_ids,
        term=current_term
    ).select_related('assessment_category'))
    # Only the class's category set (gradebook.categories): tests in the
    # same subject in a class with other categories (e.g. Creche's) don't
    # belong on this class's grades
    from ..categories import in_one_set, set_for
    assignments = in_one_set(assignments, set_for(class_obj, current_term))
    # Retired categories still count for the terms whose tests are in them
    categories = categories_counted(assignments)

    assignments_by_subject_category = defaultdict(list)
    for assign in assignments:
        key = (assign.subject_id, assign.assessment_category_id)
        assignments_by_subject_category[key].append(assign)

    assignment_ids = [a.id for a in assignments]
    scores = Score.objects.filter(
        student_id__in=student_ids,
        assignment_id__in=assignment_ids
    ).select_related('assignment')

    scores_lookup = {
        (s.student_id, s.assignment_id): s for s in scores
    }

    return {
        'class_id': class_obj.pk,
        'students': students,
        'student_ids': student_ids,
        'subjects': subjects,
        'subject_ids': subject_ids,
        'student_subject_map': student_subject_map,
        'categories': categories,
        'assignments': assignments,
        'assignments_by_subject_category': dict(assignments_by_subject_category),
        'scores_lookup': scores_lookup,
    }


def _calculate_subject_grades(data, current_term, grading_system, grade_scales):
    """
    Phase 2: Calculate SubjectTermGrade for each student-subject pair.

    Creates missing grade objects and computes category scores, totals,
    and grade labels using prefetched data (no per-student queries).
    """
    students = data['students']
    subjects = data['subjects']
    student_subject_map = data['student_subject_map']

    existing_grades = {
        (g.student_id, g.subject_id): g
        for g in SubjectTermGrade.objects.filter(
            student_id__in=data['student_ids'],
            subject_id__in=data['subject_ids'],
            term=current_term
        )
    }

    grades_to_create = []
    grades_to_update = []

    for student in students:
        enrolled_subject_ids = student_subject_map.get(student.id, set())

        for subject in subjects:
            if subject.id not in enrolled_subject_ids:
                continue

            key = (student.id, subject.id)
            if key in existing_grades:
                grade = existing_grades[key]
            else:
                grade = SubjectTermGrade(
                    student=student, subject=subject, term=current_term
                )
                grades_to_create.append(grade)
                existing_grades[key] = grade

    if grades_to_create:
        SubjectTermGrade.objects.bulk_create(grades_to_create)
        for grade in grades_to_create:
            existing_grades[(grade.student_id, grade.subject_id)] = grade

    for student in students:
        enrolled_subject_ids = student_subject_map.get(student.id, set())

        for subject in subjects:
            if subject.id not in enrolled_subject_ids:
                continue

            grade = existing_grades.get((student.id, subject.id))
            if not grade:
                continue

            calc_result = calculate_category_scores(
                student_id=student.id,
                subject_id=subject.id,
                categories=data['categories'],
                assignments_by_subject_category=data['assignments_by_subject_category'],
                scores_lookup=data['scores_lookup'],
                class_id=data['class_id'],
            )

            grade.category_scores = calc_result['category_scores_json']
            grade.class_score = calc_result['class_score']
            grade.exam_score = calc_result['exam_score']
            grade.total_score = calc_result['total_score']

            grade.is_passing = False
            if grade.total_score is None:
                # Nothing marked yet: no grade, and not ranked (Phase 3
                # only ranks graded subjects, so clear any old position).
                grade.grade = ''
                grade.grade_remark = ''
                grade.position = None
            elif grading_system:
                grade_info = determine_grade_from_scales(grade.total_score, grade_scales)
                grade.grade = grade_info['grade']
                grade.grade_remark = grade_info['grade_remark']
                grade.is_passing = grade_info['is_passing']

            grades_to_update.append(grade)

    SubjectTermGrade.objects.bulk_update(
        grades_to_update,
        ['class_score', 'exam_score', 'total_score', 'category_scores', 'grade', 'grade_remark',
         'is_passing', 'position'],
        batch_size=config.BULK_UPDATE_BATCH_SIZE
    )


def _calculate_subject_positions(data, current_term):
    """
    Phase 3: Calculate per-subject positions using dense ranking.

    Returns (all_grades, students_with_subjects) for use in later phases.
    """
    student_subject_map = data['student_subject_map']
    students = data['students']
    # Left during the term without a report card: their subject results are
    # calculated (Phase 2) but they aren't ranked or given a report.
    no_card = data.get('no_report_card', set())

    students_with_subjects = [
        s for s in students if student_subject_map.get(s.id) and s.id not in no_card
    ]
    student_ids_with_subjects = [s.id for s in students_with_subjects]

    all_grades = list(SubjectTermGrade.objects.filter(
        student_id__in=student_ids_with_subjects,
        subject_id__in=data['subject_ids'],
        term=current_term,
        total_score__isnull=False
    ).select_related('subject'))

    # Drop grades for student↔subject pairs the student is no longer enrolled
    # in. Without this, a SubjectTermGrade left over from before a student was
    # unregistered from a subject would still be ranked and counted toward
    # positions/averages, corrupting positions and out_of for the whole class.
    all_grades = [
        g for g in all_grades
        if g.subject_id in student_subject_map.get(g.student_id, set())
    ]

    grades_by_subject = defaultdict(list)
    for grade in all_grades:
        grades_by_subject[grade.subject_id].append(grade)

    position_updates = []
    if no_card:
        for grade in SubjectTermGrade.objects.filter(
            student_id__in=no_card, term=current_term, position__isnull=False,
        ):
            grade.position = None
            position_updates.append(grade)

    for subject_grades in grades_by_subject.values():
        subject_grades.sort(key=lambda g: g.total_score or Decimal('0'), reverse=True)

        position = 0
        last_score = None
        for i, grade in enumerate(subject_grades, 1):
            if grade.total_score != last_score:
                position = i
            grade.position = position
            position_updates.append(grade)
            last_score = grade.total_score

    SubjectTermGrade.objects.bulk_update(
        position_updates,
        ['position'],
        batch_size=config.BULK_UPDATE_BATCH_SIZE
    )

    return all_grades, students_with_subjects


def _calculate_term_reports(
    data, all_grades, students_with_subjects, current_term,
    class_obj, grading_system, grade_scales, is_final_term
):
    """
    Phase 4: Calculate TermReport aggregates, attendance, and promotion.

    Returns reports_to_update for position calculation in Phase 5.
    """
    subjects = data['subjects']
    student_ids_with_subjects = [s.id for s in students_with_subjects]

    existing_reports = {
        r.student_id: r
        for r in TermReport.objects.filter(
            student_id__in=student_ids_with_subjects,
            term=current_term
        )
    }

    reports_to_create = []
    for student in students_with_subjects:
        if student.id not in existing_reports:
            report = TermReport(student=student, term=current_term)
            reports_to_create.append(report)
            existing_reports[student.id] = report

    if reports_to_create:
        TermReport.objects.bulk_create(reports_to_create)

    grades_by_student = defaultdict(list)
    for grade in all_grades:
        grades_by_student[grade.student_id].append(grade)

    subjects_dict = {s.id: s for s in subjects}

    # Bulk prefetch attendance data - denominator is the real school calendar
    # (valid school days = configured working weekdays minus holidays), not
    # however many AttendanceSession rows happen to exist. Never count days
    # beyond today for a term still in progress.
    from django.utils import timezone as _timezone
    from core.utils import get_valid_school_days, get_holiday_dates_with_category
    from ..utils import compute_term_attendance_stats

    period_end = min(current_term.end_date, _timezone.localdate())
    valid_days = (
        get_valid_school_days(current_term.start_date, period_end, term=current_term)
        if period_end >= current_term.start_date else []
    )
    holiday_dates = (
        get_holiday_dates_with_category(current_term.start_date, period_end, term=current_term)
        if period_end >= current_term.start_date else {}
    )

    # total_school_days is computed per-student inside the helper (anchored
    # to each student's earliest attendance record in this class) rather
    # than shared across the whole class, so a mid-term transfer student
    # isn't measured against days before they were even in this class.
    attendance_by_student = (
        compute_term_attendance_stats(class_obj, valid_days, student_ids_with_subjects, holiday_dates)
        if valid_days else {}
    )

    reports_to_update = []

    for student in students_with_subjects:
        report = existing_reports[student.id]
        student_grades = grades_by_student.get(student.id, [])

        if student_grades:
            total = sum(g.total_score for g in student_grades if g.total_score is not None)
            count = len([g for g in student_grades if g.total_score is not None])

            report.total_marks = total
            report.average = round(total / count, 2) if count > 0 else Decimal('0.0')
            report.subjects_taken = count

            passed = [g for g in student_grades if g.is_passing]
            report.subjects_passed = len(passed)
            report.subjects_failed = count - len(passed)

            credits = 0
            if grading_system and grade_scales:
                for g in student_grades:
                    if g.total_score is not None:
                        scale = grading_system.get_grade_for_score(g.total_score, grade_scales)
                        if scale and scale.is_credit:
                            credits += 1
            report.credits_count = credits

            core_grades = [
                g for g in student_grades
                if subjects_dict.get(g.subject_id) and subjects_dict[g.subject_id].is_core
            ]
            report.core_subjects_total = len(core_grades)
            report.core_subjects_passed = len([g for g in core_grades if g.is_passing])

            report.aggregate = None  # set below if any graded subject has points
            if grading_system:
                grade_points = []
                for g in student_grades:
                    if g.total_score is not None:
                        scale = grading_system.get_grade_for_score(g.total_score, grade_scales)
                        if scale and scale.aggregate_points:
                            grade_points.append(scale.aggregate_points)

                if grade_points:
                    grade_points.sort()
                    best_n = grade_points[:grading_system.aggregate_subjects_count]
                    report.aggregate = sum(best_n)

        else:
            # Nothing marked in any subject yet: clear last calculation's
            # figures (they'd still print), and leave the student unranked.
            core_grades = []
            report.total_marks = Decimal('0')
            report.average = Decimal('0')
            report.subjects_taken = report.subjects_passed = report.subjects_failed = 0
            report.credits_count = report.core_subjects_total = report.core_subjects_passed = 0
            report.aggregate = None

        att = attendance_by_student.get(student.id)
        if att and att['total_school_days'] > 0:
            report.total_school_days = att['total_school_days']
            report.days_present = att['days_present']
            report.days_absent = att['days_absent']
            report.days_excused = att['days_excused']
            report.times_late = att['times_late']
            report.holiday_breakdown = att['holiday_breakdown']
            report.attendance_percentage = round(
                (Decimal(str(att['days_present'])) / Decimal(str(att['total_school_days']))) * 100, 2
            )
        else:
            report.attendance_percentage = None
            report.days_present = None
            report.days_absent = None
            report.days_excused = None
            report.times_late = None
            report.total_school_days = None
            report.holiday_breakdown = None

        if is_final_term and grading_system and not report.subjects_taken:
            report.promoted = None
            report.promotion_remarks = 'No marked subjects yet'
        elif is_final_term and grading_system:
            is_eligible, reasons = grading_system.check_promotion_eligibility(
                report, core_grades=core_grades
            )
            report.promoted = is_eligible
            report.promotion_remarks = '; '.join(reasons) if reasons else 'Meets all requirements'

        reports_to_update.append(report)

    TermReport.objects.bulk_update(
        reports_to_update,
        ['total_marks', 'average', 'subjects_taken', 'subjects_passed',
         'subjects_failed', 'credits_count', 'core_subjects_total',
         'core_subjects_passed', 'aggregate', 'promoted',
         'promotion_remarks', 'days_present', 'days_absent', 'days_excused',
         'total_school_days', 'times_late', 'attendance_percentage',
         'holiday_breakdown'],
        batch_size=config.BULK_UPDATE_BATCH_SIZE
    )

    return reports_to_update


def _calculate_overall_positions(reports_to_update, class_obj):
    """
    Phase 5: Calculate overall class positions by average (dense ranking).
    """
    ranked_reports = [
        r for r in reports_to_update
        if r.subjects_taken and r.subjects_taken > 0
    ]
    unranked_reports = [
        r for r in reports_to_update
        if r not in ranked_reports
    ]

    ranked_count = len(ranked_reports)
    for report in reports_to_update:
        report.out_of = ranked_count

    ranked_reports.sort(
        key=lambda r: -(r.average if r.average is not None else Decimal('0'))
    )

    position = 0
    last_value = None
    for i, report in enumerate(ranked_reports, 1):
        current_value = round(report.average, 2) if report.average is not None else None
        if current_value != last_value:
            position = i
        report.position = position
        last_value = current_value

    if ranked_reports:
        logger.info(
            f'Position assignments for {class_obj.name}: ' +
            ', '.join(
                f'{r.student_id}:avg={r.average}/pos={r.position}'
                for r in ranked_reports
            )
        )

    for report in unranked_reports:
        report.position = None

    TermReport.objects.bulk_update(
        reports_to_update,
        ['position', 'out_of'],
        batch_size=config.BULK_UPDATE_BATCH_SIZE
    )

    return ranked_count, unranked_reports


def _detect_missing_scores(data, students_with_subjects):
    """Detect students with enrolled subjects but no scores at all."""
    student_subject_map = data['student_subject_map']
    scores_lookup = data['scores_lookup']
    assignments = data['assignments']
    subjects_dict = {s.id: s for s in data['subjects']}

    missing_scores = []
    for student in students_with_subjects:
        enrolled_subj_ids = student_subject_map.get(student.id, set())
        for subj_id in enrolled_subj_ids:
            has_score = any(
                (student.id, a.id) in scores_lookup
                for a in assignments
                if a.subject_id == subj_id
            )
            if not has_score:
                subj = subjects_dict.get(subj_id)
                if subj:
                    missing_scores.append({
                        'student': student.full_name,
                        'subject': subj.short_name or subj.name,
                    })

    return missing_scores


# ============ Grade Calculation Views ============

@login_required
@admin_required
def calculate_grades(request):
    """Calculate grades page - select class (Admin only)."""
    scope = term_scope(request)
    current_term = scope.term if scope else None
    classes = Class.objects.filter(is_active=True).order_by('level_number', 'name')
    grading_systems = GradingSystem.objects.filter(is_active=True)

    class_options = [(c.pk, c.name) for c in classes]
    grading_options = [(g.pk, f'{g.name} ({g.get_level_display()})') for g in grading_systems]

    context = {
        'current_term': current_term,
        'classes': classes,
        'class_options': class_options,
        'grading_options': grading_options,
        'grading_systems': grading_systems,
        # Navigation
        'breadcrumbs': [
            {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
            {'label': 'Gradebook', 'url': '/gradebook/'},
            {'label': 'Calculate Grades'},
        ],
    }

    return htmx_render(
        request,
        'gradebook/calculate.html',
        'gradebook/partials/calculate_content.html',
        context
    )


@login_required
@teacher_or_admin_required
def calculate_class_grades(request, class_id):
    """
    Calculate grades for all students in a class.
    Uses Ghana grading standards with configurable pass marks,
    WAEC aggregate calculation, and promotion eligibility checks.

    Admins can recalculate any class. Teachers can only recalculate
    classes where they are the form master (class_teacher).

    OPTIMIZED: Uses bulk prefetching and bulk_update to minimize queries.
    Before: ~3000+ queries for 40 students x 12 subjects
    After: ~20 queries total
    """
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

    # Teachers can only recalculate their own homeroom class
    if not is_school_admin(request.user):
        if not (hasattr(request.user, 'teacher_profile') and request.user.teacher_profile
                and request.user.teacher_profile == class_obj.class_teacher):
            return HttpResponse('You can only recalculate grades for your own class', status=403)

    # Auto-detect grading system from class level if not provided
    grading_system_id = request.POST.get('grading_system_id')
    if grading_system_id:
        grading_system = get_object_or_404(GradingSystem, pk=grading_system_id)
    else:
        level = 'SHS' if class_obj.level_type == 'shs' else 'BASIC'
        grading_system = GradingSystem.objects.filter(level=level, is_active=True).first()
        if not grading_system:
            return HttpResponse(f'No active {level} grading system found', status=400)

    # Promotion is decided in the year's last term or semester
    is_final_term = current_term.is_last_of_year

    try:
        with signals_disabled(), transaction.atomic():
            # Phase 1: Bulk prefetch
            data = _prefetch_grade_data(class_obj, scope)
            if data is None:
                return HttpResponse('No students or subjects in this class', status=400)
            data['no_report_card'] = set(without_report_card(class_obj, current_term))

            grade_scales = []
            if grading_system:
                grade_scales = list(grading_system.scales.all().order_by('-min_percentage'))

            # Phase 2: Calculate subject grades
            _calculate_subject_grades(data, current_term, grading_system, grade_scales)

            # Phase 3: Subject positions
            all_grades, students_with_subjects = _calculate_subject_positions(data, current_term)

            # Phase 4: Term reports (attendance, aggregates, promotion)
            reports_to_update = _calculate_term_reports(
                data, all_grades, students_with_subjects, current_term,
                class_obj, grading_system, grade_scales, is_final_term
            )

            # Phase 5: Overall positions
            ranked_count, unranked_reports = _calculate_overall_positions(reports_to_update, class_obj)
            # Leavers without a report card: no position, not counted
            TermReport.objects.filter(
                student_id__in=data['no_report_card'], term=current_term,
            ).update(position=None, out_of=None)

            # Detect missing scores
            missing_scores = _detect_missing_scores(data, students_with_subjects)

            mark_calculated(class_obj, current_term)

            logger.info(
                f'Calculated grades for {class_obj.name}: '
                f'{ranked_count} ranked, {len(unranked_reports)} unranked '
                f'using {grading_system.name if grading_system else "default"} grading system'
            )

    except (ValueError, ValidationError, IntegrityError) as e:
        logger.error(f'Error calculating grades for class {class_id}: {str(e)}')
        return HttpResponse('An error occurred while calculating grades. Please try again.', status=500)

    # Trigger grade drop alerts asynchronously
    try:
        from gradebook.tasks import send_grade_alerts
        send_grade_alerts.delay(class_id, connection.tenant.schema_name)
    except Exception:
        pass  # Non-critical — don't block grade calculation response

    # Return success response
    # If HTMX request (e.g. from report cards page), trigger a content refresh
    if request.headers.get('HX-Request'):
        response = HttpResponse(status=204)
        response['HX-Trigger'] = json.dumps({
            'showToast': {
                'message': f'Grades recalculated for {len(students_with_subjects)} students in {class_obj.name}',
                'type': 'success',
            },
            'refreshReports': True,
        })
        return response

    missing_html = ''
    if missing_scores:
        items = ''.join(
            f'<li class="text-xs">{html.escape(str(m["student"]))} — {html.escape(str(m["subject"]))}</li>'
            for m in missing_scores[:20]
        )
        extra = f'<li class="text-xs font-medium">...and {len(missing_scores) - 20} more</li>' if len(missing_scores) > 20 else ''
        missing_html = f'''
            <div class="alert alert-warning mt-2">
                <div>
                    <div class="flex items-center gap-2">
                        <i class="fa-solid fa-triangle-exclamation"></i>
                        <span class="font-bold">{len(missing_scores)} Missing Score(s)</span>
                    </div>
                    <p class="text-xs mt-1">These students have no scores for the listed subjects:</p>
                    <ul class="list-disc list-inside mt-1 max-h-40 overflow-y-auto">{items}{extra}</ul>
                </div>
            </div>
        '''

    return HttpResponse(f'''
        <div class="alert alert-success mt-2">
            <i class="fa-solid fa-check-circle"></i>
            <div>
                <div class="font-bold">Grades Calculated Successfully!</div>
                <div class="text-sm">{len(students_with_subjects)} students in {html.escape(class_obj.name)} \
using {html.escape(grading_system.name) if grading_system else "default"} grading system</div>
            </div>
            <a href="/gradebook/reports/?class={class_id}" class="btn btn-sm btn-ghost">View Reports</a>
        </div>
        {missing_html}
    ''')


# ============ Grade Locking ============

@login_required
@admin_required
def toggle_grade_lock(request, term_id):
    """Toggle grade lock status for a term."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    term = get_object_or_404(Term, pk=term_id)

    if term.grades_locked:
        term.unlock_grades()
        message = f"Grades unlocked for {term.name}"
    else:
        term.lock_grades(request.user)
        message = f"Grades locked for {term.name}"

        # Auto-distribute reports if enabled. Only for the current term: the
        # distribution task sends current-term reports, so locking an earlier
        # term (e.g. after catch-up) must not email parents anything.
        try:
            from core.models import SchoolSettings
            settings_obj = SchoolSettings.load()
            if settings_obj.auto_distribute_on_lock and term.is_current:
                from gradebook.tasks import distribute_bulk_reports
                tenant_schema = connection.tenant.schema_name
                # Every class with students during the term - including
                # one whose students have since been promoted or graduated.
                from students.rosters import members_during
                members = members_during(
                    list(Class.objects.values_list('pk', flat=True)), term.start_date, term.end_date,
                )
                classes = Class.objects.filter(pk__in=[pk for pk, ids in members.items() if ids])
                for cls in classes:
                    distribute_bulk_reports.delay(
                        cls.pk, 'EMAIL', tenant_schema,
                        sent_by_id=request.user.pk
                    )
                message += " — reports queued for email distribution"
        except Exception as e:
            logger.error(f"Auto-distribute on lock failed: {e}")

    response = HttpResponse(status=204)
    response['HX-Trigger'] = json.dumps({
        'showToast': {'message': message, 'type': 'success'},
        'refreshLockStatus': True
    })
    return response


@login_required
@teacher_or_admin_required
def grade_lock_status(request):
    """Get current term's lock status (for HTMX refresh)."""
    current_term = Term.get_current()
    return render(request, 'gradebook/partials/grade_lock_status.html', {
        'current_term': current_term,
        'is_admin': is_school_admin(request.user),
    })
