"""
Utility functions for the gradebook app.
Extracted helpers to reduce code duplication.
"""
import base64
import os
import logging
from collections import defaultdict
from dataclasses import dataclass
from types import SimpleNamespace
from decimal import Decimal, InvalidOperation
from typing import Optional, Dict, List, Tuple, Any

from django.db import connection
from django.conf import settings as django_settings
from django.db.models import Count, Max

from .models import (
    Assignment, Score, AssessmentCategory, SubjectTermGrade, TermReport, guess_category_type,
)
from academics.models import ClassSubject
from students.models import Student

logger = logging.getLogger(__name__)


# ============ Assessment Status Constants ============

ASSESSMENT_OK = 'ok'
ASSESSMENT_BELOW_MIN = 'below_min'
ASSESSMENT_ABOVE_MAX = 'above_max'
ASSESSMENT_BELOW_EXPECTED = 'below_expected'
ASSESSMENT_ABOVE_EXPECTED = 'above_expected'


# ============ Score Validation ============

class ScoreValidationError(Exception):
    """Raised when score validation fails. Provides detailed error info for UI feedback."""

    def __init__(
        self,
        message: str,
        error_code: str = 'invalid',
        field: str = 'points',
        max_value: Optional[Decimal] = None,
        hint: Optional[str] = None
    ):
        self.message = message
        self.error_code = error_code
        self.field = field
        self.max_value = max_value
        self.hint = hint or self._generate_hint()
        super().__init__(message)

    def _generate_hint(self) -> str:
        """Generate a helpful hint based on error type."""
        hints = {
            'required': 'Enter a score value',
            'invalid_number': 'Use digits only (e.g., 85 or 85.5)',
            'negative': 'Scores must be 0 or higher',
            'exceeds_max': f'Enter a value between 0 and {self.max_value}' if self.max_value else 'Value too high',
            'too_many_decimals': 'Use at most 2 decimal places (e.g., 85.75)',
        }
        return hints.get(self.error_code, '')

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON response."""
        result = {
            'error': self.message,
            'code': self.error_code,
            'field': self.field,
            'hint': self.hint,
        }
        if self.max_value is not None:
            result['max_value'] = float(self.max_value)
        return result


def validate_score(
    value: Any,
    max_points: Decimal,
    allow_empty: bool = True
) -> Tuple[Optional[Decimal], Optional[ScoreValidationError]]:
    """
    Validate a score value with detailed error messages.

    Args:
        value: The score value to validate (can be string, number, or None)
        max_points: Maximum allowed points for this assignment
        allow_empty: Whether to allow empty/None values (for deletion)

    Returns:
        Tuple of (validated_decimal_value, error) where error is None if valid
    """
    # Handle empty values
    if value is None or (isinstance(value, str) and value.strip() == ''):
        if allow_empty:
            return None, None
        return None, ScoreValidationError(
            message="Score is required",
            error_code='required',
            max_value=max_points
        )

    # Convert to string for processing
    value_str = str(value).strip()

    # Try to parse as decimal
    try:
        points = Decimal(value_str)
    except (InvalidOperation, ValueError):
        return None, ScoreValidationError(
            message="Please enter a valid number",
            error_code='invalid_number',
            max_value=max_points
        )

    # Check for negative values
    if points < 0:
        return None, ScoreValidationError(
            message="Score cannot be negative",
            error_code='negative',
            max_value=max_points
        )

    # Check for exceeding maximum
    if points > max_points:
        return None, ScoreValidationError(
            message=f"Maximum score is {max_points:.0f}",
            error_code='exceeds_max',
            max_value=max_points
        )

    # Check for too many decimal places (max 2)
    if points.as_tuple().exponent < -2:
        return None, ScoreValidationError(
            message="Maximum 2 decimal places allowed",
            error_code='too_many_decimals',
            max_value=max_points
        )

    return points, None


# ============ Grade Calculation (Consolidated) ============

def calculate_category_scores(
    student_id: int,
    subject_id: int,
    categories: List[Any],
    assignments_by_subject_category: Dict[Tuple[int, int], List[Any]],
    scores_lookup: Dict[Tuple[int, int], Any],
    class_id: Any = None,
) -> Dict[str, Any]:
    """
    Calculate scores by category for a student in a subject.

    This is the core calculation logic shared by models, signals, and views -
    it produces SubjectTermGrade.total_score, the number actually used for
    ranking, class average, WASSCE aggregate, and promotion eligibility.

    A category is prorated to whatever's been graded so far: an assignment
    with no Score row yet is excluded from both the earned and possible
    totals entirely, so a category a teacher hasn't finished marking isn't
    penalized as if the ungraded portion were a zero. This MUST match
    compute_report_category_scores() below, which computes the same
    per-category numbers for report-card display - they used to use
    different formulas (this one dropped an ungraded assignment's weight
    entirely instead of excluding it from the denominator too), so a
    report card's category columns didn't sum to its own printed Total.
    Keep the two in sync if either changes - see
    CategoryScoreFormulasAgreeTests in gradebook/tests.py.

    Args:
        student_id: The student's ID
        subject_id: The subject's ID
        categories: List of AssessmentCategory objects
        assignments_by_subject_category: Dict mapping (subject_id, category_id) to assignments
        scores_lookup: Dict mapping (student_id, assignment_id) to Score objects
        class_id: The student's class that term, when the assignments are
            the subject's across the school: only that class's assessments,
            and others the student has a mark in (they changed class during
            the term), are theirs. Without it, another class's assessment in
            the subject put an empty "-" column for its category on this
            student's report card.

    Returns:
        Dictionary containing:
        - category_scores_json: JSON-serializable category breakdown
        - class_score: Decimal total of the formative categories
        - exam_score: Decimal total of the summative categories
        - total_score: Decimal total across all categories

    A student with no marked score at all in the subject (it has no
    assessments yet, or none were marked for them) gets no total - None for
    every figure - rather than 0%: a fake zero would fail them in the subject
    and drag down their average, position, aggregate and promotion. Such
    subjects are left out of all of those and listed as missing scores.
    """
    category_scores_json = {}
    any_marked = False
    total = Decimal('0.0')
    class_score_total = Decimal('0.0')
    exam_score_total = Decimal('0.0')

    for category in categories:
        cat_assignments = assignments_by_subject_category.get(
            (subject_id, category.id), []
        )
        if class_id is not None:
            cat_assignments = [
                a for a in cat_assignments
                if a.class_assigned_id == class_id or (student_id, a.id) in scores_lookup
            ]

        if not cat_assignments:
            continue

        earned = Decimal('0.0')
        possible = Decimal('0.0')
        for assignment in cat_assignments:
            score = scores_lookup.get((student_id, assignment.id))
            if score and score.points is not None:
                earned += Decimal(str(score.points))
                possible += Decimal(str(assignment.points_possible))
                any_marked = True

        entry = {
            'score': None,
            'short_name': category.short_name,
            'name': category.name,
            'percentage': category.percentage,
            'category_type': category.category_type,
            'order': category.order,
        }
        # Stored in JSON so a term's report card shows the categories and
        # weights it was calculated with, even after they change. A category
        # with tests but nothing marked for the student keeps score None
        # ("-"), not a 0 they didn't get.
        category_scores_json[str(category.pk)] = entry
        if possible == 0:
            continue

        category_total = (earned / possible) * Decimal(str(category.percentage))
        entry['score'] = float(round(category_total, 2))
        total += category_total
        if category.category_type == AssessmentCategory.SUMMATIVE:
            exam_score_total += category_total
        else:
            class_score_total += category_total

    if not any_marked:
        return {'category_scores_json': {}, 'class_score': None, 'exam_score': None, 'total_score': None}

    return {
        'category_scores_json': category_scores_json,
        'class_score': round(class_score_total, 2),
        'exam_score': round(exam_score_total, 2),
        'total_score': round(total, 2),
    }


def determine_grade_from_scales(
    total_score: Optional[Decimal],
    grade_scales: List[Any]
) -> Dict[str, Any]:
    """
    Determine grade label and pass status from grade scales.

    Args:
        total_score: The total score percentage
        grade_scales: List of GradeScale objects (should be ordered by -min_percentage)

    Returns:
        Dictionary containing:
        - grade: The grade label (e.g., 'A1', 'B2')
        - grade_remark: The interpretation (e.g., 'Excellent')
        - is_passing: Boolean indicating if this is a passing grade
    """
    result = {
        'grade': '',
        'grade_remark': '',
        'is_passing': False,
    }

    if total_score is None:
        return result

    # Threshold-based matching: scales must be sorted by -min_percentage
    # (highest first). The first scale whose min_percentage the score meets
    # or exceeds is the match. This is the industry-standard approach used
    # in WASSCE/BECE and most grading systems — it eliminates gaps between
    # ranges and makes max_percentage purely informational.
    for scale in sorted(grade_scales, key=lambda s: s.min_percentage, reverse=True):
        if total_score >= scale.min_percentage:
            result['grade'] = scale.grade_label
            result['grade_remark'] = scale.interpretation
            result['is_passing'] = scale.is_pass
            break

    return result


def build_assignments_lookup(
    assignments: List[Any]
) -> Dict[Tuple[int, int], List[Any]]:
    """
    Build lookup dictionary for assignments by (subject_id, category_id).

    Args:
        assignments: List of Assignment objects with assessment_category relation

    Returns:
        Dict mapping (subject_id, category_id) to list of assignments
    """
    lookup = defaultdict(list)
    for assignment in assignments:
        key = (assignment.subject_id, assignment.assessment_category_id)
        lookup[key].append(assignment)
    return dict(lookup)


def build_scores_lookup(
    scores: List[Any]
) -> Dict[Tuple[int, int], Any]:
    """
    Build lookup dictionary for scores by (student_id, assignment_id).

    Args:
        scores: List of Score objects

    Returns:
        Dict mapping (student_id, assignment_id) to Score object
    """
    return {
        (s.student_id, s.assignment_id): s for s in scores
    }


# ============ Report Card Category Scores ============


def compute_report_category_scores(student, term, categories):
    """
    Compute weighted category scores per subject for report card display,
    for a single student.

    Thin wrapper around compute_report_category_scores_bulk() (one student
    in, one student's data out) - prefer the bulk version directly when
    generating reports for a whole class, so the underlying Score query
    runs once instead of once per student.

    Args:
        student: Student instance
        term: Term instance
        categories: List of AssessmentCategory instances

    Returns:
        dict[int, dict[int, float | None]]: {subject_id: {category_pk: weighted_score}}
    """
    return compute_report_category_scores_bulk([student], term, categories).get(student.id, {})


def compute_report_category_scores_bulk(students, term, categories):
    """
    Compute weighted category scores per subject for report card display,
    for many students in one query - used by bulk PDF export
    (export_class_reports_zip) instead of calling
    compute_report_category_scores() once per student in a loop.

    An assignment with no Score row yet is excluded from both the earned
    and possible totals, so a category is prorated to whatever's been
    graded so far rather than penalized for what hasn't.

    This MUST produce the same per-category numbers as
    calculate_category_scores() above, which computes
    SubjectTermGrade.total_score (the number actually used for ranking,
    average, and promotion) - otherwise a report card's category columns
    won't sum to its own printed Total. See
    CategoryScoreFormulasAgreeTests in gradebook/tests.py.

    Args:
        students: Iterable of Student instances (or anything with .id)
        term: Term instance
        categories: List of AssessmentCategory instances

    Returns:
        dict[int, dict[int, dict[int, float | None]]]:
        {student_id: {subject_id: {category_pk: weighted_score}}}
    """
    from .models import Score

    student_ids = [s.id for s in students]
    raw_scores = {}
    if student_ids:
        scores_qs = Score.objects.filter(
            student_id__in=student_ids,
            assignment__term=term
        ).select_related('assignment__subject', 'assignment__assessment_category')

        for score in scores_qs:
            student_id = score.student_id
            subject_id = score.assignment.subject_id
            category_id = score.assignment.assessment_category_id

            raw_scores.setdefault(student_id, {}).setdefault(
                subject_id, {}
            ).setdefault(category_id, {'earned': Decimal('0'), 'possible': Decimal('0')})
            entry = raw_scores[student_id][subject_id][category_id]

            # A blank mark counts in neither, as in calculate_category_scores()
            if score.points is not None:
                entry['earned'] += score.points
                entry['possible'] += score.assignment.points_possible

    # Build per-student, per-subject, per-category weighted scores. Every
    # requested student gets an entry (even with no scores at all), so
    # callers can rely on a plain .get(student.id) instead of also
    # handling a missing key.
    result = {student_id: {} for student_id in student_ids}
    for student_id, subjects in raw_scores.items():
        for subject_id, cat_data in subjects.items():
            result[student_id][subject_id] = {}
            for cat in categories:
                entry = cat_data.get(cat.pk, {'earned': Decimal('0'), 'possible': Decimal('0')})
                if entry['possible'] > 0:
                    percentage = (entry['earned'] / entry['possible']) * 100
                    weighted = (percentage * Decimal(str(cat.percentage))) / 100
                    result[student_id][subject_id][cat.pk] = float(round(weighted, 2))
                else:
                    result[student_id][subject_id][cat.pk] = None

    return result


def categories_counted(assignments):
    """
    The categories a calculation counts for the given tests (one term's):
    those in use, plus a retired one the tests are in, so recalculating a
    term that used a category since retired still counts its marks.

    A retired category's tests only count while the term's categories still
    fit in 100: if a school retired a category part-way through a term and
    its replacements already have tests there, counting both would give
    totals over 100, so the retired one's stray tests don't count.
    """
    from django.db.models import Q

    used = {a.assessment_category_id for a in assignments}
    # Only the set(s) the tests are in: one class's term uses one set
    # (gradebook.categories), so another set's categories never count here
    sets = AssessmentCategory.objects.filter(pk__in=used).values('category_set')
    categories = list(AssessmentCategory.objects.filter(category_set__in=sets).filter(
        Q(is_active=True) | Q(pk__in=used)
    ).order_by('order', 'name'))
    if sum(c.percentage for c in categories if c.pk in used) > 100:
        categories = [c for c in categories if c.is_active]
    return categories


@dataclass
class ResultColumn:
    """A marks column on report cards and results pages (templates read it like a category)."""
    pk: str
    name: str
    short_name: str
    percentage: int
    order: tuple = ()
    category_type: str = ''


def _saved_entries(grade):
    """
    The grade's saved breakdown, {category id: entry}, or None when it is
    missing or in an old format and has to be worked out from the scores.
    """
    data = grade.category_scores
    if not isinstance(data, dict) or (not data and grade.total_score is not None):
        return None
    if any(not isinstance(entry, dict) or 'score' not in entry for entry in data.values()):
        return None
    return {str(key): dict(entry) for key, entry in data.items()}


def _entries_from_scores(grades, categories_by_id):
    """Breakdowns for grades saved without one, from their scores and today's categories."""
    by_term = defaultdict(list)
    for grade in grades:
        by_term[grade.term_id].append(grade)
    categories = list(categories_by_id.values())
    found = {}
    for term_id, term_grades in by_term.items():
        students = [SimpleNamespace(id=sid) for sid in {g.student_id for g in term_grades}]
        live = compute_report_category_scores_bulk(students, term_id, categories)
        for grade in term_grades:
            subject_scores = live.get(grade.student_id, {}).get(grade.subject_id, {})
            found[grade.pk] = {
                str(cat_id): {
                    'score': score,
                    'name': categories_by_id[cat_id].name,
                    'short_name': categories_by_id[cat_id].short_name,
                    'percentage': categories_by_id[cat_id].percentage,
                    'category_type': categories_by_id[cat_id].category_type,
                    'order': categories_by_id[cat_id].order,
                }
                for cat_id, score in subject_scores.items() if score is not None
            }
    return found


def build_result_columns(grades, layout=None):
    """
    The marks columns for a set of SubjectTermGrades (one student's term, or
    a whole class's), and each grade's score per column.

    Each term shows the categories and weights its grades were calculated
    with (SubjectTermGrade.category_scores), not today's settings, so
    changing categories between terms or years never changes an earlier
    report card. Grades saved without a breakdown are worked out from their
    scores.

    layout is SchoolSettings.rc_score_layout: 'class_exam' adds formative
    categories up as Class Score and summative ones as Exam; 'per_category'
    gives each category its own column.

    Sets grade.result_scores = {column pk: score or None} (read by the
    get_category_score template filter) and returns the columns, which
    templates use like categories (pk, name, short_name, percentage).
    """
    if layout is None:
        from core.models import SchoolSettings
        layout = SchoolSettings.load().rc_score_layout

    grades = list(grades)
    categories_by_id = {cat.pk: cat for cat in AssessmentCategory.objects.all()}
    by_str_id = {str(pk): cat for pk, cat in categories_by_id.items()}

    entries_by_grade = {}
    unsaved = []
    for grade in grades:
        entries = _saved_entries(grade)
        if entries is None:
            unsaved.append(grade)
        else:
            entries_by_grade[grade.pk] = entries
    if unsaved:
        entries_by_grade.update(_entries_from_scores(unsaved, categories_by_id))

    # A 0 saved before blanks were kept apart: "-" if nothing was marked there
    zeros = [
        (grade, key) for grade in grades
        for key, entry in entries_by_grade[grade.pk].items() if entry['score'] == 0
    ]
    if zeros:
        marked = set(Score.objects.filter(
            student_id__in={g.student_id for g, _ in zeros},
            assignment__term_id__in={g.term_id for g, _ in zeros},
            points__isnull=False,
        ).values_list(
            'student_id', 'assignment__subject_id', 'assignment__term_id', 'assignment__assessment_category_id',
        ).distinct())
        marked = {(st, su, te, str(cat)) for st, su, te, cat in marked}
        for grade, key in zeros:
            if (grade.student_id, grade.subject_id, grade.term_id, key) not in marked:
                entries_by_grade[grade.pk][key]['score'] = None

    # One column per category the grades have, described as they were saved
    columns = {}
    for grade in grades:
        for key, entry in entries_by_grade[grade.pk].items():
            current = by_str_id.get(key)
            kind = entry.get('category_type')
            if kind not in (AssessmentCategory.FORMATIVE, AssessmentCategory.SUMMATIVE):
                kind = current.category_type if current else guess_category_type(
                    entry.get('name', ''), entry.get('short_name', ''))
                entry['category_type'] = kind
            if key not in columns:
                order = entry.get('order', current.order if current else 0)
                columns[key] = ResultColumn(
                    pk=key,
                    name=entry.get('name') or (current.name if current else ''),
                    short_name=entry.get('short_name') or (current.short_name if current else ''),
                    percentage=entry.get('percentage', current.percentage if current else 0),
                    order=(order, entry.get('name', '')),
                    category_type=kind,
                )
    per_category = sorted(columns.values(), key=lambda c: c.order)

    if layout != 'class_exam':
        for grade in grades:
            entries = entries_by_grade[grade.pk]
            grade.result_scores = {
                col.pk: entries[col.pk]['score'] if col.pk in entries else None
                for col in per_category
            }
        return per_category

    groups = [
        ('formative', 'Class Score', 'Formative', AssessmentCategory.FORMATIVE),
        ('summative', 'Exam', 'Summative', AssessmentCategory.SUMMATIVE),
    ]
    result = []
    for pk, short_name, label, kind in groups:
        members = [col for col in per_category if col.category_type == kind]
        if members:
            result.append(ResultColumn(
                pk=pk,
                short_name=short_name,
                name=f"{label}: {', '.join(col.name for col in members)}",
                percentage=sum(col.percentage for col in members),
                category_type=kind,
            ))
    for grade in grades:
        entries = entries_by_grade[grade.pk]
        grade.result_scores = {}
        for column in result:
            scores = [
                entry['score'] for entry in entries.values()
                if entry['category_type'] == column.category_type and entry['score'] is not None
            ]
            grade.result_scores[column.pk] = round(sum(scores), 2) if scores else None
    return result


# ============ Assessment Status ============


def get_all_categories_assessment_status(class_obj, subject, term):
    """
    Assessment status for all active categories for a class's subject/term.

    Returns a list of dicts, each containing:
    - category: the AssessmentCategory instance
    - count: actual number of assessments
    - expected: recommended count
    - min: minimum required
    - max: maximum allowed
    - status: ASSESSMENT_OK, ASSESSMENT_BELOW_MIN, ASSESSMENT_ABOVE_MAX, etc.
    - message: human-readable status message
    """
    from .categories import categories_for
    categories = [c for c in categories_for(class_obj, term) if c.is_active]

    # Single query: count assignments per category for this subject/term
    counts_qs = Assignment.objects.filter(
        assessment_category__in=categories,
        class_assigned=class_obj,
        subject=subject,
        term=term,
    ).values('assessment_category_id').annotate(count=Count('id'))
    counts_by_cat = {row['assessment_category_id']: row['count'] for row in counts_qs}

    results = []
    for category in categories:
        count = counts_by_cat.get(category.id, 0)

        # Build status dict
        status = {
            'count': count,
            'expected': category.expected_assessments,
            'min': category.min_assessments,
            'max': category.max_assessments,
            'status': ASSESSMENT_OK,
            'message': '',
            'category': category,
        }

        if category.min_assessments > 0 and count < category.min_assessments:
            status['status'] = ASSESSMENT_BELOW_MIN
            status['message'] = f'Requires at least {category.min_assessments} assessment(s), has {count}'
        elif category.max_assessments > 0 and count > category.max_assessments:
            status['status'] = ASSESSMENT_ABOVE_MAX
            status['message'] = f'Maximum {category.max_assessments} assessment(s) allowed, has {count}'
        elif category.expected_assessments > 0:
            if count < category.expected_assessments:
                status['status'] = ASSESSMENT_BELOW_EXPECTED
                status['message'] = f'Expected {category.expected_assessments}, has {count}'
            elif count > category.expected_assessments:
                status['status'] = ASSESSMENT_ABOVE_EXPECTED
                status['message'] = f'Expected {category.expected_assessments}, has {count}'

        results.append(status)

    return results


def check_subject_assessment_completeness(class_obj, subject, term):
    """
    Check if a subject has all required assessments for all categories.

    Returns:
    - is_complete: True if all categories meet minimum requirements
    - has_warnings: True if any category is below expected (but above minimum)
    - issues: list of issue messages (for categories below minimum)
    - warnings: list of warning messages (for categories below expected)
    """
    statuses = get_all_categories_assessment_status(class_obj, subject, term)

    is_complete = True
    has_warnings = False
    issues = []
    warnings = []

    for status in statuses:
        if status['status'] == ASSESSMENT_BELOW_MIN:
            is_complete = False
            issues.append(f"{status['category'].name}: {status['message']}")
        elif status['status'] in (ASSESSMENT_BELOW_EXPECTED, ASSESSMENT_ABOVE_EXPECTED, ASSESSMENT_ABOVE_MAX):
            has_warnings = True
            warnings.append(f"{status['category'].name}: {status['message']}")

    return {
        'is_complete': is_complete,
        'has_warnings': has_warnings,
        'issues': issues,
        'warnings': warnings,
        'statuses': statuses,
    }

def _subject_takers(cs_ids, term):
    """{ClassSubject id: set of student ids} taking it during ``term``: the score entry form's list."""
    from students.rosters import subject_takers
    return subject_takers(cs_ids, term.start_date, term.end_date)


def _class_members(class_ids, term):
    """{class id: set of student ids} in each class during ``term``."""
    from students.rosters import members_during
    return members_during(class_ids, term.start_date, term.end_date)


def _scores_by_class_subject(term, subject_ids, members):
    """
    {(class id, subject id): {student id: scores entered}} for ``term``:
    scores on each class's own tests, by its members during the term.
    """
    result = {}
    for row in Score.objects.filter(
        assignment__term=term, assignment__subject_id__in=subject_ids,
        assignment__class_assigned_id__in=list(members),
    ).values('assignment__class_assigned_id', 'assignment__subject_id', 'student_id').annotate(count=Count('id')):
        class_id = row['assignment__class_assigned_id']
        if row['student_id'] in members[class_id]:
            result.setdefault((class_id, row['assignment__subject_id']), {})[row['student_id']] = row['count']
    return result


def _test_counts(term, class_ids=None, subject_ids=None):
    """{(class id, subject id): number of tests} for ``term`` - each class has its own."""
    tests = Assignment.objects.filter(term=term)
    if class_ids is not None:
        tests = tests.filter(class_assigned_id__in=class_ids)
    if subject_ids is not None:
        tests = tests.filter(subject_id__in=subject_ids)
    return {
        (row['class_assigned_id'], row['subject_id']): row['n']
        for row in tests.values('class_assigned_id', 'subject_id').annotate(n=Count('id'))
    }


def calculate_score_entry_progress(current_term):
    """Calculate the overall score entry progress for the current term."""
    if not current_term:
        return 0, 0, 0

    term_assignments = Assignment.objects.filter(term=current_term).values_list('subject_id', flat=True)
    if not term_assignments:
        return 0, 0, 0

    class_subject_data = list(
        ClassSubject.objects.filter(
            subject_id__in=term_assignments
        ).values('id', 'subject_id', 'class_assigned_id')
    )
    if not class_subject_data:
        return 0, 0, 0

    cs_ids = [cs['id'] for cs in class_subject_data]
    class_ids = list({cs['class_assigned_id'] for cs in class_subject_data})

    # Build a map of (class_id, subject_id) -> ClassSubject id
    cs_id_map = {
        (cs['class_assigned_id'], cs['subject_id']): cs['id']
        for cs in class_subject_data
    }

    subject_classes = {}
    for cs in class_subject_data:
        subject_classes.setdefault(cs['subject_id'], set()).add(cs['class_assigned_id'])

    enrolled_ids_by_cs = _subject_takers(cs_ids, current_term)
    enrollment_counts = {cs_id: len(ids) for cs_id, ids in enrolled_ids_by_cs.items()}

    test_counts = _test_counts(current_term)

    # Scores per (class, subject, student), counted in the class they were in this term.
    assigned_subject_ids = list({cs['subject_id'] for cs in class_subject_data})
    score_by_class_subject_student = _scores_by_class_subject(
        current_term, assigned_subject_ids, _class_members(class_ids, current_term),
    )

    total_possible_scores = 0
    scores_entered = 0
    for subject_id, class_ids_for_subj in subject_classes.items():
        for class_id in class_ids_for_subj:
            assignment_count = test_counts.get((class_id, subject_id), 0)
            cs_id = cs_id_map.get((class_id, subject_id))
            enrolled = enrollment_counts.get(cs_id, 0) if cs_id else 0
            total_possible_scores += assignment_count * enrolled

            # Only count scores from enrolled students
            per_student = score_by_class_subject_student.get((class_id, subject_id), {})
            enrolled_ids = enrolled_ids_by_cs.get(cs_id, set()) if cs_id else set()
            scores_entered += sum(cnt for sid, cnt in per_student.items() if sid in enrolled_ids)

    score_progress = round((scores_entered / total_possible_scores * 100) if total_possible_scores > 0 else 0, 1)

    return scores_entered, total_possible_scores, score_progress


def get_classes_needing_scores(current_term, classes, limit=None):
    """Get a list of classes with incomplete score entries."""
    if not current_term:
        return []

    # Get all classes if no limit, otherwise respect the limit
    top_classes = list(classes[:limit]) if limit else list(classes)
    top_class_ids = [c.id for c in top_classes]

    members = _class_members(top_class_ids, current_term)
    class_student_counts = {class_id: len(ids) for class_id, ids in members.items()}

    # Map ClassSubject records per class: {class_id: {subject_id: cs_id}}
    class_subjects_map = {}
    all_cs_ids = []
    for cs in ClassSubject.objects.filter(class_assigned_id__in=top_class_ids).values('id', 'class_assigned_id', 'subject_id'):
        class_subjects_map.setdefault(cs['class_assigned_id'], {})[cs['subject_id']] = cs['id']
        all_cs_ids.append(cs['id'])

    enrolled_ids_by_cs = _subject_takers(all_cs_ids, current_term)
    enrollment_counts = {cs_id: len(ids) for cs_id, ids in enrolled_ids_by_cs.items()}

    test_counts = _test_counts(current_term, class_ids=top_class_ids)

    all_subject_ids = set()
    for subj_map in class_subjects_map.values():
        all_subject_ids.update(subj_map.keys())

    # Scores per (class, subject, student), counted in the class they were in this term.
    class_subject_student_scores = {}
    if all_subject_ids:
        class_subject_student_scores = {
            key: per_student
            for key, per_student in _scores_by_class_subject(current_term, all_subject_ids, members).items()
            if key[1] in class_subjects_map.get(key[0], {})
        }

    classes_needing_scores = []
    for cls in top_classes:
        all_class_students = class_student_counts.get(cls.id, 0)
        subject_cs_map = class_subjects_map.get(cls.id, {})
        total_assignments = 0
        expected_scores = 0
        actual_scores = 0

        # Collect unique enrolled students across all subjects in this class
        class_enrolled_ids = set()
        for subj_id, cs_id in subject_cs_map.items():
            class_enrolled_ids.update(enrolled_ids_by_cs.get(cs_id, set()))

            assign_count = test_counts.get((cls.id, subj_id), 0)
            if assign_count > 0:
                total_assignments += assign_count
                enrolled = enrollment_counts.get(cs_id, 0)
                expected_scores += assign_count * enrolled

                # Only count scores from enrolled students
                per_student = class_subject_student_scores.get((cls.id, subj_id), {})
                enrolled_ids = enrolled_ids_by_cs.get(cs_id, set()) if cs_id else set()
                actual_scores += sum(
                    cnt for sid, cnt in per_student.items() if sid in enrolled_ids
                )

        enrolled_count = len(class_enrolled_ids)
        unenrolled_count = all_class_students - enrolled_count if all_class_students > enrolled_count else 0

        if total_assignments > 0:
            progress = round((actual_scores / expected_scores * 100) if expected_scores > 0 else 0)
            classes_needing_scores.append({
                'class': cls,
                'student_count': enrolled_count,
                'total_in_class': all_class_students,
                'unenrolled_count': unenrolled_count,
                'progress': progress,
                'assignments': total_assignments,
                'expected_scores': expected_scores,
                'actual_scores': actual_scores,
                'remaining_scores': expected_scores - actual_scores,
            })
    return classes_needing_scores


def get_class_subject_progress(current_term, class_id):
    """Get per-subject score entry progress for a given class."""
    if not current_term:
        return []

    class_subjects = ClassSubject.objects.filter(
        class_assigned_id=class_id
    ).select_related('subject', 'teacher')

    if not class_subjects.exists():
        return []

    cs_ids = [cs.id for cs in class_subjects]
    subject_ids = [cs.subject_id for cs in class_subjects]

    takers = _subject_takers(cs_ids, current_term)
    enrollment_counts = {cs_id: len(ids) for cs_id, ids in takers.items()}

    test_counts = _test_counts(current_term, class_ids=[class_id], subject_ids=subject_ids)

    # Students taking each subject this term, for per-subject score filtering.
    enrolled_student_ids_by_subject = {cs.subject_id: takers[cs.id] for cs in class_subjects}
    class_students = _class_members([class_id], current_term)[int(class_id)]

    # Count scores per (subject, student) for per-subject enrollment filtering.
    raw_score_qs = Score.objects.filter(
        assignment__term=current_term,
        assignment__class_assigned_id=class_id,
        assignment__subject_id__in=subject_ids,
        student_id__in=class_students,
    ).values('assignment__subject_id', 'student_id').annotate(
        count=Count('id'),
        last_activity=Max('updated_at'),
    )

    # Build per-subject score data: {subject_id: {student_id: {count, last_activity}}}
    subject_student_scores = {}
    for row in raw_score_qs:
        subj_id = row['assignment__subject_id']
        subject_student_scores.setdefault(subj_id, {})[row['student_id']] = {
            'count': row['count'],
            'last_activity': row['last_activity'],
        }

    results = []
    for cs in class_subjects:
        assignments = test_counts.get((cs.class_assigned_id, cs.subject_id), 0)
        enrolled = enrollment_counts.get(cs.id, 0)
        expected = assignments * enrolled

        # Only count scores from enrolled students
        per_subject_scores = subject_student_scores.get(cs.subject_id, {})
        enrolled_ids = enrolled_student_ids_by_subject.get(cs.subject_id, set())
        actual = sum(s['count'] for sid, s in per_subject_scores.items() if sid in enrolled_ids)
        last_activity = max(
            (s['last_activity'] for sid, s in per_subject_scores.items() if sid in enrolled_ids and s['last_activity']),
            default=None,
        )

        progress = round((actual / expected * 100) if expected > 0 else 0)
        results.append({
            'subject': cs.subject,
            'teacher': cs.teacher,
            'assignments': assignments,
            'expected_scores': expected,
            'actual_scores': actual,
            'progress': progress,
            'remaining_scores': expected - actual,
            'last_activity': last_activity,
        })
    return results


def check_transcript_permission(user, student):
    """
    Check if user has permission to view a student's transcript.

    Args:
        user: The requesting user
        student: The Student instance

    Returns:
        tuple: (has_permission: bool, error_message: str or None)
    """
    from core.utils import is_school_admin

    if is_school_admin(user):
        return True, None

    if getattr(user, 'is_teacher', False) and hasattr(user, 'teacher_profile') and user.teacher_profile:
        # Their class now; for a student who has left or graduated (no
        # class now), the last class they were in.
        class_obj = student.current_class
        if class_obj is None:
            from students.models import Enrollment
            last = (
                Enrollment.objects.filter(student=student).select_related('class_assigned')
                .order_by('-academic_year__start_date', '-entry_date').first()
            )
            class_obj = last.class_assigned if last else None
        if class_obj and class_obj.class_teacher_id == user.teacher_profile.pk:
            return True, None
        return False, 'You can only view transcripts for students in your homeroom class.'

    return False, 'You do not have permission to view this transcript.'


def get_transcript_data(student):
    """
    Fetch term reports and grades for a student's transcript.

    Args:
        student: The Student instance

    Returns:
        tuple: (term_reports queryset, all_grades queryset, grades_by_term dict)
    """
    from .models import TermReport, SubjectTermGrade

    # Get all term reports for the student, ordered by academic year and term
    term_reports = TermReport.objects.filter(
        student=student
    ).select_related(
        'term__academic_year', 'promoted_to'
    ).order_by('term__academic_year__start_date', 'term__term_number')

    # Get all subject grades
    all_grades = SubjectTermGrade.objects.filter(
        student=student
    ).select_related(
        'subject', 'term__academic_year'
    ).order_by(
        'term__academic_year__start_date',
        'term__term_number',
        '-subject__is_core',
        'subject__name'
    )

    # Group grades by term
    grades_by_term = {}
    for grade in all_grades:
        term_id = grade.term_id
        if term_id not in grades_by_term:
            grades_by_term[term_id] = []
        grades_by_term[term_id].append(grade)

    return term_reports, all_grades, grades_by_term


def build_academic_history(term_reports, grades_by_term, include_all_grades=False):
    """
    Build academic history and calculate cumulative statistics.

    Args:
        term_reports: Queryset of TermReport instances
        grades_by_term: Dictionary mapping term_id to list of grades
        include_all_grades: If True, include 'all_grades' key in each entry

    Returns:
        dict: {
            'academic_history': list of term data dicts,
            'cumulative_average': float,
            'term_count': int,
            'total_credits': int,
            'total_subjects_taken': int,
            'total_subjects_passed': int,
            'unique_subjects': set of subject names
        }
    """
    academic_history = []
    cumulative_score_sum = 0
    term_count = 0
    total_credits = 0
    total_subjects_taken = 0
    total_subjects_passed = 0
    unique_subjects = set()

    for report in term_reports:
        term_grades = grades_by_term.get(report.term_id, [])

        # Separate core and elective
        core_grades = [g for g in term_grades if g.subject.is_core]
        elective_grades = [g for g in term_grades if not g.subject.is_core]

        entry = {
            'report': report,
            'core_grades': core_grades,
            'elective_grades': elective_grades,
        }
        if include_all_grades:
            entry['all_grades'] = term_grades

        academic_history.append(entry)

        # Cumulative calculations
        total_subjects_taken += report.subjects_taken or 0
        total_subjects_passed += report.subjects_passed or 0
        total_credits += report.credits_count or 0

        if report.average is not None:
            cumulative_score_sum += float(report.average)
            term_count += 1

        # Track unique subjects
        for grade in term_grades:
            unique_subjects.add(grade.subject.name)

    cumulative_average = cumulative_score_sum / term_count if term_count > 0 else 0

    return {
        'academic_history': academic_history,
        'cumulative_average': round(cumulative_average, 2),
        'term_count': term_count,
        'total_credits': total_credits,
        'total_subjects_taken': total_subjects_taken,
        'total_subjects_passed': total_subjects_passed,
        'unique_subjects': unique_subjects,
    }


def get_school_context(include_logo_base64=False):
    """
    Get school context for templates and PDF generation.

    Uses connection.tenant (already loaded by django-tenants middleware)
    to avoid an extra database query.

    Args:
        include_logo_base64: If True, encode logo as base64 data URI for PDF

    Returns:
        dict: {'school': School or None,
               'logo_base64': str or None (if include_logo_base64=True)}
    """
    school = getattr(connection, 'tenant', None)
    logo_base64 = None

    try:
        if include_logo_base64 and school and school.logo:
            logo_base64 = encode_logo_base64(school.logo, connection.schema_name)
    except Exception as e:
        logger.debug(f"Error encoding logo: {e}")

    result = {
        'school': school,
    }
    if include_logo_base64:
        result['logo_base64'] = logo_base64

    return result


def encode_image_base64(image_field):
    """
    Encode any ImageField as a base64 data URI.

    Args:
        image_field: ImageField instance with a file

    Returns:
        str: Data URI string or None if encoding fails
    """
    try:
        if not image_field or not image_field.name:
            return None

        image_field.open('rb')
        image_data = image_field.read()
        image_field.close()

        encoded = base64.b64encode(image_data).decode('utf-8')

        ext = image_field.name.lower().rsplit('.', 1)[-1]
        mime_types = {
            'png': 'image/png',
            'gif': 'image/gif',
            'jpg': 'image/jpeg',
            'jpeg': 'image/jpeg',
            'webp': 'image/webp',
        }
        mime_type = mime_types.get(ext, 'image/jpeg')

        return f"data:{mime_type};base64,{encoded}"

    except Exception as e:
        logger.debug(f"Error encoding image as base64: {e}")
        return None


def encode_logo_base64(logo_field, schema_name):
    """
    Encode a logo image file as a base64 data URI.

    Args:
        logo_field: ImageField instance
        schema_name: Tenant schema name for path construction

    Returns:
        str: Data URI string or None if encoding fails
    """
    try:
        # Build path to logo file in tenant's media directory
        logo_path = os.path.join(
            django_settings.MEDIA_ROOT,
            'schools',
            schema_name,
            logo_field.name
        )

        if not os.path.exists(logo_path):
            logger.debug(f"Logo file not found at {logo_path}")
            return None

        with open(logo_path, 'rb') as f:
            logo_data = f.read()

        encoded = base64.b64encode(logo_data).decode('utf-8')

        # Detect image type from extension
        ext = logo_path.lower().split('.')[-1]
        mime_types = {
            'png': 'image/png',
            'gif': 'image/gif',
            'jpg': 'image/jpeg',
            'jpeg': 'image/jpeg',
            'webp': 'image/webp',
        }
        mime_type = mime_types.get(ext, 'image/jpeg')

        return f"data:{mime_type};base64,{encoded}"

    except Exception as e:
        logger.debug(f"Error encoding logo as base64: {e}")
        return None


# ============ Cached Queries ============

def get_active_categories():
    """
    Get active assessment categories with caching.
    Categories rarely change, so caching for 1 hour is safe.

    Returns:
        List of AssessmentCategory objects
    """
    from django.core.cache import cache

    from django.db import connection
    cache_key = f'assessment_categories_active_{connection.schema_name}'
    categories = cache.get(cache_key)

    if categories is None:
        categories = list(AssessmentCategory.objects.filter(is_active=True).order_by('order'))
        cache.set(cache_key, categories, 3600)  # Cache for 1 hour

    return categories


def invalidate_categories_cache():
    """Invalidate the categories cache when categories are modified."""
    from django.core.cache import cache
    from django.db import connection
    cache.delete(f'assessment_categories_active_{connection.schema_name}')


def recalc_and_rerank_term_reports(student_ids, term):
    """Recompute aggregates and re-rank class positions for a term.

    Use after grade rows have been added or removed outside the full
    calculate-grades pipeline (e.g. removing a subject from a class, or a
    one-off cleanup). For each student's TermReport in the term:
      - if they still have graded subjects, aggregates are recomputed;
      - otherwise the report's aggregates are zeroed so report cards don't
        show a phantom average/position.
    Reports are then dense-ranked by average (descending); reports with no
    graded subjects are left unranked (position=None). ``out_of`` is set to
    the number of ranked reports.

    Returns the number of reports updated.
    """
    reports = list(TermReport.objects.filter(
        student_id__in=student_ids, term=term
    ).select_related('student'))
    if not reports:
        return 0

    for tr in reports:
        has_grades = SubjectTermGrade.objects.filter(
            student_id=tr.student_id, term=term, total_score__isnull=False
        ).exists()
        if has_grades:
            tr.calculate_aggregates()
        else:
            tr.total_marks = 0
            tr.average = Decimal('0.0')
            tr.subjects_taken = 0
            tr.subjects_passed = 0
            tr.subjects_failed = 0
            tr.credits_count = 0
            tr.core_subjects_total = 0
            tr.core_subjects_passed = 0
            tr.aggregate = None

    ranked = [r for r in reports if r.subjects_taken and r.subjects_taken > 0]
    ranked.sort(key=lambda r: -(r.average if r.average is not None else Decimal('0')))
    out_of = len(ranked)
    position = 0
    last_value = None
    for i, r in enumerate(ranked, 1):
        value = round(r.average, 2) if r.average is not None else None
        if value != last_value:
            position = i
        r.position = position
        last_value = value

    ranked_set = {id(r) for r in ranked}
    for r in reports:
        r.out_of = out_of
        if id(r) not in ranked_set:
            r.position = None
        r.save()

    return len(reports)


# ============ Term Attendance ============

# Best status wins per day: P > L > E > A - being present in any lesson that
# day counts the whole day present. Same precedent as the weekly attendance
# register PDF (academics/views/attendance.py, weekly_attendance_register_pdf).
_ATTENDANCE_STATUS_PRIORITY = {'P': 0, 'L': 1, 'E': 2, 'A': 3}


def compute_term_attendance_stats(class_obj, valid_days, student_ids, holiday_dates=None):
    """
    Per-student day-level attendance tally over `valid_days` for `class_obj`.

    Resolves multiple per-lesson records on the same day to a single status
    per (student, day) using "best status wins" (see
    _ATTENDANCE_STATUS_PRIORITY) - without this, a per-lesson class could
    independently satisfy both a "present that day" and an "absent that day"
    check (e.g. present in period 1, absent in period 3) and get the same
    day double-counted into both tallies. Daily-attendance classes can't hit
    this since exactly one record per student per day is possible there.

    For a student who genuinely transferred in mid-term, total_school_days
    is anchored to their earliest attendance record in this class rather
    than the full valid_days range - otherwise they'd be penalized for
    "missing" days before they were even enrolled. That anchor is only
    trusted when admission_date backs it up (falls after valid_days starts) -
    a late first record with an admission_date from well before the term is
    almost always just a gap in when attendance started being tracked for
    that student (e.g. the whole school hadn't started using attendance
    tracking yet, or it lapsed and resumed), not evidence they weren't
    enrolled - and treating it as a transfer would wrongly shrink
    total_school_days for every such student, often to the same date if the
    gap was school-wide rather than per-student.

    Counts sessions of either session_type, not just class_obj's current
    attendance_type - attendance_type is a plain mutable field an admin can
    change mid-term (e.g. switching a class from daily to per-lesson), and
    filtering to only the current mode would silently drop every
    legitimately recorded day from before the switch. The same-day "best
    status wins" resolution above already collapses same-day records
    regardless of which session_type they came from, so this doesn't
    introduce double-counting even for stray/leftover wrong-type data.

    Args:
        class_obj: Class instance attendance sessions belong to
        valid_days: sorted list of date objects (real school days in range)
        student_ids: iterable of student IDs to compute stats for
        holiday_dates: optional {date: category_name} for the same range
            (from core.utils.get_holiday_dates_with_category) - tallied per
            student into 'holiday_breakdown' using the same window as
            total_school_days, so "total_school_days + sum(holiday_breakdown
            .values())" stays a consistent count of would-be school days
            even for a mid-term transfer.

    Returns:
        dict[int, dict]: {student_id: {'days_present', 'days_absent',
        'days_excused', 'times_late', 'total_school_days',
        'holiday_breakdown'}}. Students with zero records anywhere in
        valid_days are omitted entirely - callers should treat "missing" as
        "no data" (matches existing report-card template behavior of hiding
        the attendance section rather than showing a misleading 0%).
    """
    from academics.models import AttendanceRecord

    if not valid_days:
        return {}

    holiday_dates = holiday_dates or {}
    student_ids = list(student_ids)
    admission_dates = dict(
        Student.objects.filter(id__in=student_ids).values_list('id', 'admission_date')
    )
    window_start = valid_days[0]

    day_status = {}  # (student_id, date) -> best status
    late_days = defaultdict(set)  # student_id -> {dates with at least one 'L' record}
    earliest_date = {}  # student_id -> earliest recorded date in range

    rows = AttendanceRecord.objects.filter(
        session__class_assigned=class_obj,
        session__date__in=valid_days,
        student_id__in=student_ids,
    ).values_list('student_id', 'session__date', 'status')

    for student_id, sess_date, status in rows:
        if status == 'L':
            # One day counts as late at most once, regardless of how many
            # 'L' records exist for it - a per-lesson student late in two
            # periods the same day is still just one late day, matching
            # the day-level resolution days_present/absent/excused use.
            late_days[student_id].add(sess_date)
        if student_id not in earliest_date or sess_date < earliest_date[student_id]:
            earliest_date[student_id] = sess_date
        key = (student_id, sess_date)
        current = day_status.get(key)
        if current is None or _ATTENDANCE_STATUS_PRIORITY[status] < _ATTENDANCE_STATUS_PRIORITY.get(current, 99):
            day_status[key] = status

    tallies = defaultdict(lambda: {'days_present': 0, 'days_absent': 0, 'days_excused': 0})
    for (student_id, _date), status in day_status.items():
        if status in ('P', 'L'):
            tallies[student_id]['days_present'] += 1
        elif status == 'A':
            tallies[student_id]['days_absent'] += 1
        elif status == 'E':
            tallies[student_id]['days_excused'] += 1

    result = {}
    for student_id, t in tallies.items():
        admission_date = admission_dates.get(student_id)
        is_real_transfer = admission_date and admission_date > window_start
        window = (
            [d for d in valid_days if d >= earliest_date[student_id]]
            if is_real_transfer else valid_days
        )
        lower_bound = earliest_date[student_id] if is_real_transfer else None
        holiday_breakdown = defaultdict(int)
        for d, category in holiday_dates.items():
            if lower_bound is None or d >= lower_bound:
                holiday_breakdown[category] += 1
        result[student_id] = {
            'days_present': t['days_present'],
            'days_absent': t['days_absent'],
            'days_excused': t['days_excused'],
            'times_late': len(late_days.get(student_id, ())),
            'total_school_days': len(window),
            'holiday_breakdown': dict(holiday_breakdown),
        }
    return result

def marking_grid(term):
    """
    How far marking has got for ``term``, class by subject: for the admin's
    grid. Returns {'subjects', 'rows'}: a row per class, with a cell per
    subject - {'subject', 'tests', 'students', 'entered', 'expected',
    'percent'}, or None where the class doesn't take it. Each class's own
    tests; each class's students during the term.
    """
    from academics.models import Class, Subject

    if not term:
        return {'subjects': [], 'rows': []}
    class_subjects = list(
        ClassSubject.objects.filter(class_assigned__is_active=True)
        .values('id', 'class_assigned_id', 'subject_id')
    )
    class_ids = sorted({cs['class_assigned_id'] for cs in class_subjects})
    subject_ids = sorted({cs['subject_id'] for cs in class_subjects})
    takers = _subject_takers([cs['id'] for cs in class_subjects], term)
    tests = _test_counts(term, class_ids=class_ids)
    entered = _scores_by_class_subject(term, subject_ids, _class_members(class_ids, term))
    # Students who left during the term owe no marks for tests given after
    # their last day
    from students.rosters import last_days
    left = last_days(set().union(*takers.values()) if takers else set(), term)
    test_dates = {}
    if left:
        for class_id, subject_id, day in Assignment.objects.filter(
            term=term, class_assigned_id__in=class_ids,
        ).values_list('class_assigned_id', 'subject_id', 'date'):
            test_dates.setdefault((class_id, subject_id), []).append(day)

    cells = {}
    for cs in class_subjects:
        key = (cs['class_assigned_id'], cs['subject_id'])
        students = takers.get(cs['id'], set())
        count = tests.get(key, 0)
        expected = count * len(students) - sum(
            1 for sid in students if sid in left
            for day in test_dates.get(key, ()) if day > left[sid]
        )
        done = min(expected, sum(n for sid, n in entered.get(key, {}).items() if sid in students))
        cells[key] = {
            'tests': count,
            'students': len(students),
            'entered': done,
            'expected': expected,
            'percent': round(done / expected * 100) if expected else None,
        }
    subjects = list(Subject.objects.filter(pk__in=subject_ids).order_by('name'))
    rows = []
    for class_obj in Class.objects.filter(pk__in=class_ids).order_by('level_type', 'level_number', 'name'):
        row_cells = []
        for subject in subjects:
            cell = cells.get((class_obj.pk, subject.pk))
            row_cells.append(dict(cell, subject=subject) if cell else None)
        rows.append({'class': class_obj, 'cells': row_cells})
    return {'subjects': subjects, 'rows': rows}


# How many "still to do" lines the gradebook page lists before "and N more"
MARKS_TODO_LIMIT = 8


def marks_overview(term):
    """
    Have all the marks for ``term`` been entered? For the admin's gradebook
    page, in plain words: built on marking_grid, so the grid behind
    "Show all subjects at once" always agrees with it.

    Returns {
      'grid': marking_grid(term),
      'classes': per class {'class', 'subjects', 'missing', 'without_assessments',
                 'no_subjects', 'status'}; subjects are
                 {'subject', 'teacher', 'assessments', 'students', 'missing', 'entered',
                 'expected'},
      'classes_done', 'classes_total',
      'todo': marks missing, [{'class', 'subject', 'teacher', 'missing'}],
      'more_todo': how many past MARKS_TODO_LIMIT,
      'no_subjects': classes with students taking no subject, [{'class', 'count'}],
      'all_in': every class has assessments and none is missing a mark,
    }
    A class's status: 'missing', 'none' (no assessments yet) or 'done'.
    """
    grid = marking_grid(term)
    result = {'grid': grid, 'classes': [], 'classes_done': 0, 'classes_total': 0,
              'todo': [], 'more_todo': 0, 'no_subjects': [], 'all_in': False}
    if not term or not grid['rows']:
        return result

    class_ids = [row['class'].pk for row in grid['rows']]
    class_subjects = ClassSubject.objects.filter(class_assigned_id__in=class_ids)
    teachers = {
        (cs.class_assigned_id, cs.subject_id): cs.teacher
        for cs in class_subjects.select_related('teacher')
    }
    # Students in each class this term taking no subject at all: no marks
    # are expected from them, so they'd get no report card
    members = _class_members(class_ids, term)
    takers = _subject_takers([cs.pk for cs in class_subjects], term)
    taking = {}
    for cs in class_subjects:
        taking.setdefault(cs.class_assigned_id, set()).update(takers.get(cs.pk, set()))

    todo = []
    for row in grid['rows']:
        klass = row['class']
        subjects = []
        for cell in row['cells']:
            if not cell:
                continue
            subjects.append({
                'subject': cell['subject'],
                'teacher': teachers.get((klass.pk, cell['subject'].pk)),
                'assessments': cell['tests'],
                'students': cell['students'],
                'entered': cell['entered'],
                'expected': cell['expected'],
                'missing': cell['expected'] - cell['entered'],
            })
        missing = sum(s['missing'] for s in subjects)
        with_assessments = [s for s in subjects if s['assessments']]
        no_subjects = len(members.get(klass.pk, set()) - taking.get(klass.pk, set()))
        status = 'missing' if missing else ('done' if with_assessments else 'none')
        result['classes'].append({
            'class': klass,
            'subjects': subjects,
            'missing': missing,
            'without_assessments': [s for s in subjects if not s['assessments']],
            'no_subjects': no_subjects,
            'status': status,
        })
        result['classes_total'] += 1
        if status == 'done':
            result['classes_done'] += 1
        if no_subjects:
            result['no_subjects'].append({'class': klass, 'count': no_subjects})
        for s in subjects:
            if s['missing']:
                todo.append({'class': klass, 'subject': s['subject'], 'teacher': s['teacher'],
                             'missing': s['missing']})

    result['todo'] = todo[:MARKS_TODO_LIMIT]
    result['more_todo'] = max(0, len(todo) - MARKS_TODO_LIMIT)
    result['all_in'] = (result['classes_done'] == result['classes_total']
                        and not todo and not result['no_subjects'])
    return result
