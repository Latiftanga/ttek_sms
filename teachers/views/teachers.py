import json
import logging

from django.shortcuts import redirect, get_object_or_404
from django.urls import reverse
from django.http import HttpResponse
from django.db.models import Q
from django.contrib import messages
from django.core.paginator import Paginator

from teachers.models import Teacher, TeacherInvitation, Promotion, Qualification
from teachers.forms import TeacherForm
from academics.models import Class, ClassSubject, TimetableEntry
from students.models import Student
from accounts.services import latest_account_email, latest_account_sms

from .utils import admin_required, htmx_render

logger = logging.getLogger(__name__)


@admin_required
def index(request):
    """Teacher list page with search and filter."""
    teachers = Teacher.objects.select_related('user')

    # Search
    search = request.GET.get('search', '').strip()
    if search:
        teachers = teachers.filter(
            Q(first_name__icontains=search) |
            Q(last_name__icontains=search) |
            Q(staff_id__icontains=search)
        )

    # Filter by status. By default only teachers at the school: those who
    # have left are under "Left the school".
    status_filter = request.GET.get('status', '')
    if status_filter:
        teachers = teachers.filter(status=status_filter)
    else:
        teachers = teachers.exclude(status=Teacher.Status.INACTIVE)

    # Pagination
    per_page = request.GET.get('per_page', '25')
    try:
        per_page = int(per_page)
        if per_page not in [25, 50, 100]:
            per_page = 25
    except ValueError:
        per_page = 25

    paginator = Paginator(teachers.order_by('first_name', 'last_name'), per_page)
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)

    context = {
        'teachers': page_obj,
        'page_obj': page_obj,
        'paginator': paginator,
        'per_page': per_page,
        'status_choices': Teacher.Status.choices,
        'left_count': Teacher.objects.filter(status=Teacher.Status.INACTIVE).count(),
        'search': search,
        'status_filter': status_filter,
        # Navigation
        'breadcrumbs': [
            {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
            {'label': 'Teachers'},
        ],
    }

    return htmx_render(
        request,
        'teachers/index.html',
        'teachers/partials/index_content.html',
        context
    )


@admin_required
def teacher_create(request):
    """
    Add a teacher in one short form, their login made at the same time.

    Private schools add and lose teachers often, so this asks only who they
    are and the phone they sign in with; the rest waits for Edit. Saving
    shows the sign-in details to hand over, then offers giving them classes.
    """
    from django.db import IntegrityError, transaction
    from django.shortcuts import render
    from accounts.access import KINDS, _new_account
    from accounts.services import password_handover, school_sms_enabled, text_handover_if_requested
    from teachers.forms import QuickTeacherForm

    breadcrumbs = [
        {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
        {'label': 'Teachers', 'url': '/teachers/'},
        {'label': 'Add a teacher'},
    ]

    def show_form(form):
        return htmx_render(
            request, 'teachers/teacher_add.html', 'teachers/partials/teacher_add_content.html',
            {'form': form, 'breadcrumbs': breadcrumbs, 'sms_on': school_sms_enabled()},
        )

    if request.method == 'GET':
        return show_form(QuickTeacherForm())
    if request.method != 'POST':
        return HttpResponse(status=405)

    form = QuickTeacherForm(request.POST)
    if not form.is_valid():
        return show_form(form)
    try:
        with transaction.atomic():
            teacher = form.save()
            user, password = _new_account(KINDS['teachers'], teacher)
    except (ValueError, IntegrityError) as exc:
        form.add_error(None, f"Couldn't give them a login: {exc}." if isinstance(exc, ValueError)
                       else "Someone else was added with the same details just now. Check the teacher list.")
        return show_form(form)

    logger.info('Admin %s added teacher %s with a login', request.user.pk, teacher.pk)
    handover = password_handover(
        request, user, password, name=teacher.full_name, phone=teacher.phone_number,
    )
    response = htmx_render(
        request, 'teachers/teacher_add.html', 'teachers/partials/teacher_added_content.html',
        {
            'teacher': teacher,
            'handover': handover,
            'sms_status': text_handover_if_requested(request, handover),
            'breadcrumbs': breadcrumbs,
        },
    )
    # The temporary password is on this page: never cache it
    response['Cache-Control'] = 'no-store'
    return response


@admin_required
def teacher_left(request, pk):
    """
    "This teacher has left": their last day and who takes over each class
    and subject, then their login is switched off (teachers/leaving.py).
    """
    from datetime import date
    from django.utils import timezone
    from teachers.leaving import current_duties, other_teachers, record_leaving

    teacher = get_object_or_404(Teacher, pk=pk)
    detail_url = reverse('teachers:teacher_detail', args=[teacher.pk])
    if teacher.status == Teacher.Status.INACTIVE:
        return redirect(detail_url)
    duties = current_duties(teacher)
    others = list(other_teachers(teacher))
    today = timezone.localdate()
    error = ''

    if request.method == 'POST':
        if teacher.user_id and teacher.user_id == request.user.pk:
            error = "You can't record yourself as having left: you'd lose your own login."
        else:
            try:
                last_day = date.fromisoformat(request.POST.get('last_day', '')) if request.POST.get('last_day') else today
            except ValueError:
                last_day = None
            by_pk = {str(t.pk): t for t in others}
            takers = {d.key: by_pk.get(request.POST.get(d.key, '')) for d in duties}
            if last_day is None:
                error = 'Enter their last day, or leave it blank for today.'
            elif last_day > today:
                error = "Their last day can't be in the future. Come back on the day they leave."
            else:
                handed = record_leaving(teacher, last_day, takers, by=request.user)
                nobody = len(duties) - handed
                message = f'{teacher.full_name} has left. Their login no longer works.'
                if nobody:
                    message += f' {nobody} class{"es" if nobody != 1 else ""} or subject{"s" if nobody != 1 else ""} still need a teacher.'
                messages.success(request, message)
                if request.htmx:
                    response = HttpResponse(status=204)
                    response['HX-Redirect'] = detail_url
                    return response
                return redirect(detail_url)

    return htmx_render(
        request, 'teachers/teacher_left.html', 'teachers/partials/teacher_left_content.html',
        {
            'teacher': teacher, 'duties': duties, 'others': others, 'today': today, 'error': error,
            'posted': request.POST if request.method == 'POST' else {},
            'breadcrumbs': [
                {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
                {'label': 'Teachers', 'url': '/teachers/'},
                {'label': teacher.full_name, 'url': detail_url},
                {'label': 'Has left'},
            ],
        },
    )


@admin_required
def teacher_came_back(request, pk):
    """Undo "has left": active again, login working again. Their old classes aren't given back."""
    from teachers.leaving import record_return

    if request.method != 'POST':
        return HttpResponse(status=405)
    teacher = get_object_or_404(Teacher, pk=pk)
    if teacher.status == Teacher.Status.INACTIVE:
        record_return(teacher, by=request.user)
        messages.success(request, f'Welcome back, {teacher.full_name}. Their login works again; give them their classes.')
    detail_url = reverse('teachers:teacher_detail', args=[teacher.pk]) + '?tab=classes'
    if request.htmx:
        response = HttpResponse(status=204)
        response['HX-Redirect'] = detail_url
        return response
    return redirect(detail_url)


@admin_required
def teacher_edit(request, pk):
    """Edit an existing teacher."""
    teacher = get_object_or_404(Teacher, pk=pk)

    breadcrumbs = [
        {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
        {'label': 'Teachers', 'url': '/teachers/'},
        {'label': teacher.full_name, 'url': f'/teachers/{pk}/'},
        {'label': 'Edit'},
    ]
    back_url = f'/teachers/{pk}/'

    if request.method == 'GET':
        form = TeacherForm(instance=teacher)
        return htmx_render(
            request,
            'teachers/teacher_form.html',
            'teachers/partials/teacher_form_content.html',
            {'form': form, 'teacher': teacher, 'breadcrumbs': breadcrumbs, 'back_url': back_url}
        )

    if request.method != 'POST':
        return HttpResponse(status=405)

    form = TeacherForm(request.POST, request.FILES, instance=teacher)
    if form.is_valid():
        form.save()
        messages.success(request, "Teacher details updated.")
        return redirect('teachers:teacher_detail', pk=teacher.pk)

    return htmx_render(
        request,
        'teachers/teacher_form.html',
        'teachers/partials/teacher_form_content.html',
        {'form': form, 'teacher': teacher, 'breadcrumbs': breadcrumbs, 'back_url': back_url}
    )


@admin_required
def teacher_detail(request, pk):
    """View teacher details with classes, subjects, and workload."""
    teacher = get_object_or_404(
        Teacher.objects.select_related('user'),
        pk=pk
    )

    # Get assignments and workload from shared helper
    assignments_ctx = get_teacher_assignments_context(teacher)
    workload = assignments_ctx['workload']
    subject_assignments = assignments_ctx['subject_assignments']
    homeroom_classes = assignments_ctx['homeroom_classes']

    # Promotions and qualifications for detail tabs
    promotions = Promotion.objects.filter(teacher=teacher).order_by('-date_promoted')
    qualifications = Qualification.objects.filter(teacher=teacher).order_by('-date_ended')

    # Get pending invitation if teacher has no account
    pending_invitation = None
    if not teacher.user:
        pending_invitation = TeacherInvitation.objects.filter(
            teacher=teacher,
            status=TeacherInvitation.Status.PENDING
        ).order_by('-created_at').first()
    last_account_email = latest_account_email(
        teacher.email,
        teacher.user.email if teacher.user else None,
        pending_invitation.email if pending_invitation else None,
    )

    classes_list = assignments_ctx['classes_list']

    return htmx_render(
        request,
        'teachers/teacher_detail.html',
        'teachers/partials/teacher_detail_content.html',
        {
            'teacher': teacher,
            'homeroom_classes': homeroom_classes,
            'subject_assignments': subject_assignments,
            'classes_list': classes_list,
            'workload': workload,
            'promotions': promotions,
            'qualifications': qualifications,
            'class_teacher_history': teacher.class_teacher_assignments.select_related(
                'class_assigned', 'academic_year',
            ),
            'subject_teacher_history': teacher.subject_teacher_assignments.select_related(
                'class_assigned', 'subject', 'academic_year',
            ),
            'pending_invitation': pending_invitation,
            'last_account_email': last_account_email,
            'last_account_sms': latest_account_sms(teacher.phone_number),
            # Navigation
            'breadcrumbs': [
                {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
                {'label': 'Teachers', 'url': '/teachers/'},
                {'label': teacher.full_name},
            ],
            'back_url': '/teachers/',
        }
    )


@admin_required
def teacher_detail_pdf(request, pk):
    """Download PDF profile for a teacher."""
    from io import BytesIO
    from django.template.loader import render_to_string
    from django.conf import settings as django_settings
    from django.db import connection

    teacher = get_object_or_404(
        Teacher.objects.select_related('user'),
        pk=pk
    )

    # Reuse shared helper for assignments/workload
    assignments_ctx = get_teacher_assignments_context(teacher)
    workload = assignments_ctx['workload']
    subject_assignments = assignments_ctx['subject_assignments']
    homeroom_classes = assignments_ctx['homeroom_classes']
    workload['homeroom_classes'] = homeroom_classes.count()

    # Get school context with logo
    from gradebook.utils import get_school_context
    school_ctx = get_school_context(include_logo_base64=True)

    # Encode teacher photo if exists
    photo_base64 = None
    if teacher.photo:
        try:
            import base64
            import os
            photo_path = os.path.join(
                django_settings.MEDIA_ROOT,
                'schools',
                connection.schema_name,
                teacher.photo.name.split('/')[-1] if '/' in teacher.photo.name else teacher.photo.name
            )
            # Try direct path first
            if not os.path.exists(photo_path):
                photo_path = teacher.photo.path

            if os.path.exists(photo_path):
                with open(photo_path, 'rb') as f:
                    photo_data = f.read()
                    ext = os.path.splitext(photo_path)[1].lower()
                    mime_types = {
                        '.jpg': 'image/jpeg',
                        '.jpeg': 'image/jpeg',
                        '.png': 'image/png',
                        '.gif': 'image/gif',
                    }
                    mime = mime_types.get(ext, 'image/jpeg')
                    photo_base64 = f"data:{mime};base64,{base64.b64encode(photo_data).decode()}"
        except Exception as e:
            logger.debug(f"Could not encode teacher photo: {e}")

    # Create verification record and generate QR code
    from core.models import DocumentVerification
    from core.utils import generate_verification_qr

    verification = DocumentVerification.create_for_document(
        document_type=DocumentVerification.DocumentType.STAFF_PROFILE,
        teacher=teacher,
        title=f"Staff Record - {teacher.full_name}",
        user=request.user,
    )

    # Generate QR code for verification
    qr_code_base64 = generate_verification_qr(verification.verification_code, request=request)

    # Promotions and qualifications
    promotions = Promotion.objects.filter(teacher=teacher).order_by('-date_promoted')
    qualifications = Qualification.objects.filter(teacher=teacher).order_by('-date_ended')

    context = {
        'teacher': teacher,
        'homeroom_classes': homeroom_classes,
        'subject_assignments': subject_assignments,
        'workload': workload,
        'promotions': promotions,
        'qualifications': qualifications,
        'school': school_ctx['school'],
        'logo_base64': school_ctx.get('logo_base64'),
        'photo_base64': photo_base64,
        'verification': verification,
        'qr_code_base64': qr_code_base64,
    }

    # Generate PDF using WeasyPrint
    try:
        from weasyprint import HTML

        html_string = render_to_string('teachers/teacher_detail_pdf.html', context)
        html = HTML(string=html_string, base_url=str(django_settings.BASE_DIR))
        pdf_buffer = BytesIO()
        html.write_pdf(pdf_buffer)
        pdf_buffer.seek(0)

        response = HttpResponse(pdf_buffer.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="staff_record_{teacher.staff_id}.pdf"'
        return response

    except ImportError:
        logger.error("WeasyPrint not installed")
        messages.error(request, 'PDF generation is not available. WeasyPrint is not installed.')
        return redirect('teachers:teacher_detail', pk=pk)
    except Exception as e:
        import traceback
        logger.error(f"Failed to generate teacher PDF: {str(e)}\n{traceback.format_exc()}")
        messages.error(request, 'Failed to generate PDF. Please try again or contact support.')
        return redirect('teachers:teacher_detail', pk=pk)


@admin_required
def teacher_delete(request, pk):
    """Delete a teacher."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    teacher = get_object_or_404(Teacher, pk=pk)
    teacher_name = teacher.full_name
    if teacher.class_teacher_assignments.exists() or teacher.subject_teacher_assignments.exists():
        # Who taught which class and subject is school history (report cards name class teachers).
        message = (
            f'Cannot delete "{teacher_name}" - they have a record as a class or subject teacher. '
            f'Use "This teacher has left" on their page instead: it keeps their history.'
        )
        if request.htmx:
            response = HttpResponse(status=204)
            response['HX-Trigger'] = json.dumps({'showToast': {'message': message, 'type': 'error'}})
            return response
        messages.error(request, message)
        return redirect('teachers:teacher_detail', pk=pk)
    teacher.delete()

    messages.success(request, f'Teacher "{teacher_name}" has been deleted.')

    if request.htmx:
        response = HttpResponse(status=200)
        response['HX-Redirect'] = reverse('teachers:index')
        return response
    return redirect('teachers:index')


def get_teacher_assignments_context(teacher):
    """Get context for teacher assignments (for OOB swaps)."""
    # Subject assignments
    subject_assignments = ClassSubject.objects.filter(
        teacher=teacher
    ).select_related('class_assigned', 'subject').order_by(
        'class_assigned__level_number', 'class_assigned__name', 'subject__name'
    )

    # Calculate workload stats
    classes_taught = subject_assignments.values('class_assigned').distinct().count()
    subjects_taught = subject_assignments.values('subject').distinct().count()

    class_ids = subject_assignments.values_list('class_assigned_id', flat=True).distinct()
    total_students = Student.objects.filter(
        current_class_id__in=class_ids,
        status='active'
    ).count()

    periods_per_week = TimetableEntry.objects.filter(
        class_subject__teacher=teacher
    ).count()

    homeroom_classes = Class.objects.filter(
        class_teacher=teacher,
        is_active=True
    )

    workload = {
        'classes_taught': classes_taught,
        'subjects_taught': subjects_taught,
        'total_students': total_students,
        'periods_per_week': periods_per_week,
    }

    # Group assignments by class
    homeroom_ids = set(homeroom_classes.values_list('id', flat=True))
    classes_grouped = {}
    for assignment in subject_assignments:
        cls = assignment.class_assigned
        if cls.id not in classes_grouped:
            classes_grouped[cls.id] = {
                'class': cls,
                'is_homeroom': cls.id in homeroom_ids,
                'subjects': [],
                'assignments': [],
            }
        classes_grouped[cls.id]['subjects'].append(assignment.subject)
        classes_grouped[cls.id]['assignments'].append(assignment)

    classes_list = sorted(classes_grouped.values(), key=lambda x: x['class'].name)

    return {
        'teacher': teacher,
        'subject_assignments': subject_assignments,
        'classes_list': classes_list,
        'workload': workload,
        'homeroom_classes': homeroom_classes,
    }


@admin_required
def assign_lesson(request, pk):
    """Assign a lesson (class + subject) to a teacher."""
    import json
    from django.shortcuts import render
    from academics.models import Subject

    teacher = get_object_or_404(Teacher, pk=pk)

    # Get all active classes and subjects
    classes = Class.objects.filter(is_active=True).order_by('level_number', 'name')
    subjects = Subject.objects.filter(is_active=True).order_by('name')

    # Get existing assignments for this teacher
    existing_assignments = list(
        ClassSubject.objects.filter(teacher=teacher).values_list('class_assigned_id', 'subject_id')
    )
    # Convert to JSON format for Alpine.js: ["class_id-subject_id", ...]
    existing_assignments_json = json.dumps([f"{c}-{s}" for c, s in existing_assignments])

    if request.method == 'GET':
        return htmx_render(
            request,
            'teachers/partials/modal_assign_lesson.html',
            'teachers/partials/modal_assign_lesson.html',
            {
                'teacher': teacher,
                'classes': classes,
                'subjects': subjects,
                'existing_assignments_json': existing_assignments_json,
            }
        )

    if request.method == 'POST':
        class_id = request.POST.get('class_id')
        subject_id = request.POST.get('subject_id')

        if not class_id or not subject_id:
            messages.error(request, "Please select both a class and a subject.")
            return HttpResponse(status=400)

        class_obj = get_object_or_404(Class, pk=class_id)
        subject = get_object_or_404(Subject, pk=subject_id)

        # Check if already assigned to this teacher
        existing = ClassSubject.objects.filter(
            class_assigned=class_obj,
            subject=subject,
            teacher=teacher
        ).exists()

        if existing:
            # Return modal with warning
            context = get_teacher_assignments_context(teacher)
            context['message'] = f"{teacher.full_name} is already assigned to {subject.name} in {class_obj.name}"
            context['is_warning'] = True
            return render(request, 'teachers/partials/modal_assign_lesson_success.html', context)

        # Check if this class-subject combination already exists
        class_subject, created = ClassSubject.objects.get_or_create(
            class_assigned=class_obj,
            subject=subject,
            defaults={'teacher': teacher}
        )

        message = ""
        if not created:
            if class_subject.teacher == teacher:
                message = f"Already assigned: {subject.name} in {class_obj.name}"
            else:
                # Update the teacher for this assignment
                old_teacher = class_subject.teacher
                class_subject.teacher = teacher
                class_subject.save(update_fields=['teacher'])
                if old_teacher:
                    message = f"Reassigned {subject.name} in {class_obj.name} from {old_teacher.full_name} to {teacher.full_name}"
                else:
                    message = f"Assigned {subject.name} in {class_obj.name} to {teacher.full_name}"
        else:
            message = f"Assigned {subject.name} in {class_obj.name} to {teacher.full_name}"

        # Return success template with OOB swaps
        context = get_teacher_assignments_context(teacher)
        context['message'] = message
        return render(request, 'teachers/partials/modal_assign_lesson_success.html', context)

    return HttpResponse(status=405)


@admin_required
def unassign_lesson(request, pk, assignment_pk):
    """Remove a lesson assignment from a teacher."""
    from django.shortcuts import render

    if request.method != 'POST':
        return HttpResponse(status=405)

    teacher = get_object_or_404(Teacher, pk=pk)
    assignment = get_object_or_404(ClassSubject, pk=assignment_pk, teacher=teacher)

    # Remove the teacher from this assignment (don't delete the ClassSubject)
    subject_name = assignment.subject.name
    class_name = assignment.class_assigned.name
    assignment.teacher = None
    assignment.save(update_fields=['teacher'])

    message = f"Removed {subject_name} in {class_name} from {teacher.full_name}"

    # Return success template with OOB swaps
    context = get_teacher_assignments_context(teacher)
    context['message'] = message
    context['is_removal'] = True
    return render(request, 'teachers/partials/modal_assign_lesson_success.html', context)
