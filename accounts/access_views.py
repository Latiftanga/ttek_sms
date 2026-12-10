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

    locked = locked_user_ids()
    status = filters.pop('status')
    everyone = people(kind, **filters)
    if status == Status.LOCKED:
        shown = everyone.filter(user_id__in=locked)
    elif status == Status.NO_ACCOUNT:
        shown = everyone.filter(access_status__in=Status.WITHOUT_LOGIN)
    else:
        shown = people(kind, status=status, **filters)
    page = Paginator(shown, per_page).get_page(params.get('page'))
    filters['status'] = status
    # Current view minus the page number, for pagination and tab links.
    query = urlencode({k: v for k, v in {
        'kind': kind.key, 'search': filters['search'], 'status': filters['status'],
        'class': filters['class_id'], 'per_page': per_page,
    }.items() if v})
    counts = status_counts(kind, search=filters['search'], class_id=filters['class_id'])
    locked_count = everyone.filter(user_id__in=locked).count() if locked else 0
    without_login = sum(counts[s] for s in Status.WITHOUT_LOGIN)
    # Filter chips in plain words; the rarer ones only when someone is in them
    chips = [
        (Status.NO_ACCOUNT, 'No login yet', without_login),
        (Status.NEVER_SIGNED_IN, Status.LABELS[Status.NEVER_SIGNED_IN], counts[Status.NEVER_SIGNED_IN]),
        (Status.LOCKED, Status.LABELS[Status.LOCKED], locked_count),
        (Status.ACTIVE, Status.LABELS[Status.ACTIVE], counts[Status.ACTIVE]),
        (Status.DEACTIVATED, Status.LABELS[Status.DEACTIVATED], counts[Status.DEACTIVATED]),
    ]
    chips = [c for c in chips if c[2] or c[0] in (Status.NO_ACCOUNT, Status.NEVER_SIGNED_IN, Status.ACTIVE)]
    context = {
        'kind': kind,
        'kinds': KINDS.values(),
        'page_obj': page,
        'query': query,
        'per_page': per_page,
        'per_page_choices': PER_PAGE_CHOICES,
        'chips': chips,
        'without_login': without_login,
        'locked_count': locked_count,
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
        classes = list(Class.objects.filter(is_active=True).order_by('level_type', 'level_number', 'name'))
        context['classes'] = classes
        context['chosen_class'] = next((c for c in classes if str(c.pk) == filters['class_id']), None)
    elif kind.key == 'teachers':
        from teachers.models import Teacher
        context['left_count'] = Teacher.objects.filter(status=Teacher.Status.INACTIVE).count()
    # "Give them all logins" covers one class of students at a time, or all teachers/parents
    context['can_give_all'] = without_login and (kind.key != 'students' or context['chosen_class'])
    context['locked_user_ids'] = locked
    context['cooloff_minutes'] = int(settings.AXES_COOLOFF_TIME * 60)
    return context


@admin_required
def users_access(request):
    """List students, teachers or guardians with their account status."""
    kind = _kind(request.GET.get('kind', 'teachers'))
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
    if request.POST.get('without_login'):
        # "Give them all logins": everyone shown (one class, for students) who has none
        filters = _filters(request.POST)
        filters['status'] = ''
        pks = list(
            people(kind, **filters).filter(access_status__in=Status.WITHOUT_LOGIN)
            .values_list('pk', flat=True)[:MAX_BATCH]
        )
    else:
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

    params = request.POST.copy()
    if params.get('status') == Status.LOCKED:
        params['status'] = ''  # nobody left to show under "Locked out"
    response = render(
        request, 'accounts/access/partials/index_content.html',
        _list_context(request, kind, params),
    )
    message = (
        f"{unlocked} {'person' if unlocked == 1 else 'people'} can sign in again."
        if unlocked else 'None of the selected people were locked out.'
    )
    response['HX-Trigger'] = json.dumps({'showToast': {'message': message, 'type': 'success' if unlocked else 'info'}})
    return response
