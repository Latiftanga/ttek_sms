from django import template
from django.utils import timezone

from core.utils import is_school_admin
from gradebook.term_scope import selectable_terms, term_scope


def _open_for_catch_up(scope):
    """Earlier terms an admin has opened for catch-up, other than the one in use."""
    return list(
        selectable_terms()
        .filter(catch_up_until__gte=timezone.localdate(), grades_locked=False)
        .exclude(pk__in=[scope.current.pk, scope.term.pk])
    )

register = template.Library()


@register.inclusion_tag('gradebook/includes/term_bar.html', takes_context=True)
def gradebook_term_bar(context, compact=False):
    """
    Which term the gradebook is working on, with the switcher and catch-up
    controls. compact: one slim line while on the current term, for pages
    where room matters (score entry on a phone); an earlier term still gets
    the full bar, since what can be changed there matters.
    """
    request = context['request']
    scope = term_scope(request)
    if scope is None:
        return {'scope': None}
    return {
        'compact': compact and scope.is_current,
        'scope': scope,
        'terms': selectable_terms(),
        'is_admin': is_school_admin(request.user),
        'refusal': scope.change_refusal(request.user),
        'today': timezone.localdate(),
        'open_terms': _open_for_catch_up(scope),
        'csrf_token': context.get('csrf_token'),
    }


@register.inclusion_tag('gradebook/includes/catch_up_notice.html', takes_context=True)
def gradebook_catch_up_notice(context, next_url=''):
    """
    On dashboards: earlier terms open for catch-up, with a button to work on
    each that switches to the term and goes to ``next_url``.
    """
    request = context['request']
    scope = term_scope(request)
    return {
        'open_terms': _open_for_catch_up(scope) if scope else [],
        'next_url': next_url,
        'csrf_token': context.get('csrf_token'),
    }
