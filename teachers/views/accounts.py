import logging

from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponse
from django.db import IntegrityError, transaction
from django.contrib import messages
from django.contrib.auth import login
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.html import strip_tags

from accounts.constants import INVITATION_EXPIRY_DAYS
from accounts.models import User
from accounts.services import (
    generate_temp_password, invitation_handover, password_handover,
    queue_account_email, queue_handover_email, renew_or_create_invitation,
    set_temporary_password, sms_target, text_handover_if_requested,
)
from gradebook.utils import get_school_context
from teachers.models import Teacher, TeacherInvitation
from .utils import admin_required

logger = logging.getLogger(__name__)

HANDOVER_TEMPLATE = 'accounts/partials/handover_panel.html'
ACCEPT_URL_NAME = 'teachers:accept_invitation'


def _refresh_page():
    response = HttpResponse(status=204)
    response['HX-Refresh'] = 'true'
    return response


def _pending_invitation(teacher):
    """The teacher's current pending invitation (possibly expired), if any."""
    return teacher.invitations.filter(
        status=TeacherInvitation.Status.PENDING,
    ).order_by('-created_at').first()


def _invitation_handover(request, teacher, invitation):
    return invitation_handover(
        request, invitation,
        name=teacher.full_name, phone=teacher.phone_number,
        accept_url_name=ACCEPT_URL_NAME,
    )


def _render_handover(request, handover, title, email_status=None, account_inactive=False):
    """Show the hand-over, texting it too if the admin asked."""
    return render(request, HANDOVER_TEMPLATE, {
        'handover': handover,
        'title': title,
        'email_status': email_status,
        'sms_status': text_handover_if_requested(request, handover),
        'account_inactive': account_inactive,
    })


def _password_handover_response(request, teacher, user, password, title):
    """Show a new temporary password, emailing or texting it too if the admin asked."""
    handover = password_handover(
        request, user, password, name=teacher.full_name, phone=teacher.phone_number,
    )
    email_status = None
    if request.POST.get('send_email') and user.email:
        queue_handover_email(handover, user.email, created_by=request.user)
        email_status = 'queued'
    return _render_handover(
        request, handover, title, email_status, account_inactive=not user.is_active,
    )


@admin_required
def create_account(request, pk):
    """
    Create a teacher account with a temporary password.

    The password is always shown to the admin to hand over; emailing it is
    optional because delivery can't be relied on.
    """
    teacher = get_object_or_404(Teacher, pk=pk)

    if teacher.user:
        return _refresh_page()

    if request.method == 'GET':
        return render(request, 'teachers/partials/modal_create_account.html', {
            'teacher': teacher,
            'sms_phone': sms_target(teacher.phone_number),
        })

    if request.method == 'POST':
        email = request.POST.get('email', '').strip()

        # Use teacher's email if not provided
        if not email:
            email = teacher.email

        if not email:
            return render(request, 'teachers/partials/modal_create_account.html', {
                'teacher': teacher,
                'sms_phone': sms_target(teacher.phone_number),
                'error': 'Email address is required. Please provide an email.',
            })

        # Generate temporary password
        temp_password = generate_temp_password()

        # Create user account with atomic transaction to prevent race conditions
        try:
            with transaction.atomic():
                # Re-fetch with lock to prevent race condition
                teacher = Teacher.objects.select_for_update().get(pk=pk)
                if teacher.user:
                    return _refresh_page()

                user = User.objects.create_user(
                    email=email,
                    password=temp_password,
                    first_name=teacher.first_name,
                    last_name=teacher.last_name,
                    is_teacher=True,
                    must_change_password=True,
                    profile_setup_completed=False,
                )

                teacher.user = user
                update_fields = ['user']
                if not teacher.email:
                    teacher.email = email
                    update_fields.append('email')
                teacher.save(update_fields=update_fields)
        except IntegrityError:
            return render(request, 'teachers/partials/modal_create_account.html', {
                'teacher': teacher,
                'sms_phone': sms_target(teacher.phone_number),
                'error': f"An account with email '{email}' already exists.",
            })

        return _password_handover_response(
            request, teacher, user, temp_password,
            title=f"Account created for {teacher.full_name}",
        )

    return HttpResponse(status=405)


