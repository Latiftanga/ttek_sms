"""
Which assessment categories a class uses: the one place that decides.

Categories come in sets (AssessmentCategorySet), and each class level uses
one set (CategorySetLevel), or the default set. See
docs/plans/assessment-category-sets.md.

A class's set for a term is the set its assessments that term are in, once
it has any; before its first assessment, its level's set. So moving a level
to another set mid-term leaves classes that already have assessments on
their set until the term ends, and recalculating an earlier term uses that
term's categories, not today's. Assessments can only be added in the
class's set (``categories_for``), so one class's term never mixes two sets.
"""
from django.db.models import Count, Q

from .models import LEVEL_ORDER, AssessmentCategory, AssessmentCategorySet, Assignment, CategorySetLevel

LEVEL_NAMES = {'creche': 'Creche', 'nursery': 'Nursery', 'kg': 'KG', 'basic': 'Basic', 'shs': 'Form'}


def level_label(level_type, level_number):
    """'Creche 1', 'Basic 4', 'Form 2' - as Class.level_display words it."""
    return f'{LEVEL_NAMES.get(level_type, level_type.upper())} {level_number}'


def level_sort_key(level):
    """School order for (level_type, level_number): Creche first, SHS last."""
    level_type, level_number = level
    rank = LEVEL_ORDER.index(level_type) if level_type in LEVEL_ORDER else len(LEVEL_ORDER)
    return rank, level_number


def school_levels():
    """The levels the school has active classes at, in school order."""
    from academics.models import Class

    levels = set(Class.objects.filter(is_active=True).values_list('level_type', 'level_number'))
    return sorted(levels, key=level_sort_key)


def set_for_level(level_type, level_number):
    """The set a level uses: the one it was given, else the default."""
    found = (
        CategorySetLevel.objects.filter(level_type=level_type, level_number=level_number)
        .select_related('category_set').first()
    )
    return found.category_set if found else AssessmentCategorySet.default()


def _set_of_assessments(class_obj, term):
    """The set ``class_obj``'s assessments in ``term`` are in (the most used, should two ever be), or None."""
    if term is None:
        return None
    row = (
        Assignment.objects.filter(class_assigned=class_obj, term=term)
        .values('assessment_category__category_set').annotate(n=Count('id')).order_by('-n').first()
    )
    if row is None:
        return None
    return AssessmentCategorySet.objects.filter(pk=row['assessment_category__category_set']).first()


def set_for(class_obj, term):
    """The set ``class_obj`` uses in ``term``: its assessments' set, else its level's."""
    return _set_of_assessments(class_obj, term) or set_for_level(class_obj.level_type, class_obj.level_number)


def categories_for(class_obj, term, include=()):
    """
    The categories ``class_obj`` uses in ``term``, in order: its set's
    categories in use, plus retired ones of that set its assessments that
    term are still in (so their marks still show and count), plus
    ``include`` (category ids: e.g. an assessment's own, while it's moved).
    """
    category_set = set_for(class_obj, term)
    used = Assignment.objects.filter(class_assigned=class_obj, term=term).values('assessment_category')
    return list(
        AssessmentCategory.objects.filter(category_set=category_set)
        .filter(Q(is_active=True) | Q(pk__in=used) | Q(pk__in=list(include)))
        .order_by('order', 'name')
    )


def levels_using(category_set):
    """The school's levels that use ``category_set``, as (level_type, level_number), in school order."""
    given = {
        (row.level_type, row.level_number): row.category_set_id
        for row in CategorySetLevel.objects.all()
    }
    return [
        level for level in school_levels()
        if given.get(level) == category_set.pk or (category_set.is_default and level not in given)
    ]


def describe_levels(levels):
    """'Creche 1-2, KG 1, Basic 1-6' for a list of (level_type, level_number)."""
    parts = []
    for level_type, level_number in sorted(levels, key=level_sort_key):
        if parts and parts[-1][0] == level_type and parts[-1][2] == level_number - 1:
            parts[-1][2] = level_number
        else:
            parts.append([level_type, level_number, level_number])
    return ', '.join(
        level_label(level_type, first) + (f'–{last}' if last != first else '')
        for level_type, first, last in parts
    )


def category_set_summaries():
    """
    Per set, for the pages that say how marks are made up: the set, its
    categories in use, their total, and the levels using it. Sets no level
    uses are left out, unless it's the only set (a new school).
    """
    summaries = []
    for category_set in AssessmentCategorySet.objects.prefetch_related('categories'):
        levels = levels_using(category_set)
        categories = sorted(
            (c for c in category_set.categories.all() if c.is_active), key=lambda c: (c.order, c.name),
        )
        summaries.append({
            'set': category_set,
            'categories': categories,
            'total': sum(c.percentage for c in categories),
            'levels': levels,
            'levels_text': describe_levels(levels),
        })
    used = [s for s in summaries if s['levels']]
    return used if used else summaries[:1]


def in_one_set(assignments, category_set):
    """``assignments`` whose category is in ``category_set``: what one class's (or student's) calculation counts."""
    return [a for a in assignments if a.assessment_category.category_set_id == category_set.pk]


def set_of_marked(student_id, assignments):
    """
    The set of the assessments ``student_id`` has marks in, among
    ``assignments`` (the most common, should there be two), or None. For a
    calculation that has a student but no class: their marks are in their
    class's tests, whichever class that was.
    """
    from collections import Counter

    from .models import Score

    marked = set(
        Score.objects.filter(student_id=student_id, assignment__in=[a.pk for a in assignments])
        .values_list('assignment_id', flat=True)
    )
    counts = Counter(a.assessment_category.category_set_id for a in assignments if a.pk in marked)
    if not counts:
        return None
    return AssessmentCategorySet.objects.filter(pk=counts.most_common(1)[0][0]).first()
