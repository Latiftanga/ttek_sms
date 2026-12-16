"""Recording a student leaving the school, and re-admitting them."""
import json

from django.contrib import messages
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date

from academics.models import Class, StudentSubjectEnrollment
from students import enrollment as records
from students.models import IN_SCHOOL_STATUSES, Enrollment, Student

from .utils import admin_required

# Students who left the school and can be re-admitted (graduates finished it).
LEFT = (Student.Status.WITHDRAWN, Student.Status.TRANSFERRED)


def _back_to_student(request, student, message):
    """Close the dialog and reload the student page with ``message``."""
    messages.success(request, message)
    response = HttpResponse(status=204)
    response['HX-Redirect'] = reverse('students:student_detail', args=[student.pk])
    return response


@admin_required
def student_leave(request, pk):
    """Record that a student left the school: how, their last day, and a note."""
    student = get_object_or_404(Student, pk=pk)
    if student.status not in IN_SCHOOL_STATUSES:
        return HttpResponse(f'{student.full_name} is not at the school.', status=400)

    error = ''
    if request.method == 'POST':
        exit_type = request.POST.get('exit_type', '')
        last_day_text = request.POST.get('last_day', '').strip()
        last_day = parse_date(last_day_text) if last_day_text else None
        if exit_type not in records.LEAVING_CHOICES:
            error = 'Choose how they left.'
        elif last_day_text and last_day is None:
            error = 'Last day at school isn\'t a valid date.'
        else:
            error = records.record_leaving(
                student, exit_type, last_day, request.POST.get('note', '').strip(), by=request.user,
                report_card=request.POST.get('report_card') == 'on',
            )
            if not error:
                return _back_to_student(request, student, f'Recorded that {student.full_name} left the school.')
            error = error[0].upper() + error[1:] + '.'

    from core.models import Term

    return render(request, 'students/partials/student_leave.html', {
        'student': student,
        'current_term': Term.get_current(),
        'choices': [(value, label) for value, (label, _) in records.LEAVING_CHOICES.items()],
        'today': timezone.localdate(),
        'error': error,
        'posted': request.POST,
    })


@admin_required
def student_readmit(request, pk):
    """A student who left is back: choose their class; their records reopen or start again."""
    student = get_object_or_404(Student, pk=pk)
    if student.status not in LEFT:
        return HttpResponse(f'{student.full_name} hasn\'t left the school.', status=400)

    classes = Class.objects.filter(is_active=True).order_by('level_type', 'level_number', 'name')
    error = ''
    if request.method == 'POST':
        class_obj = classes.filter(pk=request.POST.get('class_id') or 0).first()
        if class_obj is None:
            error = 'Choose the class they are joining.'
        else:
            old_class = student.current_class
            with transaction.atomic():
                student.current_class = class_obj
                student.status = Student.Status.ACTIVE
                student.save(update_fields=['current_class', 'status', 'updated_at'])
                records.readmit(student, by=request.user)
                StudentSubjectEnrollment.sync_enrollments_for_student(
                    student, new_class=class_obj, old_class=old_class,
                )
            if not records.open_records(student).exists():
                # Nothing to reopen and no record could be started (e.g. this
                # year's record was closed out by promotion): say so rather
                # than leave them silently off class lists.
                messages.warning(
                    request,
                    f'{student.full_name} is active again, but has no class record for this year, so they '
                    f'won\'t appear on class lists yet. Ask your administrator to run the class records check.',
                )
            return _back_to_student(request, student, f'{student.full_name} re-admitted into {class_obj.name}.')

    last = Enrollment.objects.filter(student=student).order_by('-academic_year__start_date').first()
    return render(request, 'students/partials/student_readmit.html', {
        'student': student,
        'classes': classes,
        'default_class_id': student.current_class_id or (last.class_assigned_id if last else None),
        'error': error,
    })


@admin_required
def student_report_card_on_leaving(request, pk):
    """Give, or stop giving, a report card for the term a student left in."""
    if request.method != 'POST':
        return HttpResponse(status=405)
    student = get_object_or_404(Student, pk=pk)
    give = request.POST.get('give') == '1'
    term = records.set_report_card_on_leaving(student, give)
    if term is None:
        return HttpResponse(f"{student.full_name} didn't leave part-way through a term.", status=400)
    message = (
        f'{student.full_name} will get a report card for {term}. Recalculate the class to give them a position.'
        if give else
        f'{student.full_name} won\'t get a report card for {term}. Recalculate the class to update positions.'
    )
    if request.POST.get('from') == 'reports':
        response = HttpResponse(status=204)
        response['HX-Trigger'] = json.dumps({
            'showToast': {'message': message, 'type': 'success'}, 'refreshReports': True,
        })
        return response
    return _back_to_student(
        request, student,
        f'{student.full_name} will get a report card for {term}. Recalculate the class to give them a position.'
        if give else
        f'{student.full_name} won\'t get a report card for {term}. Recalculate the class to update positions.',
    )
