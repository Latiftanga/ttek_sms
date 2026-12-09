
from django.contrib.auth.decorators import login_required

from ..models import GradingSystem, AssessmentCategory
from core.models import Term
from .base import admin_required, htmx_render
from ..utils import marks_overview


@login_required
@admin_required
def index(request):
    """
    Gradebook page (admin only): have all the marks been entered, what's
    still to do and who to remind, then the next step. For school owners
    with little IT: one question answered in plain words, a class list
    that opens to its subjects, and the class-by-subject grid behind a link.
    """
    current_term = Term.get_current()
    categories = list(AssessmentCategory.objects.filter(is_active=True).order_by('order', 'name'))

    context = {
        'current_term': current_term,
        'overview': marks_overview(current_term),
        'categories': categories,
        'total_percentage': sum(c.percentage for c in categories),
        'grading_systems': list(GradingSystem.objects.filter(is_active=True)),
        'breadcrumbs': [
            {'label': 'Home', 'url': '/', 'icon': 'fa-solid fa-home'},
            {'label': 'Gradebook'},
        ],
    }

    return htmx_render(
        request,
        'gradebook/index.html',
        'gradebook/partials/index_content.html',
        context
    )
