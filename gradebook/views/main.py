
from django.contrib.auth.decorators import login_required

from ..categories import category_set_summaries
from ..models import GradingSystem
from core.models import Term
import json

from django.http import HttpResponse
from django.shortcuts import redirect
from django.urls import reverse

from .base import admin_required, htmx_render, is_school_admin
from ..utils import marks_overview


def _teachers_to_my_grading(view_func):
    """
    Teachers can open report cards, remarks and score sheets, whose back
    arrows and breadcrumbs lead here. This page is the admin's, so a teacher
    goes to their own Grading page instead of a permission error.
    """
    from functools import wraps

    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        user = request.user
        if (user.is_authenticated and not is_school_admin(user)
                and getattr(user, 'is_teacher', False)):
            url = reverse('core:my_grading')
            if getattr(request, 'htmx', False):
                response = HttpResponse(status=204)
                response['HX-Location'] = json.dumps({'path': url, 'target': '#main-content'})
                return response
            return redirect(url)
        return view_func(request, *args, **kwargs)
    return wrapper


@login_required
@_teachers_to_my_grading
@admin_required
def index(request):
    """
    Gradebook page (admin only): have all the marks been entered, what's
    still to do and who to remind, then the next step. For school owners
    with little IT: one question answered in plain words, a class list
    that opens to its subjects, and the class-by-subject grid behind a link.
    """
    current_term = Term.get_current()
    category_sets = category_set_summaries()

    context = {
        'current_term': current_term,
        'overview': marks_overview(current_term),
        # How marks are made up, per category set and the levels using it
        'category_sets': category_sets,
        'category_sets_off_100': any(c['categories'] and c['total'] != 100 for c in category_sets),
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
