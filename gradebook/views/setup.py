from decimal import Decimal, InvalidOperation
from django.db import connection, models, transaction
from django.db.models import Count
from django.shortcuts import render, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpResponse

from .base import admin_required, htmx_render, toast_redirect
from ..models import (
    GradingSystem, GradeScale, AssessmentCategory
)
from core.models import SchoolSettings, Term


def _get_school_levels():
    """Return SCHOOL_LEVELS filtered by the current tenant's education system."""
    tenant = connection.tenant
    education_system = getattr(tenant, 'education_system', 'both')
    if education_system == 'basic':
        return [lvl for lvl in GradingSystem.SCHOOL_LEVELS if lvl[0] == 'BASIC']
    elif education_system == 'shs':
        return [lvl for lvl in GradingSystem.SCHOOL_LEVELS if lvl[0] == 'SHS']
    return GradingSystem.SCHOOL_LEVELS


def _safe_int(value, default=0):
    """Safely convert a value to int, returning default on failure."""
    try:
        return int(value or default)
    except (ValueError, TypeError):
        return default


def _safe_decimal_or_none(value):
    """Blank/missing stays None (no default set); invalid input also
    falls back to None rather than raising, matching _safe_int's
    fail-soft behavior - the model's own validator catches anything
    genuinely out of range on save."""
    value = (value or '').strip()
    if not value:
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None

