"""Choosing which term the gradebook works on, and opening past terms for catch-up."""
import json
import logging
from datetime import date

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from core.models import Term

from ..term_scope import SESSION_KEY, scope_for_term, selectable_terms, parse_term_id
from .base import admin_required, teacher_or_admin_required

logger = logging.getLogger(__name__)

__all__ = ['catch_up', 'select_term']


def _refresh(message=None, kind='success'):
    response = HttpResponse(status=200)
    response['HX-Refresh'] = 'true'
    if message:
        response['HX-Trigger'] = json.dumps({'showToast': {'message': message, 'type': kind}})
    return response


def _toast(message, kind='error'):
    response = HttpResponse(status=204)
    response['HX-Trigger'] = json.dumps({'showToast': {'message': message, 'type': kind}})
    return response


@login_required
@teacher_or_admin_required
@require_POST
def select_term(request):
    """Remember which term this user's gradebook works on."""
    picked = parse_term_id(request.POST.get('term'))
    term = selectable_terms().filter(pk=picked).first() if picked else None
    if term is None:
        return _toast('That term is not available.')
    if term.is_current:
        request.session.pop(SESSION_KEY, None)
    else:
        request.session[SESSION_KEY] = str(term.pk)
    next_url = request.POST.get('next', '')
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        response = HttpResponse(status=200)
        response['HX-Redirect'] = next_url
        return response
    return _refresh()


@admin_required
@require_POST
def catch_up(request, term_id):
    """Open an earlier term to teachers until a date, or close it again."""
    term = get_object_or_404(Term, pk=term_id)
    scope = scope_for_term(term)
    if scope is None or scope.is_current or not selectable_terms().filter(pk=term.pk).exists():
        return _toast('Only earlier terms can be opened for catch-up.')
    if term.grades_locked:
        return _toast('Unlock this term first.')

    if request.POST.get('action') == 'close':
        term.catch_up_until = None
        term.catch_up_opened_by = None
        message = f'{term} is closed to teachers again.'
    else:
        try:
            until = date.fromisoformat(request.POST.get('until', ''))
        except ValueError:
            return _toast('Choose the date catch-up should end.')
        if until < timezone.localdate():
            return _toast('The closing date must be today or later.')
        term.catch_up_until = until
        term.catch_up_opened_by = request.user
        message = f'{term} is open to teachers until {until:%d %b %Y}.'

    Term.objects.filter(pk=term.pk).update(
        catch_up_until=term.catch_up_until, catch_up_opened_by=term.catch_up_opened_by,
    )
    logger.info('Admin %s set catch-up for term %s to %s', request.user.pk, term.pk, term.catch_up_until)
    return _refresh(message)
