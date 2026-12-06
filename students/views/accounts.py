import json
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
    invitation_handover, latest_account_email, latest_account_sms, password_handover,
    queue_account_email, queue_handover_email, renew_or_create_invitation,
    set_temporary_password, sms_target, text_handover_if_requested,
)
from gradebook.utils import get_school_context
from students.models import Guardian, GuardianInvitation
from .utils import admin_required

logger = logging.getLogger(__name__)

HANDOVER_TEMPLATE = 'accounts/partials/handover_panel.html'
ACCEPT_URL_NAME = 'students:guardian_accept_invitation'


def _pending_invitation(guardian):
    """The guardian's current pending invitation (possibly expired), if any."""
    return guardian.invitations.filter(
        status=GuardianInvitation.Status.PENDING,
    ).order_by('-created_at').first()


def _render_invitation_handover(request, guardian, invitation, title, email_status=None):
    handover = invitation_handover(
        request, invitation,
        name=guardian.full_name, phone=guardian.phone_number,
        accept_url_name=ACCEPT_URL_NAME,
    )
    return render(request, HANDOVER_TEMPLATE, {
        'handover': handover,
        'title': title,
        'email_status': email_status,
        'sms_status': text_handover_if_requested(request, handover),
    })


def queue_invitation_email(invitation, request):
    """Queue the branded guardian invitation email; returns the email log record."""
    guardian = invitation.guardian
    accept_url = request.build_absolute_uri(reverse(ACCEPT_URL_NAME, args=[invitation.token]))

    school_ctx = get_school_context()
    school = school_ctx.get('school')
    school_name = school.display_name or school.name if school else 'School'

    html_message = render_to_string('students/emails/guardian_invitation_email.html', {
        'guardian': guardian,
        'invitation': invitation,
        'accept_url': accept_url,
        'expires_days': INVITATION_EXPIRY_DAYS,
        **school_ctx,
    })
    return queue_account_email(
        recipient=invitation.email,
        recipient_name=guardian.full_name,
        subject=f"You're Invited to Join {school_name} Guardian Portal",
        body=strip_tags(html_message),
        html_body=html_message,
        created_by=request.user,
    )


