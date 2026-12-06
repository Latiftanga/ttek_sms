from django import template
from django.utils import timezone

from core.utils import is_school_admin
from gradebook.term_scope import selectable_terms, term_scope

register = template.Library()


@register.inclusion_tag('gradebook/includes/term_bar.html', takes_context=True)
def gradebook_term_bar(context):
    """Which term the gradebook is working on, with the switcher and catch-up controls."""
    request = context['request']
    scope = term_scope(request)
    if scope is None:
        return {'scope': None}
    return {
        'scope': scope,
        'terms': selectable_terms(),
        'is_admin': is_school_admin(request.user),
        'refusal': scope.change_refusal(request.user),
        'today': timezone.localdate(),
        'csrf_token': context.get('csrf_token'),
    }
