"""Users & Access: everyone's sign-in status in one place, with bulk actions."""
import json
from urllib.parse import urlencode

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_POST

from core.utils import admin_required, generate_qr_code_base64, htmx_render

from .lockouts import locked_user_ids, unlock
from .access import (
    KINDS,
    MAX_BATCH,
    Status,
    people,
    prepare_login_slips,
    set_accounts_active,
    status_counts,
)

PER_PAGE_CHOICES = (25, 50, 100)


def _kind(key):
    try:
        return KINDS[key]
    except KeyError:
        raise Http404 from None


def _filters(params):
    return {
        'search': params.get('search', '').strip(),
        'status': params.get('status', ''),
        'class_id': params.get('class', ''),
    }


def _list_context(request, kind, params):
    filters = _filters(params)
    try:
        per_page = int(params.get('per_page', 50))
    except ValueError:
        per_page = 50
    if per_page not in PER_PAGE_CHOICES:
        per_page = 50

    page = Paginator(people(kind, **filters), per_page).get_page(params.get('page'))
    # Current view minus the page number, for pagination and tab links.
    query = urlencode({k: v for k, v in {
        'kind': kind.key, 'search': filters['search'], 'status': filters['status'],
        'class': filters['class_id'], 'per_page': per_page,
    }.items() if v})
    counts = status_counts(kind, search=filters['search'], class_id=filters['class_id'])
    context = {
        'kind': kind,
        'kinds': KINDS.values(),
        'page_obj': page,
        'query': query,
        'per_page': per_page,
        'per_page_choices': PER_PAGE_CHOICES,
        'status_summary': [
            (value, label, counts[value]) for value, label in Status.CHOICES
        ],
        'total': sum(counts.values()),
        'status_labels': Status.LABELS,
        'max_batch': MAX_BATCH,
        'search': filters['search'],
        'status_filter': filters['status'],
        'class_filter': filters['class_id'],
        'breadcrumbs': [
            {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
            {'label': 'Users & Access'},
        ],
    }
    if kind.key == 'students':
        from academics.models import Class
        context['classes'] = Class.objects.filter(is_active=True).order_by('name')
    locked = locked_user_ids()
    context['locked_user_ids'] = locked
    context['locked_on_page'] = sum(1 for person in page if person.user_id in locked)
    context['cooloff_minutes'] = int(settings.AXES_COOLOFF_TIME * 60)
    return context


@admin_required
def users_access(request):
    """List students, teachers or guardians with their account status."""
    kind = _kind(request.GET.get('kind', 'students'))
    return htmx_render(
        request,
        'accounts/access/index.html',
        'accounts/access/partials/index_content.html',
        _list_context(request, kind, request.GET),
    )


def _selected_ids(request, kind):
    """The ticked people's ids (well-formed ones only), capped at one batch."""
    pk_field = kind.model._meta.pk
    ids = []
    for raw in request.POST.getlist('ids')[:MAX_BATCH]:
        try:
            ids.append(pk_field.to_python(raw))
        except ValidationError:
            continue
    return ids


@admin_required
@require_POST
def users_access_slips(request, kind):
    """
    Create or reset accounts for the selected people and show printable
    login slips. Opens in its own tab; the passwords are shown only here.
    """
    kind = _kind(kind)
    pks = _selected_ids(request, kind)
    batch = prepare_login_slips(request, kind, pks)
    login_url = request.build_absolute_uri(reverse('accounts:login'))
    response = render(request, 'accounts/access/login_slips.html', {
        'kind': kind,
        'batch': batch,
        'login_url': login_url,
        'login_qr': generate_qr_code_base64(login_url) if batch.slips else '',
    })
    # Passwords must not be cached or restored from history.
    response['Cache-Control'] = 'no-store'
    return response


@admin_required
@require_POST
def users_access_set_active(request, kind):
    """Activate or deactivate the selected accounts, then refresh the list."""
    kind = _kind(kind)
    active = request.POST.get('action') == 'activate'
    changed = set_accounts_active(request, kind, _selected_ids(request, kind), active)

    # Re-render with the filters the admin was looking at (sent as hidden fields).
    response = render(
        request, 'accounts/access/partials/index_content.html',
        _list_context(request, kind, request.POST),
    )
    verb = 'activated' if active else 'deactivated'
    message = f"{changed} account{'s' if changed != 1 else ''} {verb}." if changed else f"No accounts needed to be {verb}."
    response['HX-Trigger'] = json.dumps({'showToast': {'message': message, 'type': 'success' if changed else 'info'}})
    return response


@admin_required
@require_POST
def users_access_unlock(request, kind):
    """Lift sign-in lockouts for the selected people, then refresh the list."""
    kind = _kind(kind)
    users = [
        person.user for person in
        kind.model.objects.filter(pk__in=_selected_ids(request, kind), user__isnull=False).select_related('user')
    ]
    unlocked = unlock(users)

    response = render(
        request, 'accounts/access/partials/index_content.html',
        _list_context(request, kind, request.POST),
    )
    message = (
        f"{unlocked} {'person' if unlocked == 1 else 'people'} can sign in again."
        if unlocked else 'None of the selected people were locked out.'
    )
    response['HX-Trigger'] = json.dumps({'showToast': {'message': message, 'type': 'success' if unlocked else 'info'}})
    return response
