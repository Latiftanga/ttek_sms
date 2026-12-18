"""
The score sheet of one class's subject for a term, grouped by assessment
category - the same for teachers (My Grading) and admins (Gradebook).

For each category: its tests, then each student's result in it (out of the
category's weight), then their total out of 100 - worked out exactly as
grade calculation does (gradebook.utils.calculate_category_scores: inside a
category the marks are added up, so a test out of 30 counts more than one
out of 10; a blank is "not marked yet" and left out). So what a teacher sees
is what goes on the report card.
"""
from decimal import Decimal

from django.db.models import Q

from .categories import categories_for, set_for
from .models import AssessmentCategory, AssessmentCategorySet, Score
from .utils import calculate_category_scores, categories_counted


# A sheet with more test and result columns than this gets category tabs.
TABS_ABOVE_COLUMNS = 10


def _average(values):
    values = [v for v in values if v is not None]
    if not values:
        return None
    return round(sum(values) / len(values), 1)


def build_score_sheet(subject, assignments, students, student_url=None, *, class_obj=None, term=None):
    """
    Everything the grouped score sheet shows.

    ``assignments``: the class's tests in the subject for the term (with
    assessment_category loaded); ``students``: who takes it, in order;
    ``student_url``: optional function giving a student's one-student view.
    ``class_obj`` / ``term``: whose sheet it is, for the categories the
    class uses (gradebook.categories), shown even before they have tests.

    Returns {'groups', 'tabbed', 'start_view', 'rows', 'footer', 'missing', 'expected'}:
    - groups: per category (active ones, plus any no-longer-used one that
      still has tests): category, tests, weight, count, limit, missing;
    - tabbed: too many columns for one screen, so one category at a time;
      start_view: 'all', 'overview' or the category id to open first;
    - rows: per student: their cells grouped like the columns, each
      category's result (None while nothing in it is marked) and total;
    - footer: class averages per test, per category result and total;
    - missing / expected: blank marks, and marks there should be (not on
      tests given after a student left the school: ``term`` needed).
    """
    used = {a.assessment_category_id for a in assignments}
    class_set_id = None
    if class_obj is not None:
        # Includes the categories of tests left in a set the class no longer
        # uses (gradebook.categories.outside_set): shown apart, to be moved
        categories = categories_for(class_obj, term, include=used)
        class_set_id = set_for(class_obj, term).pk
    else:
        # No class given: the categories in use in the tests' set
        sets = AssessmentCategory.objects.filter(pk__in=used).values('category_set')
        categories = list(
            AssessmentCategory.objects.filter(
                Q(category_set__in=sets) if used else Q(category_set=AssessmentCategorySet.default())
            ).filter(Q(is_active=True) | Q(pk__in=used)).order_by('order', 'name')
        )
    def other_set(category):
        return class_set_id is not None and category.category_set_id != class_set_id

    # What the totals count (a retired category's stray tests may not; tests
    # outside the class's set never do)
    counted = categories_counted([a for a in assignments if not other_set(a.assessment_category)])
    tests_by_category = {cat.id: [] for cat in categories}
    for test in sorted(assignments, key=lambda a: (a.date, a.name)):
        tests_by_category.setdefault(test.assessment_category_id, []).append(test)

    student_ids = [s.id for s in students]
    scores_lookup = {
        (score.student_id, score.assignment_id): score
        for score in Score.objects.filter(
            student_id__in=student_ids, assignment__in=list(assignments),
        ).only('student_id', 'assignment_id', 'points')
    } if students and assignments else {}

    groups = [
        {
            'category': cat,
            'tests': tests_by_category[cat.id],
            'weight': cat.percentage,
            'count': len(tests_by_category[cat.id]),
            'limit': cat.max_assessments,
            'full': cat.max_assessments > 0 and len(tests_by_category[cat.id]) >= cat.max_assessments,
            # Not in use: its tests this term still show, but no new ones
            'retired': not cat.is_active,
            # In a set the class no longer uses: no marks, no new tests; an
            # admin moves its tests into the class's categories, or deletes them
            'other_set': other_set(cat),
        }
        for cat in categories
    ]

    # Left the school during the term: marked "Left 12 Nov"; tests given
    # after their last day aren't theirs to sit (not missing, no new marks)
    if term is not None and students:
        from students.rosters import last_days
        left = last_days(student_ids, term)
    else:
        left = {}

    rows = []
    missing = 0
    after_left = 0
    missing_by_category = {cat.id: 0 for cat in categories}
    for student in students:
        calc = calculate_category_scores(
            student_id=student.id,
            subject_id=subject.id,
            categories=counted,
            assignments_by_subject_category={(subject.id, cat.id): tests_by_category[cat.id] for cat in categories},
            scores_lookup=scores_lookup,
        )
        row_groups = []
        for group in groups:
            cells = []
            marked_here = False
            for test in group['tests']:
                score = scores_lookup.get((student.id, test.id))
                points = score.points if score is not None else None
                gone = student.id in left and test.date > left[student.id]
                if gone and not group['other_set']:
                    after_left += 1
                if points is None:
                    if not gone and not group['other_set']:
                        missing += 1
                        missing_by_category[group['category'].id] += 1
                else:
                    marked_here = True
                # after_left: given after they left (a mark there is likely a mistake)
                cells.append({'test': test, 'points': points, 'after_left': gone, 'locked': group['other_set']})
            entry = calc['category_scores_json'].get(str(group['category'].pk))
            row_groups.append({
                'category': group['category'],
                'weight': group['weight'],
                'cells': cells,
                'result': Decimal(str(entry['score'])) if entry and marked_here else None,
            })
        rows.append({
            'student': student,
            'last_day': left.get(student.id),
            'url': student_url(student) if student_url else '',
            'groups': row_groups,
            'total': calc['total_score'],
        })

    footer = {'groups': [], 'total': _average([r['total'] for r in rows])}
    for index, group in enumerate(groups):
        footer['groups'].append({
            'category': group['category'],
            'tests': [
                {'test': test, 'average': _average([r['groups'][index]['cells'][i]['points'] for r in rows])}
                for i, test in enumerate(group['tests'])
            ],
            'result': _average([r['groups'][index]['result'] for r in rows]),
        })

    for group in groups:
        group['missing'] = missing_by_category[group['category'].id]

    # Many columns don't fit a screen: show one category at a time (tabs),
    # with an overview of the results. A small sheet shows everything.
    columns = len(assignments) + len(groups)
    tabbed = columns > TABS_ABOVE_COLUMNS
    first_gap = next((g for g in groups if g['missing']), None)

    # The same marks one test at a time, for marking a test on a phone:
    # per test, every student and their mark (gradebook/includes/mark_test.html)
    by_test = []
    for index, group in enumerate(groups):
        if group['other_set']:
            continue  # takes no marks until it's moved
        for i, test in enumerate(group['tests']):
            marks = [
                {
                    'student': r['student'], 'points': r['groups'][index]['cells'][i]['points'],
                    'after_left': r['groups'][index]['cells'][i]['after_left'], 'last_day': r['last_day'],
                }
                for r in rows
            ]
            # Not those who'd left before it was given (unless marked anyway)
            marks = [m for m in marks if not (m['after_left'] and m['points'] is None)]
            by_test.append({
                'test': test,
                'category': group['category'],
                'retired': group['retired'],
                'marks': marks,
                'marked': sum(1 for m in marks if m['points'] is not None),
            })

    return {
        'groups': groups,
        'by_test': by_test,
        'tabbed': tabbed,
        # The tab to open when the teacher has none remembered
        'start_view': 'all' if not tabbed else (str(first_gap['category'].pk) if first_gap else 'overview'),
        'rows': rows,
        'footer': footer,
        'missing': missing,
        'expected': len(students) * len([a for a in assignments if not other_set(a.assessment_category)]) - after_left,
    }
