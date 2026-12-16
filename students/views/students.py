import logging

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_POST

from academics.models import Class, StudentSubjectEnrollment
from accounts.models import User
from accounts.services import (
    generate_temp_password,
    latest_account_email,
    latest_account_sms,
    password_handover,
    queue_handover_email,
    set_temporary_password,
    sms_target,
    text_handover_if_requested,
)
from students.forms import GuardianForm, StudentForm
from students.models import Enrollment, Guardian, Student, StudentGuardian

from students import enrollment as records
from .utils import admin_required, create_enrollment_for_student, htmx_render

VALID_RELATIONSHIPS = {c[0] for c in Guardian.Relationship.choices}

logger = logging.getLogger(__name__)


@admin_required
def index(request):
    """Student list page with search and filter."""
    students = Student.objects.select_related('current_class').prefetch_related(
        Prefetch(
            'student_guardians',
            queryset=StudentGuardian.objects.filter(is_primary=True).select_related('guardian'),
            to_attr='primary_guardian_list'
        )
    ).all()

    # Search
    search = request.GET.get('search', '').strip()
    if search:
        students = students.filter(
            Q(first_name__icontains=search) |
            Q(last_name__icontains=search) |
            Q(middle_name__icontains=search) |
            Q(admission_number__icontains=search)
        )

    # Filter by class
    class_filter = request.GET.get('class', '')
    if class_filter == 'none':
        # Taken out of a class (e.g. put in the wrong one) and not placed yet
        students = students.filter(current_class__isnull=True)
    elif class_filter:
        students = students.filter(current_class_id=class_filter)

    # Filter by status
    status_filter = request.GET.get('status', '')
    if status_filter:
        students = students.filter(status=status_filter)

    # Pagination
    per_page = request.GET.get('per_page', '25')
    try:
        per_page = int(per_page)
        if per_page not in [25, 50, 100]:
            per_page = 25
    except ValueError:
        per_page = 25

    paginator = Paginator(students.order_by('-created_at'), per_page)
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)

    context = {
        'students': page_obj,
        'page_obj': page_obj,
        'paginator': paginator,
        'per_page': per_page,
        'classes': Class.objects.filter(is_active=True),
        'status_choices': Student.Status.choices,
        'search': search,
        'class_filter': class_filter,
        'status_filter': status_filter,
        'form': StudentForm(),
        'guardian_form': GuardianForm(),
        # Navigation
        'breadcrumbs': [
            {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
            {'label': 'Students'},
        ],
    }

    return htmx_render(
        request,
        'students/index.html',
        'students/partials/index_content.html',
        context
    )


def likely_duplicates(first_name, last_name, date_of_birth=None, class_obj=None):
    """
    Students who may be the child being added: same first and last name
    (case and spaces ignored) and the same date of birth; or, when either
    date of birth isn't known, the same name in the same class. Two children
    can share a name, so this only warns. Includes students who have left:
    one coming back is re-admitted, not added again.
    """
    first, last = ' '.join((first_name or '').split()), ' '.join((last_name or '').split())
    if not first or not last:
        return Student.objects.none()
    same_name = Student.objects.filter(first_name__iexact=first, last_name__iexact=last)
    match = Q()
    if date_of_birth:
        match |= Q(date_of_birth=date_of_birth)
    if class_obj is not None:
        no_birth_date = Q() if not date_of_birth else Q(date_of_birth__isnull=True)
        match |= Q(current_class=class_obj) & no_birth_date
    if not match:
        return Student.objects.none()
    return same_name.filter(match).select_related('current_class').order_by('pk')


def _warn_if_starting_later(request, student):
    """Say so when a student saved into a class isn't on its class list yet."""
    later = records.starts_later(student)
    if later:
        messages.warning(
            request,
            f"{student.first_name} starts in {later.class_assigned.name} on "
            f"{later.entry_date:%-d %b %Y}, and isn't on its class list until then.",
        )


@admin_required
def student_create(request):
    """Create a new student."""
    breadcrumbs = [
        {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
        {'label': 'Students', 'url': '/students/'},
        {'label': 'Add Student'},
    ]

    if request.method == 'GET':
        form = StudentForm()
        return htmx_render(
            request,
            'students/student_form.html',
            'students/partials/student_form_content.html',
            {
                'form': form,
                'guardian_form': GuardianForm(),
                'relationship_choices': Guardian.Relationship.choices,
                'breadcrumbs': breadcrumbs,
                'back_url': '/students/',
            }
        )

    if request.method != 'POST':
        return HttpResponse(status=405)

    form = StudentForm(request.POST, request.FILES)
    duplicates = None
    if form.is_valid() and not request.POST.get('confirm_duplicate'):
        # The same child added twice shows twice on every list; ask first
        duplicates = list(likely_duplicates(
            form.cleaned_data.get('first_name'), form.cleaned_data.get('last_name'),
            form.cleaned_data.get('date_of_birth'), form.cleaned_data.get('current_class'),
        ))
    if form.is_valid() and not duplicates:
        student = form.save()
        # Auto-create enrollment for current academic year
        enrollment, created = create_enrollment_for_student(student)
        if created:
            student.current_class = enrollment.class_assigned
            student.save()
        # Auto-enroll in class subjects (core/auto-enroll subjects)
        if student.current_class:
            StudentSubjectEnrollment.enroll_student_in_class_subjects(
                student, student.current_class
            )
        _warn_if_starting_later(request, student)
        # Redirect to edit page to add guardians
        return redirect('students:student_edit', pk=student.pk)

    return htmx_render(
        request,
        'students/student_form.html',
        'students/partials/student_form_content.html',
        {
            'form': form,
            'guardian_form': GuardianForm(),
            'relationship_choices': Guardian.Relationship.choices,
            'breadcrumbs': breadcrumbs,
            'back_url': '/students/',
            'duplicates': duplicates,
        }
    )


@admin_required
def student_edit(request, pk):
    """Edit a student."""
    student = get_object_or_404(
        Student.objects.prefetch_related('student_guardians__guardian', 'siblings'),
        pk=pk
    )
    student_guardians = student.get_guardians_with_relationships()

    breadcrumbs = [
        {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
        {'label': 'Students', 'url': '/students/'},
        {'label': student.full_name, 'url': f'/students/{pk}/'},
        {'label': 'Edit'},
    ]
    back_url = f'/students/{pk}/'

    if request.method == 'GET':
        form = StudentForm(instance=student)
        return htmx_render(
            request,
            'students/student_form.html',
            'students/partials/student_form_content.html',
            {
                'form': form,
                'student': student,
                'student_guardians': student_guardians,
                'siblings': student.siblings.all(),
                'guardian_form': GuardianForm(),
                'relationship_choices': Guardian.Relationship.choices,
                'breadcrumbs': breadcrumbs,
                'back_url': back_url,
            }
        )

    if request.method != 'POST':
        return HttpResponse(status=405)

    old_class = student.current_class
    old_status = student.status
    form = StudentForm(request.POST, request.FILES, instance=student)
    if form.is_valid():
        student = form.save()
        # Leaving closes their class records; coming back reopens or starts one.
        records.status_changed(student, old_status, by=request.user)
        # Ensure current_class is updated if changed in the form
        enrollment, created = create_enrollment_for_student(student)
        if created:
            student.current_class = enrollment.class_assigned
            student.save()
        # A corrected admission date moves the start of a new student's
        # class record too, or they'd stay off the class list until the old date
        if 'admission_date' in form.changed_data:
            records.follow_admission_date(student)
        # Sync enrollments: deactivate old class, create/reactivate new class
        StudentSubjectEnrollment.sync_enrollments_for_student(
            student, new_class=student.current_class, old_class=old_class
        )
        _warn_if_starting_later(request, student)
        return redirect('students:student_detail', pk=student.pk)

    return htmx_render(
        request,
        'students/student_form.html',
        'students/partials/student_form_content.html',
        {
            'form': form,
            'student': student,
            'student_guardians': student_guardians,
            'siblings': student.siblings.all(),
            'guardian_form': GuardianForm(),
            'relationship_choices': Guardian.Relationship.choices,
            'breadcrumbs': breadcrumbs,
            'back_url': back_url,
        }
    )


def _student_delete_blockers(student):
    """
    Why ``student`` can't be deleted: a list of plain phrases with counts
    ("5 marks in 3 subjects", ...), empty if nothing stops it. Most of a
    student's records CASCADE from Student, so anything worth keeping
    blocks deletion; only mistaken or duplicate entries should be deleted.
    """
    from academics.models import AbsenceExcuse, AttendanceRecord
    from core.models import AcademicYear
    from finance.models import Invoice, StudentScholarship
    from gradebook.models import Score, ScoreAuditLog, TermReport
    from students.models import Exeat

    def counted(n, one, many=None):
        return f'{n} {one if n == 1 else (many or one + "s")}'

    current_year = AcademicYear.get_current()
    # Earlier years, or moved on this year. A record closed only because
    # they left (e.g. admitted by mistake, then withdrawn) isn't history.
    class_history = Enrollment.objects.filter(student=student).filter(
        ~Q(academic_year=current_year)
        | Q(exit_type__in=(
            Enrollment.ExitType.PROMOTED, Enrollment.ExitType.REPEATED, Enrollment.ExitType.GRADUATED,
        ))
    )
    reasons = []
    marks = Score.objects.filter(student=student)
    n = marks.count()
    if n:
        subjects = marks.values('assignment__subject').distinct().count()
        reasons.append(f'{counted(n, "mark")} in {counted(subjects, "subject")}')
    elif ScoreAuditLog.objects.filter(student=student).exists():
        reasons.append('a history of mark changes')
    n = TermReport.objects.filter(student=student).count()
    if n:
        reasons.append(f'report cards for {counted(n, "term")}')
    n = AttendanceRecord.objects.filter(student=student).count()
    if n:
        reasons.append(f'{counted(n, "day")} on attendance registers')
    n = AbsenceExcuse.objects.filter(student=student).count()
    if n:
        reasons.append(counted(n, 'absence excuse'))
    n = Invoice.objects.filter(student=student).count()
    if n:
        reasons.append(counted(n, 'invoice'))
    n = StudentScholarship.objects.filter(student=student).count()
    if n:
        reasons.append(counted(n, 'scholarship'))
    n = Exeat.objects.filter(student=student).count()
    if n:
        reasons.append(counted(n, 'exeat'))
    if class_history.exists():
        reasons.append('class history from earlier years or promotions')
    return reasons


def _remove_student_login(student):
    """
    A deleted student's login must stop working. An account used only as
    this student's is deleted (freeing its email); one that also has another
    role just loses student access.
    """
    user = student.user
    if user is None:
        return
    other_role = (
        user.is_school_admin or user.is_teacher or user.is_parent
        or user.is_staff or user.is_superuser
    )
    if other_role:
        user.is_student = False
        user.save(update_fields=['is_student'])
    else:
        user.delete()


@admin_required
def student_delete(request, pk):
    """
    Delete a student entered by mistake. GET: the dialog - what stops it
    (see _student_delete_blockers: Score, TermReport, Invoice,
    AttendanceRecord and more CASCADE from Student, and Payment PROTECTs
    Invoice) and what to do instead, or a confirmation. POST deletes,
    removing the student's login with them.
    """
    from students.models import IN_SCHOOL_STATUSES

    if request.method not in ('GET', 'POST'):
        return HttpResponse(status=405)

    student = get_object_or_404(Student, pk=pk)
    student_name = student.full_name
    blockers = _student_delete_blockers(student)

    if request.method == 'GET' or blockers:
        return render(request, 'students/partials/student_delete.html', {
            'student': student,
            'blockers': blockers,
            'at_school': student.status in IN_SCHOOL_STATUSES,
        })

    with transaction.atomic():
        _remove_student_login(student)
        student.delete()

    messages.success(request, f'Student "{student_name}" has been deleted.')

    if request.htmx:
        response = HttpResponse(status=200)
        response['HX-Redirect'] = reverse('students:index')
        return response
    return redirect('students:index')


@admin_required
def student_detail(request, pk):
    """View student details."""
    student = get_object_or_404(
        Student.objects.select_related('current_class', 'user').prefetch_related(
            'student_guardians__guardian',
            'siblings__current_class',
            Prefetch(
                'enrollments',
                queryset=Enrollment.objects.select_related(
                    'academic_year', 'class_assigned'
                ).order_by('-academic_year__start_date')
            ),
        ),
        pk=pk
    )
    # Populate cache from prefetched data to avoid extra query
    for sg in student.student_guardians.all():
        if sg.is_primary:
            student._cached_primary_guardian = sg.guardian
            break
    else:
        student._cached_primary_guardian = None
    enrollments = student.enrollments.all()  # Uses prefetched data
    student_guardians = student.student_guardians.all()  # Uses prefetched data (guardian already select_related)

    breadcrumbs = [
        {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
        {'label': 'Students', 'url': '/students/'},
        {'label': student.full_name},
    ]

    # Left part-way through a term: do they get its report card?
    left_term = None
    if student.status in (Student.Status.WITHDRAWN, Student.Status.TRANSFERRED):
        from gradebook.term_scope import left_without_report_card

        term, _class = records.term_left_in(student)
        if term is not None:
            last_day = records.last_day_in(student, term)
            left_term = {
                'term': term, 'last_day': last_day,
                'report_card': left_without_report_card(student, term) is None,
            }

    return htmx_render(
        request,
        'students/student_detail.html',
        'students/partials/student_detail_content.html',
        {
            'student': student,
            'left_term': left_term,
            'enrollments': enrollments,
            'student_guardians': student_guardians,
            'student_siblings': student.siblings.all(),
            'last_account_email': latest_account_email(student.user.email) if student.user else None,
            'last_account_sms': latest_account_sms(_handover_phone(student)) if student.user else None,
            'breadcrumbs': breadcrumbs,
            'back_url': '/students/',
        }
    )


# ============ Student Guardian Management ============

@admin_required
@require_POST
def student_add_guardian(request, pk):
    """Add a guardian to a student."""
    student = get_object_or_404(Student, pk=pk)

    guardian_id = request.POST.get('guardian_id')
    relationship = request.POST.get('relationship', Guardian.Relationship.GUARDIAN)
    if relationship not in VALID_RELATIONSHIPS:
        relationship = Guardian.Relationship.GUARDIAN
    is_primary = request.POST.get('is_primary') == 'true'

    if not guardian_id:
        if request.htmx:
            return HttpResponse(
                '<div class="alert alert-error">Please select a guardian</div>',
                status=400
            )
        return redirect('students:student_edit', pk=pk)

    guardian = get_object_or_404(Guardian, pk=guardian_id)

    # Check if already linked
    if StudentGuardian.objects.filter(student=student, guardian=guardian).exists():
        if request.htmx:
            return HttpResponse(
                '<div class="alert alert-warning">This guardian is already linked to this student</div>',
                status=400
            )
        return redirect('students:student_edit', pk=pk)

    # Add guardian
    student.add_guardian(guardian, relationship, is_primary=is_primary)

    if request.htmx:
        # Return updated guardian list
        student_guardians = student.get_guardians_with_relationships()
        return render(request, 'students/partials/student_guardians_list.html', {
            'student': student,
            'student_guardians': student_guardians,
            'relationship_choices': Guardian.Relationship.choices,
        })

    return redirect('students:student_edit', pk=pk)


@admin_required
@require_POST
def student_remove_guardian(request, pk, guardian_pk):
    """Remove a guardian from a student."""
    student = get_object_or_404(Student, pk=pk)
    guardian = get_object_or_404(Guardian, pk=guardian_pk)

    student.remove_guardian(guardian)

    if request.htmx:
        # Return updated guardian list
        student_guardians = student.get_guardians_with_relationships()
        return render(request, 'students/partials/student_guardians_list.html', {
            'student': student,
            'student_guardians': student_guardians,
            'relationship_choices': Guardian.Relationship.choices,
        })

    return redirect('students:student_edit', pk=pk)


@admin_required
@require_POST
def student_set_primary_guardian(request, pk, guardian_pk):
    """Set a guardian as primary for a student."""
    student = get_object_or_404(Student, pk=pk)

    try:
        sg = StudentGuardian.objects.get(student=student, guardian_id=guardian_pk)
        sg.is_primary = True
        sg.save()  # This will unset other primary guardians
    except StudentGuardian.DoesNotExist:
        pass

    if request.htmx:
        student_guardians = student.get_guardians_with_relationships()
        return render(request, 'students/partials/student_guardians_list.html', {
            'student': student,
            'student_guardians': student_guardians,
            'relationship_choices': Guardian.Relationship.choices,
        })

    return redirect('students:student_edit', pk=pk)


@admin_required
@require_POST
def student_update_guardian_relationship(request, pk, guardian_pk):
    """Update the relationship type for a student-guardian link."""
    student = get_object_or_404(Student, pk=pk)
    relationship = request.POST.get('relationship', Guardian.Relationship.GUARDIAN)
    if relationship not in VALID_RELATIONSHIPS:
        relationship = Guardian.Relationship.GUARDIAN

    try:
        sg = StudentGuardian.objects.get(student=student, guardian_id=guardian_pk)
        sg.relationship = relationship
        sg.save()
    except StudentGuardian.DoesNotExist:
        pass

    if request.htmx:
        student_guardians = student.get_guardians_with_relationships()
        return render(request, 'students/partials/student_guardians_list.html', {
            'student': student,
            'student_guardians': student_guardians,
            'relationship_choices': Guardian.Relationship.choices,
        })

    return redirect('students:student_edit', pk=pk)


# ============ Student Sibling Linking ============

@admin_required
@require_POST
def student_add_sibling(request, pk):
    """Link another existing student as a sibling (mutual - links both ways)."""
    student = get_object_or_404(Student, pk=pk)
    sibling_id = request.POST.get('sibling_id')

    if not sibling_id:
        if request.htmx:
            return HttpResponse(
                '<div class="alert alert-error">Please select a student</div>',
                status=400
            )
        return redirect('students:student_edit', pk=pk)

    sibling = get_object_or_404(Student, pk=sibling_id)

    if sibling.pk == student.pk:
        if request.htmx:
            return HttpResponse(
                '<div class="alert alert-error">A student cannot be their own sibling</div>',
                status=400
            )
        return redirect('students:student_edit', pk=pk)

    student.siblings.add(sibling)

    if request.htmx:
        return render(request, 'students/partials/student_siblings_list.html', {
            'student': student,
            'siblings': student.siblings.all(),
        })

    return redirect('students:student_edit', pk=pk)


@admin_required
@require_POST
def student_remove_sibling(request, pk, sibling_pk):
    """Remove a sibling link from a student (mutual - unlinks both ways)."""
    student = get_object_or_404(Student, pk=pk)
    sibling = get_object_or_404(Student, pk=sibling_pk)

    student.siblings.remove(sibling)

    if request.htmx:
        return render(request, 'students/partials/student_siblings_list.html', {
            'student': student,
            'siblings': student.siblings.all(),
        })

    return redirect('students:student_edit', pk=pk)


@admin_required
def sibling_search(request):
    """Search for students to link as a sibling (AJAX endpoint).

    Uses a 'sibling_q' param rather than the more obvious 'q' - this
    search box lives inside the same <form> as the guardian search box
    (also named 'q'), and htmx serializes every field in the enclosing
    form on each request. With both named 'q', Django's QueryDict.get()
    silently returned whichever one rendered later in the DOM (the
    guardian field) instead of what was actually typed here, so results
    were always empty unless the unrelated guardian box also had text.
    """
    query = request.GET.get('sibling_q', '').strip()
    exclude_pk = request.GET.get('exclude')
    students = Student.objects.none()
    if len(query) > 2:
        students = Student.objects.filter(
            Q(first_name__icontains=query) |
            Q(last_name__icontains=query) |
            Q(admission_number__icontains=query)
        )
        if exclude_pk:
            excluded_student = Student.objects.filter(pk=exclude_pk).first()
            if excluded_student:
                existing_sibling_ids = excluded_student.siblings.values_list('pk', flat=True)
                students = students.exclude(pk=exclude_pk).exclude(pk__in=existing_sibling_ids)
        students = students.select_related('current_class')[:10]
    return render(request, 'students/partials/sibling_search_results.html', {
        'students': students
    })


@admin_required
def student_detail_pdf(request, pk):
    """Download PDF profile for a student."""
    import logging
    from io import BytesIO

    from django.conf import settings as django_settings
    from django.db import connection

    logger = logging.getLogger(__name__)

    student = get_object_or_404(
        Student.objects.select_related('current_class'),
        pk=pk
    )

    # Get guardians
    student_guardians = student.get_guardians_with_relationships()

    # Get enrollment history
    enrollments = student.enrollments.select_related(
        'academic_year', 'class_assigned'
    ).order_by('-academic_year__start_date')

    # Get school context with logo
    from gradebook.utils import get_school_context
    school_ctx = get_school_context(include_logo_base64=True)

    # Encode student photo if exists
    photo_base64 = None
    if student.photo:
        try:
            import base64
            import os
            photo_path = os.path.join(
                django_settings.MEDIA_ROOT,
                'schools',
                connection.schema_name,
                student.photo.name.split('/')[-1] if '/' in student.photo.name else student.photo.name
            )
            # Try direct path first
            if not os.path.exists(photo_path):
                photo_path = student.photo.path

            if os.path.exists(photo_path):
                with open(photo_path, 'rb') as f:
                    photo_data = f.read()
                    ext = os.path.splitext(photo_path)[1].lower()
                    mime_types = {
                        '.jpg': 'image/jpeg',
                        '.jpeg': 'image/jpeg',
                        '.png': 'image/png',
                        '.gif': 'image/gif',
                        '.webp': 'image/webp',
                    }
                    mime = mime_types.get(ext, 'image/jpeg')
                    photo_base64 = f"data:{mime};base64,{base64.b64encode(photo_data).decode()}"
        except (IOError, OSError, ValueError) as e:
            logger.warning(f"Could not encode student photo for {student.admission_number}: {e}")

    # Create verification record and generate QR code
    from core.models import DocumentVerification
    from core.utils import generate_verification_qr

    verification = DocumentVerification.create_for_document(
        document_type=DocumentVerification.DocumentType.STUDENT_PROFILE,
        student=student,
        title=f"Student Profile - {student.full_name}",
        user=request.user,
    )

    # Generate QR code for verification
    qr_code_base64 = generate_verification_qr(verification.verification_code, request=request)

    context = {
        'student': student,
        'student_guardians': student_guardians,
        'enrollments': enrollments,
        'school': school_ctx['school'],
        'logo_base64': school_ctx.get('logo_base64'),
        'photo_base64': photo_base64,
        'verification': verification,
        'qr_code_base64': qr_code_base64,
    }

    # Generate PDF using WeasyPrint
    try:
        from weasyprint import HTML

        html_string = render_to_string('students/student_detail_pdf.html', context)
        html = HTML(string=html_string, base_url=str(django_settings.BASE_DIR))
        pdf_buffer = BytesIO()
        html.write_pdf(pdf_buffer)
        pdf_buffer.seek(0)

        response = HttpResponse(pdf_buffer.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="student_profile_{student.admission_number}.pdf"'
        return response

    except ImportError:
        logger.error("WeasyPrint not installed")
        from django.contrib import messages
        messages.error(request, 'PDF generation is not available. WeasyPrint is not installed.')
        return redirect('students:student_detail', pk=pk)
    except Exception as e:
        import traceback
        logger.error(f"Failed to generate student PDF: {str(e)}\n{traceback.format_exc()}")
        from django.contrib import messages
        messages.error(request, 'Failed to generate PDF. Please try again or contact support.')
        return redirect('students:student_detail', pk=pk)


@admin_required
def student_create_account(request, pk):
    """
    Create a student account with a temporary password - Admin only.

    The student signs in with their admission number; an email is optional.
    """
    student = get_object_or_404(Student, pk=pk)

    # If student already has an account, redirect
    if student.user:
        messages.warning(request, f"{student.full_name} already has an account.")
        response = HttpResponse(status=204)
        response['HX-Refresh'] = 'true'
        return response

    def render_form(**extra):
        return render(request, 'students/partials/modal_create_account.html', {
            'student': student,
            'sms_phone': sms_target(_handover_phone(student)),
            **extra,
        })

    if request.method == 'GET':
        return render_form()

    if request.method == 'POST':
        # Optional: students sign in with their admission number.
        email = request.POST.get('email', '').strip() or None
        if email:
            try:
                validate_email(email)
            except ValidationError:
                return render_form(email=email, error='Enter a valid email address, or leave it blank.')

        # Generate temporary password
        temp_password = generate_temp_password()

        # Create user account with atomic transaction to prevent race conditions
        try:
            with transaction.atomic():
                # Re-check inside transaction to prevent race condition
                student = Student.objects.select_for_update().get(pk=pk)
                if student.user:
                    messages.warning(request, f"{student.full_name} already has an account.")
                    response = HttpResponse(status=204)
                    response['HX-Refresh'] = 'true'
                    return response

                user = User.objects.create_user(
                    email=email,
                    password=temp_password,
                    first_name=student.first_name,
                    last_name=student.last_name,
                    is_student=True,
                    must_change_password=True,
                )
                # Link to student
                student.user = user
                student.save(update_fields=['user'])
        except IntegrityError:
            return render_form(email=email, error=f"An account with email '{email}' already exists.")

        return _password_handover_response(
            request, student, user, temp_password,
            title=f"Account created for {student.full_name}",
        )

    return HttpResponse(status=405)


def _handover_phone(student):
    """Best number to WhatsApp a student's login to: theirs, else the primary guardian's."""
    if student.phone:
        return student.phone
    guardian = student.get_primary_guardian()
    return guardian.phone_number if guardian else ''


def _password_handover_response(request, student, user, password, title):
    """Show a new temporary password, emailing or texting it too if the admin asked."""
    handover = password_handover(
        request, user, password, name=student.full_name, phone=_handover_phone(student),
        # Easier for a child to type than an email; IdentifierBackend accepts it.
        login_id=student.admission_number,
    )
    email_status = None
    if request.POST.get('send_email') and user.email:
        queue_handover_email(handover, user.email, created_by=request.user)
        email_status = 'queued'
    return render(request, 'accounts/partials/handover_panel.html', {
        'handover': handover,
        'title': title,
        'email_status': email_status,
        'sms_status': text_handover_if_requested(request, handover),
        'account_inactive': not user.is_active,
    })


@admin_required
def student_reset_password(request, pk):
    """
    Reset a student's password to a temporary one the admin hands over.

    GET shows a confirm step; POST performs the reset and shows the new
    password. Emailing it, or texting it to the student or their primary
    guardian, is optional.
    """
    if request.method not in ('GET', 'POST'):
        return HttpResponse(status=405)

    student = get_object_or_404(Student.objects.select_related('user'), pk=pk)
    user = student.user
    if not user:
        response = HttpResponse(status=204)
        response['HX-Refresh'] = 'true'
        return response

    if request.method == 'GET':
        return render(request, 'accounts/partials/reset_password_confirm.html', {
            'name': student.full_name,
            'login_id': student.admission_number,
            'post_url': reverse('students:student_reset_password', args=[student.pk]),
            'target': '#create-account-container',
            'modal_id': 'modal_create_account',
            'email': user.email,
            'sms_phone': sms_target(_handover_phone(student)),
        })

    temp_password = set_temporary_password(user)
    logger.info("Admin %s reset password for student %s", request.user.pk, student.pk)

    return _password_handover_response(
        request, student, user, temp_password,
        title=f"Password reset for {student.full_name}",
    )