@admin_required
def deactivate_account(request, pk):
    """Deactivate a teacher's user account."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    teacher = get_object_or_404(Teacher, pk=pk)

    if teacher.user:
        user = teacher.user
        user.is_active = False
        user.save(update_fields=['is_active'])
        messages.success(request, f"Account for {teacher.full_name} has been deactivated.")

    response = HttpResponse(status=204)
    response['HX-Refresh'] = 'true'
    return response


@admin_required
def toggle_school_admin(request, pk):
    """Toggle a teacher's school admin status."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    teacher = get_object_or_404(Teacher, pk=pk)

    if not teacher.user:
        messages.error(request, f"{teacher.full_name} does not have an account.")
        response = HttpResponse(status=204)
        response['HX-Refresh'] = 'true'
        return response

    user = teacher.user

    # Toggle the school admin status
    user.is_school_admin = not user.is_school_admin
    # School admins need is_staff=True to access certain features
    user.is_staff = user.is_school_admin
    user.save(update_fields=['is_school_admin', 'is_staff'])

    if user.is_school_admin:
        messages.success(
            request,
            f"{teacher.full_name} has been promoted to School Administrator."
        )
    else:
        messages.success(
            request,
            f"{teacher.full_name} has been demoted from School Administrator."
        )

    response = HttpResponse(status=204)
    response['HX-Refresh'] = 'true'
    return response


@admin_required
def reset_password(request, pk):
    """
    Reset a teacher's password to a temporary one the admin hands over.

    GET shows a confirm step; POST performs the reset and shows the new
    password. Emailing it is optional.
    """
    if request.method not in ('GET', 'POST'):
        return HttpResponse(status=405)

    teacher = get_object_or_404(Teacher.objects.select_related('user'), pk=pk)
    user = teacher.user
    if not user:
        return _refresh_page()

    context = {
        'name': teacher.full_name,
        'login_id': user.email,
        'post_url': reverse('teachers:reset_password', args=[teacher.pk]),
        'target': '#modal-container',
        'modal_id': 'modal_form',
        'email': user.email,
        'sms_phone': sms_target(teacher.phone_number),
    }
    if user == request.user:
        # Resetting your own password here would sign you out mid-request.
        context['error'] = "This is your own account. Use Change Password from your profile instead."
        return render(request, 'accounts/partials/reset_password_confirm.html', context)

    if request.method == 'GET':
        return render(request, 'accounts/partials/reset_password_confirm.html', context)

    temp_password = set_temporary_password(user)
    logger.info("Admin %s reset password for teacher %s", request.user.pk, teacher.pk)

    return _password_handover_response(
        request, teacher, user, temp_password,
        title=f"Password reset for {teacher.full_name}",
    )


# =============================================================================
# Invitation-based Account Creation
# =============================================================================

def queue_invitation_email(invitation, request):
    """Queue the branded invitation email; returns the email log record."""
    teacher = invitation.teacher
    accept_url = request.build_absolute_uri(reverse(ACCEPT_URL_NAME, args=[invitation.token]))

    school_ctx = get_school_context()
    school = school_ctx.get('school')
    school_name = school.display_name or school.name if school else 'School'

    html_message = render_to_string('teachers/emails/invitation_email.html', {
        'teacher': teacher,
        'invitation': invitation,
        'accept_url': accept_url,
        'expires_days': INVITATION_EXPIRY_DAYS,
        **school_ctx,
    })
    return queue_account_email(
        recipient=invitation.email,
        recipient_name=teacher.full_name,
        subject=f"You're Invited to Join {school_name}",
        body=strip_tags(html_message),
        html_body=html_message,
        created_by=request.user,
    )


@admin_required
def send_invitation(request, pk):
    """
    Invite a teacher to set their own password.

    The invite link is always shown to the admin to share directly
    (WhatsApp, QR code, copy). Emailing it is optional.
    """
    teacher = get_object_or_404(Teacher, pk=pk)

    if teacher.user:
        return _refresh_page()

    if request.method == 'GET':
        return render(request, 'teachers/partials/modal_send_invitation.html', {
            'teacher': teacher,
            'pending_invitation': _pending_invitation(teacher),
            'expiry_days': INVITATION_EXPIRY_DAYS,
            'sms_phone': sms_target(teacher.phone_number),
        })

    if request.method != 'POST':
        return HttpResponse(status=405)

    email = request.POST.get('email', '').strip() or teacher.email
    if not email:
        return render(request, 'teachers/partials/modal_send_invitation.html', {
            'teacher': teacher,
            'sms_phone': sms_target(teacher.phone_number),
            'expiry_days': INVITATION_EXPIRY_DAYS,
            'error': 'An email address is required. It is the login the teacher will use.',
        })

    if User.objects.filter(email__iexact=email).exists():
        return render(request, 'teachers/partials/modal_send_invitation.html', {
            'teacher': teacher,
            'sms_phone': sms_target(teacher.phone_number),
            'expiry_days': INVITATION_EXPIRY_DAYS,
            'error': f"An account with email '{email}' already exists.",
        })

    invitation = renew_or_create_invitation(
        teacher.invitations.filter(email__iexact=email),
        lambda: TeacherInvitation.create_for_teacher(
            teacher=teacher, email=email, created_by=request.user,
        ),
    )

    if not teacher.email:
        teacher.email = email
        teacher.save(update_fields=['email'])

    email_status = None
    if request.POST.get('send_email'):
        queue_invitation_email(invitation, request)
        email_status = 'queued'

    return _render_handover(
        request, _invitation_handover(request, teacher, invitation),
        title=f"Invite ready for {teacher.full_name}",
        email_status=email_status,
    )