def _guardian_detail_context(guardian):
    """Build the context guardian_detail_content.html needs - shared by the
    detail view itself and by every action below that redraws it."""
    wards = guardian.guardian_students.select_related(
        'student__current_class'
    ).order_by('-is_primary', 'student__last_name')

    return {
        'guardian': guardian,
        'wards': wards,
        'pending_invitation': _pending_invitation(guardian),
        'last_account_email': latest_account_email(
            guardian.email, guardian.user.email if guardian.user else None,
        ),
        'last_account_sms': latest_account_sms(guardian.phone_number),
        'breadcrumbs': [
            {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
            {'label': 'Guardians', 'url': '/students/guardians/'},
            {'label': guardian.full_name},
        ],
        'back_url': '/students/guardians/',
    }


def _render_guardian_detail(request, guardian, toast_message=None, toast_type='success', close_modal=False):
    """
    Re-render the guardian detail partial with a toast, for account-action
    views below. These used to respond with HX-Refresh (a full page reload
    of guardian_detail.html, which extends core/base.html - a template that
    never renders Django's messages framework output), so the
    messages.success()/warning() call for the outcome was invisible. This
    reloads the same content via HTMX instead and attaches the toast via
    HX-Trigger, the mechanism that actually works in this app's flows.

    HX-Retarget/HX-Reswap redirect the swap to #main-content regardless of
    which element's hx-target actually issued the request - some of these
    actions come from a plain form on the page (no explicit hx-target, so
    htmx would otherwise try to swap this whole page into that one small
    form), others from the send-invitation modal (close_modal=True closes
    it via the same global closeModal event this app already uses).
    """
    guardian.refresh_from_db()
    response = render(
        request, 'students/partials/guardian_detail_content.html',
        _guardian_detail_context(guardian)
    )
    response['HX-Retarget'] = '#main-content'
    response['HX-Reswap'] = 'innerHTML'
    triggers = {}
    if toast_message:
        triggers['showToast'] = {'message': toast_message, 'type': toast_type}
    if close_modal:
        triggers['closeModal'] = True
    if triggers:
        response['HX-Trigger'] = json.dumps(triggers)
    return response


@admin_required
def guardian_detail(request, pk):
    """Guardian detail page showing wards and account status."""
    guardian = get_object_or_404(
        Guardian.objects.prefetch_related(
            'guardian_students__student__current_class',
            'invitations'
        ).select_related('user'),
        pk=pk
    )

    context = _guardian_detail_context(guardian)

    if request.htmx:
        return render(request, 'students/partials/guardian_detail_content.html', context)
    return render(request, 'students/guardian_detail.html', context)


@admin_required
def send_invitation(request, pk):
    """
    Invite a guardian to set their own portal password.

    The invite link is always shown to the admin to share directly
    (WhatsApp, QR code, copy). Emailing it is optional.
    """
    guardian = get_object_or_404(Guardian, pk=pk)

    if guardian.user:
        return _render_guardian_detail(
            request, guardian,
            f"{guardian.full_name} already has an account.", 'warning',
            close_modal=True
        )

    if request.method == 'GET':
        return render(request, 'students/partials/modal_send_guardian_invitation.html', {
            'guardian': guardian,
            'pending_invitation': _pending_invitation(guardian),
            'expiry_days': INVITATION_EXPIRY_DAYS,
            'sms_phone': sms_target(guardian.phone_number),
        })

    if request.method != 'POST':
        return HttpResponse(status=405)

    email = request.POST.get('email', '').strip() or guardian.email
    if not email:
        return render(request, 'students/partials/modal_send_guardian_invitation.html', {
            'guardian': guardian,
            'expiry_days': INVITATION_EXPIRY_DAYS,
            'sms_phone': sms_target(guardian.phone_number),
            'error': 'An email address is required. It is the login the guardian will use.',
        })

    if User.objects.filter(email__iexact=email).exists():
        return render(request, 'students/partials/modal_send_guardian_invitation.html', {
            'guardian': guardian,
            'expiry_days': INVITATION_EXPIRY_DAYS,
            'sms_phone': sms_target(guardian.phone_number),
            'error': f"An account with email '{email}' already exists.",
        })

    invitation = renew_or_create_invitation(
        guardian.invitations.filter(email__iexact=email),
        lambda: GuardianInvitation.create_for_guardian(
            guardian=guardian, email=email, created_by=request.user,
        ),
    )

    if not guardian.email:
        guardian.email = email
        guardian.save(update_fields=['email'])

    email_status = None
    if request.POST.get('send_email'):
        queue_invitation_email(invitation, request)
        email_status = 'queued'

    return _render_invitation_handover(
        request, guardian, invitation,
        title=f"Invite ready for {guardian.full_name}",
        email_status=email_status,
    )


@admin_required
def share_invitation(request, pk):
    """Show the pending invite link again so the admin can share it directly."""
    if request.method != 'GET':
        return HttpResponse(status=405)

    guardian = get_object_or_404(Guardian, pk=pk)
    invitation = _pending_invitation(guardian)
    if guardian.user or invitation is None or invitation.is_expired:
        return _render_guardian_detail(request, guardian, close_modal=True)

    return _render_invitation_handover(
        request, guardian, invitation, title=f"Invite for {guardian.full_name}",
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

    guardian = get_object_or_404(Guardian, pk=pk)

    if guardian.user:
        return _render_guardian_detail(
            request, guardian, f"{guardian.full_name} already has an account.", 'warning',
            close_modal=True,
        )
    if not guardian.email:
        return _render_guardian_detail(
            request, guardian, f"No email address for {guardian.full_name}.", 'error',
            close_modal=True,
        )

    invitation = renew_or_create_invitation(
        guardian.invitations.filter(email__iexact=guardian.email),
        lambda: GuardianInvitation.create_for_guardian(
            guardian=guardian, email=guardian.email, created_by=request.user,
        ),
    )
    queue_invitation_email(invitation, request)

    return _render_invitation_handover(
        request, guardian, invitation,
        title=f"Invite for {guardian.full_name}",
        email_status='queued',
    )


@admin_required
def cancel_invitation(request, pk):
    """Cancel a pending invitation."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    guardian = get_object_or_404(Guardian, pk=pk)

    # Cancel all pending invitations
    cancelled = GuardianInvitation.objects.filter(
        guardian=guardian,
        status=GuardianInvitation.Status.PENDING
    ).update(status=GuardianInvitation.Status.CANCELLED)

    if cancelled:
        return _render_guardian_detail(
            request, guardian, f"Invitation for {guardian.full_name} cancelled.", 'success'
        )
    return _render_guardian_detail(
        request, guardian, "No pending invitation to cancel.", 'info'
    )


def accept_invitation(request, token):
    """
    Accept an invitation and set password.
    This view is accessible without authentication.
    """
    invitation = GuardianInvitation.get_by_token(token)
    school_ctx = get_school_context()

    if not invitation:
        return render(request, 'students/guardian_invitation_invalid.html', {
            'reason': 'expired_or_invalid',
            **school_ctx,
        })

    guardian = invitation.guardian

    # Check if guardian already has an account (race condition check)
    if guardian.user:
        return render(request, 'students/guardian_invitation_invalid.html', {
            'reason': 'already_has_account',
            'guardian': guardian,
            **school_ctx,
        })

    if request.method == 'GET':
        return render(request, 'students/guardian_accept_invitation.html', {
            'invitation': invitation,
            'guardian': guardian,
            **school_ctx,
        })

    if request.method == 'POST':
        password = request.POST.get('password', '')
        password_confirm = request.POST.get('password_confirm', '')

        errors = []

        # Validate password
        if password != password_confirm:
            errors.append("Passwords do not match.")
        else:
            from django.contrib.auth.password_validation import validate_password
            from django.core.exceptions import ValidationError as DjangoValidationError
            try:
                validate_password(password)
            except DjangoValidationError as e:
                errors.extend(e.messages)

        if errors:
            return render(request, 'students/guardian_accept_invitation.html', {
                'invitation': invitation,
                'guardian': guardian,
                'errors': errors,
                **school_ctx,
            })

        # Create user account
        try:
            with transaction.atomic():
                # Split full name for first/last name
                name_parts = guardian.full_name.split(' ', 1)
                first_name = name_parts[0]
                last_name = name_parts[1] if len(name_parts) > 1 else ''

                user = User.objects.create_user(
                    email=invitation.email,
                    password=password,
                    first_name=first_name,
                    last_name=last_name,
                    is_parent=True,
                    must_change_password=False,  # They just set it!
                    profile_setup_completed=False,
                )

                # Link to guardian
                guardian.user = user
                guardian.save(update_fields=['user'])

                # Also update guardian email if different
                if guardian.email != invitation.email:
                    guardian.email = invitation.email
                    guardian.save(update_fields=['email'])

                # Mark invitation as accepted
                invitation.mark_accepted()

        except IntegrityError:
            return render(request, 'students/guardian_accept_invitation.html', {
                'invitation': invitation,
                'guardian': guardian,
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


@admin_required
def deactivate_account(request, pk):
    """Deactivate a guardian's user account."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    guardian = get_object_or_404(Guardian, pk=pk)

    if guardian.user:
        user = guardian.user
        user.is_active = False
        user.save(update_fields=['is_active'])
        return _render_guardian_detail(
            request, guardian, f"Account for {guardian.full_name} has been deactivated.", 'success'
        )
    return _render_guardian_detail(request, guardian)


@admin_required
def activate_account(request, pk):
    """Reactivate a guardian's user account."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    guardian = get_object_or_404(Guardian, pk=pk)

    if guardian.user:
        user = guardian.user
        user.is_active = True
        user.save(update_fields=['is_active'])
        return _render_guardian_detail(
            request, guardian, f"Account for {guardian.full_name} has been reactivated.", 'success'
        )
    return _render_guardian_detail(request, guardian)


@admin_required
def reset_password(request, pk):
    """
    Reset a guardian's password to a temporary one the admin hands over.

    GET shows a confirm step; POST performs the reset and shows the new
    password. Emailing or texting it is optional.
    """
    if request.method not in ('GET', 'POST'):
        return HttpResponse(status=405)

    guardian = get_object_or_404(Guardian.objects.select_related('user'), pk=pk)
    user = guardian.user
    if not user:
        return _render_guardian_detail(request, guardian, close_modal=True)

    context = {
        'name': guardian.full_name,
        'login_id': user.email,
        'post_url': reverse('students:guardian_reset_password', args=[guardian.pk]),
        'target': '#modal-container',
        'modal_id': 'modal_form',
        'email': user.email,
        'sms_phone': sms_target(guardian.phone_number),
    }
    if user == request.user:
        context['error'] = "This is your own account. Use Change Password from your profile instead."
        return render(request, 'accounts/partials/reset_password_confirm.html', context)

    if request.method == 'GET':
        return render(request, 'accounts/partials/reset_password_confirm.html', context)

    temp_password = set_temporary_password(user)
    logger.info("Admin %s reset password for guardian %s", request.user.pk, guardian.pk)

    handover = password_handover(
        request, user, temp_password, name=guardian.full_name, phone=guardian.phone_number,
    )
    email_status = None
    if request.POST.get('send_email') and user.email:
        queue_handover_email(handover, user.email, created_by=request.user)
        email_status = 'queued'

    return render(request, HANDOVER_TEMPLATE, {
        'handover': handover,
        'title': f"Password reset for {guardian.full_name}",
        'email_status': email_status,
        'sms_status': text_handover_if_requested(request, handover),
        'account_inactive': not user.is_active,
    })