@login_required
@admin_required
def gradebook_settings(request):
    """Gradebook settings - grading systems and categories (Admin only)."""
    grading_systems = GradingSystem.objects.prefetch_related('scales')
    categories = AssessmentCategory.objects.annotate(
        assignment_count=Count('assignments')
    ).order_by('order', 'name')

    # Check if percentages sum to 100
    total_percentage = sum(c.percentage for c in categories if c.is_active)

    school_settings = SchoolSettings.load()

    from ..utils import get_school_context

    context = {
        'grading_systems': grading_systems,
        'categories': categories,
        'total_percentage': total_percentage,
        'marks_left': 100 - total_percentage,
        'category_presets': CATEGORY_PRESETS,
        'school_settings': school_settings,
        'current_term': Term.get_current(),
        'school': get_school_context()['school'],
        # Navigation
        'breadcrumbs': [
            {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
            {'label': 'Gradebook', 'url': '/gradebook/'},
            {'label': 'Settings'},
        ],
    }

    return htmx_render(
        request,
        'gradebook/settings.html',
        'gradebook/partials/settings_content.html',
        context
    )


# ============ Report Card Configuration ============

@login_required
@admin_required
def report_card_config_update(request):
    """Update report card configuration."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    school_settings = SchoolSettings.load()

    school_settings.rc_title = request.POST.get('rc_title', 'Terminal Report Card').strip()
    school_settings.rc_display_name = request.POST.get('rc_display_name', '').strip()
    school_settings.rc_show_student_photo = 'rc_show_student_photo' in request.POST
    school_settings.rc_show_class_teacher = 'rc_show_class_teacher' in request.POST
    school_settings.rc_show_position = 'rc_show_position' in request.POST
    school_settings.rc_show_aggregate = 'rc_show_aggregate' in request.POST
    school_settings.rc_show_attendance = 'rc_show_attendance' in request.POST
    school_settings.rc_show_conduct = 'rc_show_conduct' in request.POST
    school_settings.rc_show_promotion = 'rc_show_promotion' in request.POST
    school_settings.rc_show_grading_key = 'rc_show_grading_key' in request.POST
    school_settings.rc_show_qr_code = 'rc_show_qr_code' in request.POST
    layout = request.POST.get('rc_score_layout')
    if layout in dict(SchoolSettings.RC_SCORE_LAYOUTS):
        school_settings.rc_score_layout = layout
    school_settings.save()

    # head_teacher_message lives on Term, not SchoolSettings - it's a
    # per-term note (e.g. a reopening date), not a permanent display
    # setting, so it can't be saved onto the singleton school_settings row.
    current_term = Term.get_current()
    if current_term is not None:
        current_term.head_teacher_message = request.POST.get('head_teacher_message', '').strip()
        current_term.save(update_fields=['head_teacher_message'])

    context = {
        'school_settings': school_settings,
        'current_term': current_term,
        'rc_success': True,
    }
    return render(request, 'gradebook/partials/card_report.html', context)


@login_required
@admin_required
def grade_alert_config_update(request):
    """Update grade drop alert configuration."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    school_settings = SchoolSettings.load()
    school_settings.grade_alert_enabled = 'grade_alert_enabled' in request.POST
    try:
        threshold = int(request.POST.get('grade_alert_threshold', 50))
        threshold = max(0, min(100, threshold))
    except (ValueError, TypeError):
        threshold = 50
    school_settings.grade_alert_threshold = threshold
    school_settings.grade_alert_sms_template = request.POST.get('grade_alert_sms_template', '').strip()
    school_settings.save()

    # Re-render the full settings page with all required context
    grading_systems_qs = GradingSystem.objects.prefetch_related('scales')
    categories = AssessmentCategory.objects.annotate(
        assignment_count=Count('assignments')
    ).order_by('order')
    total_percentage = sum(c.percentage for c in categories if c.is_active)

    return htmx_render(
        request,
        'gradebook/settings.html',
        'gradebook/partials/settings_content.html',
        {
            'school_settings': school_settings,
            'grading_systems': grading_systems_qs,
            'categories': categories,
            'total_percentage': total_percentage,
        },
    )


@login_required
@admin_required
def distribution_config_update(request):
    """Update report distribution configuration."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    from django.utils.dateparse import parse_datetime

    school_settings = SchoolSettings.load()
    school_settings.auto_distribute_on_lock = 'auto_distribute_on_lock' in request.POST

    scheduled_str = request.POST.get('scheduled_report_date', '').strip()
    school_settings.scheduled_report_date = parse_datetime(scheduled_str) if scheduled_str else None
    school_settings.save()

    grading_systems_qs = GradingSystem.objects.prefetch_related('scales')
    categories = AssessmentCategory.objects.annotate(
        assignment_count=Count('assignments')
    ).order_by('order')
    total_percentage = sum(c.percentage for c in categories if c.is_active)

    return htmx_render(
        request,
        'gradebook/settings.html',
        'gradebook/partials/settings_content.html',
        {
            'school_settings': school_settings,
            'grading_systems': grading_systems_qs,
            'categories': categories,
            'total_percentage': total_percentage,
        },
    )


# ============ Grading System CRUD ============

@login_required
@admin_required
def grading_system_create(request):
    """Create a new grading system (Admin only)."""
    if request.method == 'GET':
        return render(request, 'gradebook/includes/modal_grading_system.html', {
            'levels': _get_school_levels(),
        })

    if request.method != 'POST':
        return HttpResponse(status=405)

    name = request.POST.get('name', '').strip()
    level = request.POST.get('level', 'BASIC')
    description = request.POST.get('description', '').strip()

    if not name:
        return render(request, 'gradebook/includes/modal_grading_system.html', {
            'error': 'Name is required.',
            'levels': _get_school_levels(),
        })

    GradingSystem.objects.create(
        name=name,
        level=level,
        description=description,
    )

    response = HttpResponse(status=204)
    response['HX-Trigger'] = 'closeModal, refreshSettings'
    return response


@login_required
@admin_required
def grading_system_edit(request, pk):
    """Edit a grading system (Admin only)."""
    system = get_object_or_404(GradingSystem, pk=pk)

    if request.method == 'GET':
        return render(request, 'gradebook/includes/modal_grading_system.html', {
            'system': system,
            'levels': _get_school_levels(),
        })

    if request.method != 'POST':
        return HttpResponse(status=405)

    system.name = request.POST.get('name', '').strip()
    system.level = request.POST.get('level', 'BASIC')
    system.description = request.POST.get('description', '').strip()
    system.is_active = request.POST.get('is_active') == 'on'
    system.save()

    response = HttpResponse(status=204)
    response['HX-Trigger'] = 'closeModal, refreshSettings'
    return response


@login_required
@admin_required
def grading_system_delete(request, pk):
    """Delete a grading system (Admin only)."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    system = get_object_or_404(GradingSystem, pk=pk)

    if system.is_active:
        return toast_redirect(
            request,
            f'"{system.name}" is active and may be used for live grade calculation. '
            'Deactivate it (edit and uncheck Active) before deleting, or activate a '
            'replacement grading system for its level first.',
            'gradebook:settings',
        )

    system.delete()

    response = HttpResponse(status=204)
    response['HX-Trigger'] = 'refreshSettings'
    return response


# ============ Grade Scale CRUD ============

@login_required
@admin_required
def grade_scale_create(request, system_id):
    """Create a new grade scale (Admin only)."""
    system = get_object_or_404(GradingSystem, pk=system_id)

    if request.method == 'GET':
        return render(request, 'gradebook/includes/modal_grade_scale.html', {
            'system': system,
        })

    if request.method != 'POST':
        return HttpResponse(status=405)

    try:
        scale = GradeScale(
            grading_system=system,
            grade_label=request.POST.get('grade_label', '').strip(),
            min_percentage=Decimal(request.POST.get('min_percentage', '0')),
            max_percentage=Decimal(request.POST.get('max_percentage', '0')),
            aggregate_points=int(request.POST.get('aggregate_points') or 0) or None,
            interpretation=request.POST.get('interpretation', '').strip(),
            is_pass=bool(request.POST.get('is_pass')),
            is_credit=bool(request.POST.get('is_credit')),
            order=int(request.POST.get('order') or 0),
        )
        scale.full_clean()
        scale.save()
    except (ValueError, InvalidOperation, ValidationError) as e:
        error = '; '.join(e.messages) if isinstance(e, ValidationError) else str(e)
        return render(request, 'gradebook/includes/modal_grade_scale.html', {
            'system': system,
            'error': error,
        })

    response = HttpResponse(status=204)
    response['HX-Trigger'] = 'closeModal, refreshSettings'
    return response


@login_required
@admin_required
def grade_scale_edit(request, pk):
    """Edit a grade scale (Admin only)."""
    scale = get_object_or_404(GradeScale, pk=pk)

    if request.method == 'GET':
        return render(request, 'gradebook/includes/modal_grade_scale.html', {
            'system': scale.grading_system,
            'scale': scale,
        })

    if request.method != 'POST':
        return HttpResponse(status=405)

    try:
        scale.grade_label = request.POST.get('grade_label', '').strip()
        scale.min_percentage = Decimal(request.POST.get('min_percentage', '0'))
        scale.max_percentage = Decimal(request.POST.get('max_percentage', '0'))
        scale.aggregate_points = int(request.POST.get('aggregate_points') or 0) or None
        scale.interpretation = request.POST.get('interpretation', '').strip()
        scale.is_pass = bool(request.POST.get('is_pass'))
        scale.is_credit = bool(request.POST.get('is_credit'))
        scale.order = int(request.POST.get('order') or 0)
        scale.full_clean()
        scale.save()
    except (ValueError, InvalidOperation, ValidationError) as e:
        error = '; '.join(e.messages) if isinstance(e, ValidationError) else str(e)
        return render(request, 'gradebook/includes/modal_grade_scale.html', {
            'system': scale.grading_system,
            'scale': scale,
            'error': error,
        })

    response = HttpResponse(status=204)
    response['HX-Trigger'] = 'closeModal, refreshSettings'
    return response


@login_required
@admin_required
def grade_scale_delete(request, pk):
    """Delete a grade scale (Admin only)."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    scale = get_object_or_404(GradeScale, pk=pk)
    scale.delete()

    response = HttpResponse(status=204)
    response['HX-Trigger'] = 'refreshSettings'
    return response


# ============ Assessment Category CRUD ============

# Ready-made starting points for a school with no categories yet. Each
# category: (name, short name, weight, tests per term (0 = as many as
# needed), formative or summative). Schools change any of it afterwards.
F, S = AssessmentCategory.FORMATIVE, AssessmentCategory.SUMMATIVE
CATEGORY_PRESETS = {
    'ca_exam': {
        'label': 'Class assessment + exam',
        'categories': [
            ('Continuous Assessment', 'CA', 30, 0, F),
            ('End of Term Exam', 'EXAM', 70, 1, S),
        ],
    },
    'detailed': {
        'label': 'Several kinds of class work + exam',
        'categories': [
            ('Class Exercise', 'CE', 10, 0, F),
            ('Class Test', 'CT', 10, 0, F),
            ('Mid-term Test', 'MT', 20, 1, F),
            ('End of Term Exam', 'EXAM', 60, 1, S),
        ],
    },
    'shs': {
        'label': 'SHS',
        'categories': [
            ('Individual Assessment', 'IA', 10, 0, F),
            ('Mid-semester Exam', 'MS', 15, 1, F),
            ('Portfolio', 'PF', 10, 0, F),
            ('Group Work', 'GW', 15, 0, F),
            ('Supervised Termly Assessment', 'STA', 50, 1, S),
        ],
    },
}


def _others_total(category=None):
    """Weight already given to the other active categories."""
    others = AssessmentCategory.objects.filter(is_active=True)
    if category is not None:
        others = others.exclude(pk=category.pk)
    return others.aggregate(total=models.Sum('percentage'))['total'] or 0


def _earlier_terms(category):
    """Terms before the current one with tests in ``category``, newest first."""
    if category is None:
        return []
    current = Term.get_current()
    terms = Term.objects.filter(assignments__assessment_category=category).distinct()
    if current is not None:
        terms = terms.exclude(pk=current.pk).filter(start_date__lt=current.start_date)
    return list(terms.select_related('academic_year').order_by('-start_date'))


def _category_form(request, category=None, error='', values=None):
    others = _others_total(category)
    limit = category.max_assessments if category else 0
    return render(request, 'gradebook/includes/modal_category.html', {
        'category': category,
        'error': error,
        'others_total': others,
        'left': max(0, 100 - others),
        'category_types': AssessmentCategory.CATEGORY_TYPES,
        # Changing the weight or type of a category used in earlier terms
        # changes their results if they are recalculated
        'earlier_terms': _earlier_terms(category),
        # Retiring it once its replacements have tests this term stops these counting
        'tests_this_term': category.assignments.filter(term=Term.get_current()).count() if category else 0,
        # The form's answers: the category's, or what was just posted
        'v': values or {
            'name': category.name if category else '',
            'short_name': category.short_name if category else '',
            'category_type': category.category_type if category else '',
            'percentage': category.percentage if category else max(0, 100 - others),
            'tests': ('one' if limit == 1 else 'up_to' if limit > 1 else 'many') if category else 'many',
            'tests_limit': limit if limit > 1 else 5,
            'default_max_marks': category.default_max_marks if category and category.default_max_marks else '',
            'is_active': category.is_active if category else True,
        },
    })


def _save_category(request, category=None):
    """Create (``category`` None) or change a category from the plain-language form."""
    post = request.POST
    values = {
        'name': post.get('name', '').strip(),
        'short_name': post.get('short_name', '').strip().upper(),
        # No answer (an old page) keeps the category's type; a new one must say
        'category_type': post.get('category_type') or (category.category_type if category else ''),
        'percentage': post.get('percentage', '').strip(),
        # No answer (an old page) keeps the category's setting; a new one allows as many as needed.
        'tests': post.get('tests') or (
            None if category is None else
            'one' if category.max_assessments == 1 else 'up_to' if category.max_assessments else 'many'),
        'tests_limit': post.get('tests_limit', '').strip() or (str(category.max_assessments) if category else ''),
        'default_max_marks': post.get('default_max_marks', '').strip(),
        'is_active': post.get('is_active') == 'on' if category else True,
    }

    def refuse(why):
        return _category_form(request, category, error=why, values=values)

    if not values['name'] or not values['short_name']:
        return refuse('Give the category a name and a short name.')
    if len(values['short_name']) > 10:
        return refuse('The short name can be at most 10 letters.')
    if values['category_type'] not in (AssessmentCategory.FORMATIVE, AssessmentCategory.SUMMATIVE):
        return refuse('Say whether it is formative (class work) or summative (the end-of-term exam).')
    percentage = _safe_int(values['percentage'], default=-1)
    if not 0 <= percentage <= 100:
        return refuse('Its share of the final marks must be a number from 0 to 100.')
    others = _others_total(category)
    if values['is_active'] and others + percentage > 100:
        return refuse(
            f'That makes more than 100 marks: the other categories already use {others}%, '
            f'so this one can have at most {100 - others}%.'
        )
    if values['tests'] is None:
        values['tests'] = 'many'
    if values['tests'] == 'one':
        max_assessments = 1
    elif values['tests'] == 'up_to':
        max_assessments = _safe_int(values['tests_limit'], default=0)
        if max_assessments < 2:
            return refuse('For "up to", give a number of assessments, 2 or more.')
    else:
        max_assessments = 0
    default_max_marks = _safe_decimal_or_none(values['default_max_marks'])
    if values['default_max_marks'] and default_max_marks is None:
        return refuse('"Usually marked out of" must be a number.')

    if category is None:
        category = AssessmentCategory(
            order=(AssessmentCategory.objects.aggregate(m=models.Max('order'))['m'] or 0) + 1,
        )
    # Only what the form asks; position and the unused minimum stay as they were.
    category.name = values['name']
    category.short_name = values['short_name']
    category.category_type = values['category_type']
    category.percentage = percentage
    category.max_assessments = max_assessments
    category.default_max_marks = default_max_marks
    category.is_active = values['is_active']
    try:
        category.save()
    except ValidationError as e:
        return refuse('; '.join(e.messages))

    response = HttpResponse(status=204)
    response['HX-Trigger'] = 'closeModal, refreshSettings'
    return response


@login_required
@admin_required
def category_create(request):
    """Add an assessment category (Admin only)."""
    if request.method == 'GET':
        return _category_form(request)
    if request.method != 'POST':
        return HttpResponse(status=405)
    return _save_category(request)


@login_required
@admin_required
def category_edit(request, pk):
    """Change an assessment category (Admin only)."""
    category = get_object_or_404(AssessmentCategory, pk=pk)
    if request.method == 'GET':
        return _category_form(request, category)
    if request.method != 'POST':
        return HttpResponse(status=405)
    return _save_category(request, category)


@login_required
@admin_required
def category_move(request, pk, direction):
    """Move a category up or down: its place on score sheets and report cards."""
    if request.method != 'POST':
        return HttpResponse(status=405)
    categories = list(AssessmentCategory.objects.order_by('order', 'name'))
    index = next((i for i, c in enumerate(categories) if str(c.pk) == str(pk)), None)
    if index is None:
        return HttpResponse(status=404)
    other = index - 1 if direction == 'up' else index + 1
    if 0 <= other < len(categories):
        categories[index], categories[other] = categories[other], categories[index]
    for position, cat in enumerate(categories, 1):
        if cat.order != position:
            AssessmentCategory.objects.filter(pk=cat.pk).update(order=position)
    response = HttpResponse(status=204)
    response['HX-Trigger'] = 'refreshSettings'
    return response


@login_required
@admin_required
def category_preset(request):
    """Set up a school's categories from a ready-made starting point (only while it has none)."""
    if request.method != 'POST':
        return HttpResponse(status=405)
    preset = CATEGORY_PRESETS.get(request.POST.get('preset', ''))
    if preset is None or AssessmentCategory.objects.exists():
        return toast_redirect(
            request, 'Starting setups are only for a school with no categories yet.', 'gradebook:settings',
        )
    with transaction.atomic():
        for position, (name, short, weight, tests, kind) in enumerate(preset['categories'], 1):
            AssessmentCategory.objects.create(
                name=name, short_name=short, percentage=weight, max_assessments=tests,
                category_type=kind, order=position,
            )
    response = HttpResponse(status=204)
    response['HX-Trigger'] = 'refreshSettings'
    return response


@login_required
@admin_required
def category_delete(request, pk):
    """Delete an assessment category (Admin only)."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    category = get_object_or_404(AssessmentCategory, pk=pk)

    assignment_count = category.assignments.count()
    if assignment_count:
        return toast_redirect(
            request,
            f'"{category.name}" can\'t be deleted: it has {assignment_count} assessment'
            f'{"s" if assignment_count != 1 else ""}, and their marks would be lost. '
            'To stop using it, edit it and untick "In use" - its marks are kept.',
            'gradebook:settings',
        )

    category.delete()

    response = HttpResponse(status=204)
    response['HX-Trigger'] = 'refreshSettings'
    return response