@admin_required
def share_invitation(request, pk):
    """Show the pending invite link again so the admin can share it directly."""
    if request.method != 'GET':
        return HttpResponse(status=405)

    teacher = get_object_or_404(Teacher, pk=pk)
    invitation = _pending_invitation(teacher)
    if teacher.user or invitation is None or invitation.is_expired:
        return _refresh_page()

    return _render_handover(
        request, _invitation_handover(request, teacher, invitation),
        title=f"Invite for {teacher.full_name}",
    )


@admin_required
def resend_invitation(request, pk):
    """
    Email the invitation again.

    Reuses the current invite (pushing its expiry out) so a link already
    shared by hand keeps working; only an expired invite gets a new link.
    """
    if request.method != 'POST':
        return HttpResponse(status=405)

    teacher = get_object_or_404(Teacher, pk=pk)
    if teacher.user or not teacher.email:
        return _refresh_page()

    invitation = renew_or_create_invitation(
        teacher.invitations.filter(email__iexact=teacher.email),
        lambda: TeacherInvitation.create_for_teacher(
            teacher=teacher, email=teacher.email, created_by=request.user,
        ),
    )
    queue_invitation_email(invitation, request)

    return _render_handover(
        request, _invitation_handover(request, teacher, invitation),
        title=f"Invite for {teacher.full_name}",
        email_status='queued',
    )


@admin_required
def cancel_invitation(request, pk):
    """Cancel a pending invitation."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    teacher = get_object_or_404(Teacher, pk=pk)

    # Cancel all pending invitations
    cancelled = TeacherInvitation.objects.filter(
        teacher=teacher,
        status=TeacherInvitation.Status.PENDING
    ).update(status=TeacherInvitation.Status.CANCELLED)

    if cancelled:
        messages.success(request, f"Invitation for {teacher.full_name} cancelled.")
    else:
        messages.info(request, "No pending invitation to cancel.")

    response = HttpResponse(status=204)
    response['HX-Refresh'] = 'true'
    return response


def accept_invitation(request, token):
    """
    Accept an invitation and set password.
    This view is accessible without authentication.
    """
    invitation = TeacherInvitation.get_by_token(token)
    school_ctx = get_school_context()

    if not invitation:
        return render(request, 'teachers/invitation_invalid.html', {
            'reason': 'expired_or_invalid',
            **school_ctx,
        })

    teacher = invitation.teacher

    # Check if teacher already has an account (race condition check)
    if teacher.user:
        return render(request, 'teachers/invitation_invalid.html', {
            'reason': 'already_has_account',
            'teacher': teacher,
            **school_ctx,
        })

    if request.method == 'GET':
        return render(request, 'teachers/accept_invitation.html', {
            'invitation': invitation,
            'teacher': teacher,
            **school_ctx,
        })

    if request.method == 'POST':
        password = request.POST.get('password', '')
        password_confirm = request.POST.get('password_confirm', '')

        errors = []

        # Validate password using Django's built-in validators
        if password != password_confirm:
            errors.append("Passwords do not match.")
        else:
            from django.contrib.auth.password_validation import validate_password
            from django.core.exceptions import ValidationError as PasswordValidationError
            try:
                validate_password(password)
            except PasswordValidationError as e:
                errors.extend(e.messages)

        if errors:
            return render(request, 'teachers/accept_invitation.html', {
                'invitation': invitation,
                'teacher': teacher,
                'errors': errors,
                **school_ctx,
            })

        # Create user account
        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    email=invitation.email,
                    password=password,
                    first_name=teacher.first_name,
                    last_name=teacher.last_name,
                    is_teacher=True,
                    must_change_password=False,  # They just set it!
                    profile_setup_completed=False,
                )

                # Link to teacher
                teacher.user = user
                teacher.save(update_fields=['user'])

                # Also update teacher email if different
                if teacher.email != invitation.email:
                    teacher.email = invitation.email
                    teacher.save(update_fields=['email'])

                # Mark invitation as accepted
                invitation.mark_accepted()

        except IntegrityError:
            return render(request, 'teachers/accept_invitation.html', {
                'invitation': invitation,
                'teacher': teacher,
                'errors': [f"An account with email '{invitation.email}' already exists."],
                **school_ctx,
            })

        # Auto-login and redirect to profile setup
        login(request, user, backend='accounts.backends.IdentifierBackend')
        messages.success(
            request,
            "Your account has been created successfully! Let's complete your profile."
        )
        return redirect('accounts:profile_setup')

    return HttpResponse(status=405)
