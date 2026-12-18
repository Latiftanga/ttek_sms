import uuid
from collections import defaultdict
from html import escape as html_escape
from django.conf import settings
from django.db import models
from django.core.validators import MinValueValidator, MaxValueValidator
from django.core.exceptions import ValidationError
from decimal import Decimal
from academics.models import Subject
from students.models import Student
from core.models import Term


class GradingSystem(models.Model):
    """Defines a grading system (e.g., WASSCE, BECE, or custom system)"""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    SCHOOL_LEVELS = [
        ('BASIC', 'Basic School'),
        ('SHS', 'Senior High School'),
    ]

    name = models.CharField(
        max_length=100,
        unique=True,
        help_text='Name of the grading system (e.g., WASSCE, BECE, Custom)'
    )
    level = models.CharField(
        max_length=10,
        choices=SCHOOL_LEVELS,
        help_text='School level this grading system is for'
    )
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    # Ghana-specific configuration
    pass_mark = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=50.00,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text='Minimum percentage to pass a subject (default 50%)'
    )
    credit_mark = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=50.00,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text='Minimum percentage for a credit pass (WASSCE: 50% for C6)'
    )
    # For WASSCE aggregate calculation (best 6 subjects)
    aggregate_subjects_count = models.PositiveSmallIntegerField(
        default=6,
        help_text='Number of best subjects used for aggregate calculation (WASSCE: 6)'
    )
    # Minimum subjects to pass for promotion
    min_subjects_to_pass = models.PositiveSmallIntegerField(
        default=0,
        help_text='Minimum subjects a student must pass for promotion (0 = use average only)'
    )
    # Minimum average for promotion
    min_average_for_promotion = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=40.00,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text='Minimum average percentage required for promotion'
    )
    # Core subjects requirement for promotion (Ghana: must pass all core subjects)
    require_core_pass = models.BooleanField(
        default=True,
        help_text='Require passing all core subjects for promotion (Ghana standard)'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.name} ({self.get_level_display()})"

    def is_passing_score(self, score):
        """Check if a score is passing based on this grading system's pass mark."""
        if score is None:
            return False
        return Decimal(str(score)) >= self.pass_mark

    def is_credit_score(self, score):
        """Check if a score qualifies for a credit pass."""
        if score is None:
            return False
        return Decimal(str(score)) >= self.credit_mark

    def get_grade_for_score(self, score, grade_scales=None):
        """
        Look up the grade for a given score.

        Args:
            score: The score to look up
            grade_scales: Optional pre-fetched list of GradeScale objects (for efficiency).
                         If not provided, will query the database.
        """
        if score is None:
            return None

        # Threshold-based matching: first scale where score >= min_percentage
        # wins (scales sorted highest-first). Industry-standard approach that
        # eliminates gaps between ranges.
        if grade_scales is not None:
            score_decimal = Decimal(str(score))
            for scale in sorted(grade_scales, key=lambda s: s.min_percentage, reverse=True):
                if score_decimal >= scale.min_percentage:
                    return scale
            return None

        # Fallback to database query
        return self.scales.filter(
            min_percentage__lte=score,
        ).order_by('-min_percentage').first()

    def calculate_aggregate(self, subject_grades, grade_scales=None):
        """
        Calculate WASSCE-style aggregate from best N subjects.
        Returns tuple of (aggregate_points, subjects_used).
        Lower aggregate is better (best possible = 6 for 6 subjects with A1).

        Args:
            subject_grades: List of SubjectTermGrade objects
            grade_scales: Optional pre-fetched list of GradeScale objects.
                         If not provided, will fetch once at the start (optimized).
        """
        # Get grades with aggregate points, sorted by points (best first)
        grades_with_points = [
            sg for sg in subject_grades
            if sg.total_score is not None
        ]

        if not grades_with_points:
            return None, []

        # Prefetch grade scales once if not provided (optimization: single query)
        if grade_scales is None:
            grade_scales = list(self.scales.all().order_by('-min_percentage'))

        # Get aggregate points for each grade (now O(n*m) in memory, no DB queries)
        grade_points = []
        for sg in grades_with_points:
            grade_scale = self.get_grade_for_score(sg.total_score, grade_scales)
            if grade_scale and grade_scale.aggregate_points:
                grade_points.append({
                    'subject_grade': sg,
                    'points': grade_scale.aggregate_points,
                    'is_core': sg.subject.is_core
                })

        if not grade_points:
            return None, []

        # Sort by aggregate points (best first, lower is better)
        grade_points.sort(key=lambda x: x['points'])

        # Take best N subjects (default 6 for WASSCE)
        best_subjects = grade_points[:self.aggregate_subjects_count]
        aggregate = sum(gp['points'] for gp in best_subjects)

        return aggregate, [gp['subject_grade'] for gp in best_subjects]

    def check_promotion_eligibility(self, term_report, core_grades=None):
        """
        Check if a student is eligible for promotion based on Ghana education rules.
        Returns tuple of (is_eligible, reasons).

        Args:
            core_grades: Optional prefetched core SubjectTermGrades for this student.
                         If None, queries the database (fallback for single-student use).
        """
        reasons = []
        is_eligible = True

        # Check minimum average
        if term_report.average is None or term_report.average < self.min_average_for_promotion:
            is_eligible = False
            average = f'{term_report.average:.1f}%' if term_report.average is not None else 'none'
            reasons.append(f"Average ({average}) below required {self.min_average_for_promotion}%")

        # Check minimum subjects passed
        if self.min_subjects_to_pass > 0:
            if term_report.subjects_passed < self.min_subjects_to_pass:
                is_eligible = False
                reasons.append(
                    f"Only passed {term_report.subjects_passed} subjects, "
                    f"need at least {self.min_subjects_to_pass}"
                )

        # Check core subjects requirement
        if self.require_core_pass:
            if core_grades is None:
                core_grades = SubjectTermGrade.objects.filter(
                    student=term_report.student,
                    term=term_report.term,
                    subject__is_core=True
                ).select_related('subject')
            failed_core = [
                sg for sg in core_grades
                if sg.total_score is not None and not self.is_passing_score(sg.total_score)
            ]
            if failed_core:
                is_eligible = False
                failed_names = ', '.join(sg.subject.name for sg in failed_core)
                reasons.append(f"Failed core subjects: {failed_names}")

        return is_eligible, reasons

    class Meta:
        db_table = 'grading_system'
        ordering = ['level', 'name']
        verbose_name = 'Grading System'
        verbose_name_plural = 'Grading Systems'


class GradeScale(models.Model):
    """Defines a grade within a grading system (e.g., A1 = 80-100 for WASSCE)"""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    grading_system = models.ForeignKey(
        GradingSystem,
        on_delete=models.CASCADE,
        related_name='scales',
        db_index=True
    )
    grade_label = models.CharField(
        max_length=10,
        help_text='Grade label (e.g., A1, B2, C6 for WASSCE; A, B, C for BECE)'
    )
    min_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text='Minimum percentage for this grade (inclusive)'
    )
    max_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text='Maximum percentage for this grade (inclusive)'
    )
    aggregate_points = models.IntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(9)],
        help_text='Aggregate points for WASSCE/BECE (1-9, where 1 is best)'
    )
    interpretation = models.CharField(
        max_length=50,
        blank=True,
        help_text='Grade interpretation (e.g., Excellent, Very Good, Credit, Pass, Fail)'
    )
    is_pass = models.BooleanField(
        default=True,
        help_text='Whether this grade is considered passing'
    )
    is_credit = models.BooleanField(
        default=True,
        help_text='Whether this grade is a credit pass (relevant for university admission)'
    )
    order = models.IntegerField(
        default=0,
        help_text='Display order (lower numbers appear first)'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.grade_label} ({self.min_percentage}-{self.max_percentage}%) - {self.interpretation}"

    def clean(self):
        """Validate that min <= max and ranges don't overlap"""
        if self.min_percentage > self.max_percentage:
            raise ValidationError('Minimum percentage cannot be greater than maximum percentage')

        # Check for overlapping ranges within the same grading system
        overlapping = GradeScale.objects.filter(
            grading_system=self.grading_system
        ).exclude(pk=self.pk).filter(
            models.Q(
                min_percentage__lte=self.max_percentage,
                max_percentage__gte=self.min_percentage
            )
        )

        if overlapping.exists():
            raise ValidationError(
                f'Grade range overlaps with existing grade: {overlapping.first()}'
            )

    class Meta:
        db_table = 'grade_scale'
        ordering = ['grading_system', 'order', '-min_percentage']
        verbose_name = 'Grade Scale'
        verbose_name_plural = 'Grade Scales'
        unique_together = ['grading_system', 'grade_label']
        indexes = [
            models.Index(fields=['grading_system', 'min_percentage', 'max_percentage']),
        ]
        constraints = [
            # Ensure min_percentage <= max_percentage
            models.CheckConstraint(
                check=models.Q(min_percentage__lte=models.F('max_percentage')),
                name='grade_scale_min_lte_max'
            ),
            # Ensure percentages are within 0-100 range
            models.CheckConstraint(
                check=models.Q(min_percentage__gte=0) & models.Q(min_percentage__lte=100),
                name='grade_scale_min_percentage_range'
            ),
            models.CheckConstraint(
                check=models.Q(max_percentage__gte=0) & models.Q(max_percentage__lte=100),
                name='grade_scale_max_percentage_range'
            ),
        ]


SUMMATIVE_HINTS = ('end of term', 'end-of-term', 'end of semester', 'final', 'terminal', 'termly')


def guess_category_type(name, short_name=''):
    """
    Summative for an end-of-term exam ("End of Term Exam", "Final Exam",
    "Supervised Termly Assessment", "Examination"), formative for the rest,
    including mid-term and mid-semester exams, which count as class work.
    """
    text = f'{name} {short_name}'.lower()
    if 'mid' in text:
        return 'CLASS_SCORE'
    if 'exam' in text or any(hint in text for hint in SUMMATIVE_HINTS):
        return 'EXAM'
    return 'CLASS_SCORE'


# Class levels in school order, for listing a set's levels
LEVEL_ORDER = ('creche', 'nursery', 'kg', 'basic', 'shs')


class AssessmentCategorySet(models.Model):
    """
    A group of assessment categories some class levels use, whose weights
    add up to 100 (e.g. "Early years" for Creche to KG, "Primary" for
    Basic 1-6). Each level uses one set (CategorySetLevel); levels not
    given to a set use the default one. A school that never splits its
    categories has just the default set, "All classes".

    Which set a class uses in a term comes from its assessments that term
    once it has any (gradebook.categories.set_for), so moving a level to
    another set never mixes two sets in one class's term.
    """
    DEFAULT_NAME = 'All classes'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100, unique=True)
    is_default = models.BooleanField(
        default=False,
        help_text='Used by every class level not given to another set',
    )
    order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'assessment_category_set'
        ordering = ['-is_default', 'order', 'name']
        constraints = [
            models.UniqueConstraint(
                fields=['is_default'], condition=models.Q(is_default=True),
                name='one_default_category_set',
            ),
        ]

    def __str__(self):
        return self.name

    @classmethod
    def default(cls):
        """The default set, made if the school has none yet (a new school, seed data, tests)."""
        found = cls.objects.filter(is_default=True).first()
        if found is not None:
            return found
        found, _ = cls.objects.get_or_create(name=cls.DEFAULT_NAME, defaults={'is_default': True})
        if not found.is_default:
            found.is_default = True
            found.save(update_fields=['is_default', 'updated_at'])
        return found

    def active_total(self, exclude=None):
        """Weight given to this set's categories in use (less ``exclude``, a category)."""
        categories = self.categories.filter(is_active=True)
        if exclude is not None and exclude.pk:
            categories = categories.exclude(pk=exclude.pk)
        return categories.aggregate(total=models.Sum('percentage'))['total'] or 0


class CategorySetLevel(models.Model):
    """A class level (e.g. Creche 1, Basic 4) and the category set it uses. A level appears at most once."""
    category_set = models.ForeignKey(
        AssessmentCategorySet, on_delete=models.CASCADE, related_name='levels',
    )
    level_type = models.CharField(max_length=20)
    level_number = models.PositiveSmallIntegerField()

    class Meta:
        db_table = 'assessment_category_set_level'
        constraints = [
            models.UniqueConstraint(fields=['level_type', 'level_number'], name='one_category_set_per_level'),
        ]

    def __str__(self):
        return f'{self.level_type} {self.level_number}: {self.category_set}'


class AssessmentCategory(models.Model):
    """
    School-wide assessment categories (applies to all subjects).
    e.g., Class Score (30%), Examination (70%)
    """
    # Every category is formative (continuous assessment / class work, adds
    # up to the Class Score) or summative (the end-of-term exam, the Exam
    # score). The stored values predate the formative/summative wording and
    # are kept because saved grade breakdowns (SubjectTermGrade.category_scores)
    # record them.
    FORMATIVE = 'CLASS_SCORE'
    SUMMATIVE = 'EXAM'
    CATEGORY_TYPES = [
        (FORMATIVE, 'Formative (class work / CA)'),
        (SUMMATIVE, 'Summative (end-of-term exam)'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # The set of class levels that use it. Fixed once made: assessments in
    # it belong to classes that used this set.
    category_set = models.ForeignKey(
        AssessmentCategorySet, on_delete=models.PROTECT, related_name='categories',
    )
    name = models.CharField(
        max_length=100,
        help_text='Category name (e.g., Class Score, Examination)'
    )
    short_name = models.CharField(
        max_length=10,
        help_text='Short code (e.g., CA, EXAM)'
    )
    category_type = models.CharField(
        max_length=15,
        choices=CATEGORY_TYPES,
        help_text='Formative counts in the Class Score, summative in the Exam score'
    )
    percentage = models.IntegerField(
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text='Weight percentage for this category (0-100)'
    )
    order = models.PositiveSmallIntegerField(
        default=0,
        help_text='Display order (lower numbers appear first)'
    )
    # Advisory fields for assessment count guidance
    expected_assessments = models.PositiveSmallIntegerField(
        default=0,
        help_text='Recommended number of assessments per term (0 = no recommendation)'
    )
    min_assessments = models.PositiveSmallIntegerField(
        default=0,
        help_text='Minimum required assessments per term (0 = no minimum)'
    )
    max_assessments = models.PositiveSmallIntegerField(
        default=0,
        help_text=(
            'Most tests a class can have in this category per subject per term '
            '(0 = as many as needed, the default; 1 for e.g. the end-of-term exam).'
        )
    )
    default_max_marks = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        # Matches the points_possible range assignment_create/assignment_edit
        # enforce (1-9999) - this value gets used as points_possible verbatim
        # when a teacher leaves the marks field blank, so anything outside
        # that range would make assignment creation fail every time for the
        # category it's set on.
        validators=[MinValueValidator(Decimal('1')), MaxValueValidator(Decimal('9999'))],
        help_text=(
            'Default maximum marks for new assignments in this category. Pre-fills '
            'the marks field when a teacher creates an assignment, but can still be '
            'overridden per assignment. Leave blank to require teachers to enter it '
            'manually every time.'
        )
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.name} ({self.percentage}%)"

    def clean(self):
        """Validate that the weights of the categories in use in its set don't exceed 100%"""
        if self.percentage is None or self.category_set_id is None:
            return

        total = self.category_set.active_total(exclude=self)

        if self.is_active and total + self.percentage > 100:
            raise ValidationError(
                f'Total percentage cannot exceed 100%. Current: {total}%, Adding: {self.percentage}%'
            )

    @property
    def is_summative(self):
        return self.category_type == self.SUMMATIVE

    def save(self, *args, **kwargs):
        # Code that doesn't say (seed scripts, tests) gets the type from the name
        if self.category_type not in (self.FORMATIVE, self.SUMMATIVE):
            self.category_type = guess_category_type(self.name, self.short_name)
        # Code that doesn't say (seed scripts, tests) puts it in the default set
        if self.category_set_id is None:
            self.category_set = AssessmentCategorySet.default()
        # Skip validation for programmatic saves (migrations, bulk ops)
        if not kwargs.pop('skip_validation', False):
            self.full_clean()
        super().save(*args, **kwargs)

    def get_assessment_count(self, class_obj, subject, term):
        """How many tests ``class_obj`` has in this category for subject/term."""
        return Assignment.objects.filter(
            assessment_category=self,
            class_assigned=class_obj,
            subject=subject,
            term=term
        ).count()

    def get_assessment_status(self, class_obj, subject, term):
        """
        Check if the assessment count for a subject/term meets the advisory guidelines.

        Returns a dict with:
        - count: actual number of assessments
        - expected: recommended count (0 if none set)
        - min: minimum required (0 if none set)
        - max: maximum allowed (0 if none set)
        - status: 'ok', 'below_min', 'above_max', 'below_expected', 'above_expected'
        - message: human-readable status message
        """
        count = self.get_assessment_count(class_obj, subject, term)

        result = {
            'count': count,
            'expected': self.expected_assessments,
            'min': self.min_assessments,
            'max': self.max_assessments,
            'status': 'ok',
            'message': '',
        }

        # Check minimum constraint (strict)
        if self.min_assessments > 0 and count < self.min_assessments:
            result['status'] = 'below_min'
            result['message'] = f'Requires at least {self.min_assessments} assessment(s), has {count}'
            return result

        # Check maximum constraint (strict)
        if self.max_assessments > 0 and count > self.max_assessments:
            result['status'] = 'above_max'
            result['message'] = f'Maximum {self.max_assessments} assessment(s) allowed, has {count}'
            return result

        # Check expected count (advisory, not strict)
        if self.expected_assessments > 0:
            if count < self.expected_assessments:
                result['status'] = 'below_expected'
                result['message'] = f'Expected {self.expected_assessments}, has {count}'
            elif count > self.expected_assessments:
                result['status'] = 'above_expected'
                result['message'] = f'Expected {self.expected_assessments}, has {count}'

        return result

    def validate_assessment_count(self, class_obj, subject, term):
        """
        Validate that the assessment count meets minimum/maximum constraints.
        Raises ValidationError if constraints are violated.
        """
        status = self.get_assessment_status(class_obj, subject, term)

        if status['status'] == 'below_min':
            raise ValidationError(status['message'])
        if status['status'] == 'above_max':
            raise ValidationError(status['message'])

    class Meta:
        db_table = 'assessment_category'
        ordering = ['order', 'name']
        verbose_name = 'Assessment Category'
        verbose_name_plural = 'Assessment Categories'
        constraints = [
            # Two sets can each have e.g. "Class Work"; one set can't twice
            models.UniqueConstraint(fields=['category_set', 'name'], name='unique_category_name_in_set'),
            # Ensure percentage is within 0-100 range
            models.CheckConstraint(
                check=models.Q(percentage__gte=0) & models.Q(percentage__lte=100),
                name='assessment_category_percentage_range'
            ),
        ]


class Assignment(models.Model):
    """
    One test, quiz, project or exam a class sat in a subject in a term,
    e.g. Quiz 1, Mid-term Test, Final Exam - in one of the school's
    assessment categories.

    Each class has its own: Basic 1's Maths quiz isn't on Basic 6's score
    sheet, the category limits count per class, and only the class's own
    subject teacher (or an admin) can change it.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    assessment_category = models.ForeignKey(
        AssessmentCategory,
        on_delete=models.CASCADE,
        related_name='assignments',
        db_index=True
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.CASCADE,
        related_name='assignments',
        db_index=True
    )
    term = models.ForeignKey(
        Term,
        on_delete=models.CASCADE,
        related_name='assignments',
        db_index=True
    )
    class_assigned = models.ForeignKey(
        'academics.Class',
        on_delete=models.PROTECT,
        related_name='assessments',
        help_text='The class that sat it',
    )
    name = models.CharField(
        max_length=100,
        help_text='Assignment name (e.g., Quiz 1, Mid-term Test)'
    )
    points_possible = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
        help_text='Maximum points available for this assignment'
    )
    date = models.DateField(
        help_text='Date the assignment was administered'
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        help_text='Date/time the assignment was recorded in the system'
    )
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.class_assigned} {self.subject.name} - {self.assessment_category.short_name}: {self.name}"

    def get_student_score(self, student):
        """Get a specific student's score for this assignment"""
        return self.scores.filter(student=student).first()

    class Meta:
        db_table = 'assignment'
        ordering = ['term', 'subject', 'assessment_category__order', 'name']
        verbose_name = 'Assignment'
        verbose_name_plural = 'Assignments'
        unique_together = ['assessment_category', 'class_assigned', 'subject', 'term', 'name']
        indexes = [
            models.Index(fields=['class_assigned', 'subject', 'term']),
            models.Index(fields=['subject', 'term', 'assessment_category']),
        ]
        constraints = [
            # Ensure points_possible > 0
            models.CheckConstraint(
                check=models.Q(points_possible__gt=0),
                name='assignment_points_positive'
            ),
        ]


class Score(models.Model):
    """Student score for an individual assignment"""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name='scores',
        db_index=True
    )
    assignment = models.ForeignKey(
        Assignment,
        on_delete=models.CASCADE,
        related_name='scores',
        db_index=True
    )
    points = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0'))],
        help_text='Points earned on this assignment'
    )
    feedback = models.CharField(
        max_length=200,
        blank=True,
        default='',
        help_text='Optional teacher feedback for this score'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.student} - {self.assignment.name}: {self.points}/{self.assignment.points_possible}"

    def clean(self):
        """Validate that points don't exceed points_possible"""
        if self.points is not None and self.points > self.assignment.points_possible:
            raise ValidationError(
                f'Points ({self.points}) cannot exceed points possible ({self.assignment.points_possible})'
            )

    def get_percentage(self):
        """Get the percentage score for this assignment"""
        if self.points is None:
            return Decimal('0')
        return round((Decimal(str(self.points)) / Decimal(str(self.assignment.points_possible))) * 100, 2)

    class Meta:
        db_table = 'score'
        ordering = ['student', 'assignment']
        verbose_name = 'Score'
        verbose_name_plural = 'Scores'
        unique_together = ['student', 'assignment']
        # Note: ['student', 'assignment'] index is implicit from unique_together
        constraints = [
            # Ensure points >= 0
            models.CheckConstraint(
                check=models.Q(points__gte=0),
                name='score_points_non_negative'
            ),
        ]


class ScoreAuditLog(models.Model):
    """
    Audit log for score changes. Tracks who changed what and when.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ACTION_CHOICES = [
        ('CREATE', 'Created'),
        ('UPDATE', 'Updated'),
        ('DELETE', 'Deleted'),
    ]

    # The score being audited (null if deleted)
    score = models.ForeignKey(
        Score,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_logs'
    )

    # Store identifiers separately in case score is deleted
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name='score_audit_logs'
    )
    assignment = models.ForeignKey(
        Assignment,
        on_delete=models.CASCADE,
        related_name='score_audit_logs'
    )

    # Who made the change
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='score_audit_logs'
    )

    # What changed
    action = models.CharField(max_length=10, choices=ACTION_CHOICES)
    old_value = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Previous score value'
    )
    new_value = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='New score value'
    )

    # When
    created_at = models.DateTimeField(auto_now_add=True)

    # Optional: extra context
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)

    def __str__(self):
        return f"{self.get_action_display()} score for {self.student} on {self.assignment.name} by {self.user}"

    class Meta:
        db_table = 'score_audit_log'
        ordering = ['-created_at']
        verbose_name = 'Score Audit Log'
        verbose_name_plural = 'Score Audit Logs'
        indexes = [
            models.Index(fields=['student', 'assignment']),
            models.Index(fields=['user', 'created_at']),
            models.Index(fields=['-created_at']),
        ]


class SubjectTermGrade(models.Model):
    """
    Aggregated term grade for a student in a subject.
    Computed from individual Scores.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name='subject_grades',
        db_index=True
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.CASCADE,
        related_name='term_grades',
        db_index=True
    )
    term = models.ForeignKey(
        Term,
        on_delete=models.CASCADE,
        related_name='subject_grades',
        db_index=True
    )

    # Score breakdown by category (computed)
    class_score = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Class work/CA total percentage (legacy, for standard 2-category system)'
    )
    exam_score = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Examination percentage (legacy, for standard 2-category system)'
    )
    # The breakdown as calculated, kept so report cards show the categories
    # and weights the term used even after they change. Format:
    # {"<category id>": {"score": 15.5 or None, "short_name": "CA", "name": "Class Score",
    #                    "percentage": 30, "category_type": "CLASS_SCORE", "order": 1}, ...}
    category_scores = models.JSONField(
        default=dict,
        blank=True,
        help_text='Scores for each assessment category (supports multiple categories)'
    )
    total_score = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Total percentage (sum of all category scores)'
    )

    # Grade (looked up from GradeScale)
    grade = models.CharField(
        max_length=5,
        blank=True,
        help_text='Grade label (e.g., A1, B2)'
    )
    grade_remark = models.CharField(
        max_length=50,
        blank=True,
        help_text='Grade interpretation (e.g., Excellent)'
    )

    # Position in class for this subject
    position = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text='Class rank for this subject'
    )

    teacher_remark = models.CharField(max_length=200, blank=True)

    # Pass/fail status (set from GradeScale.is_pass during grade calculation)
    is_passing = models.BooleanField(
        default=False,
        help_text='Whether this grade is a pass based on grading system'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.student} - {self.subject.name} ({self.term}): {self.total_score}%"

    def calculate_scores(self):
        """Calculate scores from individual assignment scores.

        Populates:
        - category_scores: JSON with all category breakdowns
        - class_score: Sum of CLASS_SCORE type categories (legacy)
        - exam_score: Sum of EXAM type categories (legacy)
        - total_score: Sum of all categories

        Delegates to calculate_category_scores() (gradebook.utils) - the
        same function the bulk "Calculate Grades" path uses - instead of
        its own copy of the weighting formula. This method isn't called
        anywhere in production (only single-student test/shell use), and a
        second independent copy had already drifted out of sync with the
        real one before this delegation (a fully-graded category weighted
        every assignment equally regardless of its own points_possible,
        instead of pooling earned/possible points first).
        """
        from .utils import categories_counted, calculate_category_scores

        # Pre-fetch all assignments for this subject/term with their scores
        # in ONE query, then build the same lookup shapes
        # calculate_category_scores() expects from the bulk path.
        all_assignments = list(Assignment.objects.filter(
            subject=self.subject,
            term=self.term
        ).select_related('assessment_category'))
        # Only the category set the student's marks are in (their class's)
        from .categories import class_in_term, in_one_set, set_of_marked
        category_set = set_of_marked(self.student_id, all_assignments)
        all_assignments = in_one_set(all_assignments, category_set) if category_set else []
        categories = categories_counted(all_assignments)

        assignments_by_subject_category = defaultdict(list)
        for assignment in all_assignments:
            assignments_by_subject_category[(self.subject_id, assignment.assessment_category_id)].append(assignment)

        assignment_ids = [a.id for a in all_assignments]
        scores_lookup = {}
        if assignment_ids:
            for score in Score.objects.filter(
                student=self.student,
                assignment_id__in=assignment_ids
            ).only('assignment_id', 'points'):
                scores_lookup[(self.student_id, score.assignment_id)] = score

        result = calculate_category_scores(
            student_id=self.student_id,
            subject_id=self.subject_id,
            categories=categories,
            assignments_by_subject_category=dict(assignments_by_subject_category),
            scores_lookup=scores_lookup,
            class_id=getattr(class_in_term(self.student, self.term), 'pk', None),
        )

        self.category_scores = result['category_scores_json']
        self.class_score = result['class_score']
        self.exam_score = result['exam_score']
        self.total_score = result['total_score']

        return {
            entry['short_name']: Decimal(str(entry['score'])) if entry['score'] is not None else None
            for entry in result['category_scores_json'].values()
        }

    def determine_grade(self, grading_system, grade_scales=None):
        """Look up grade from GradeScale based on total_score.

        Args:
            grading_system: GradingSystem instance
            grade_scales: Optional pre-fetched list of GradeScale objects.
                         If not provided, will fetch from the grading system.
        """
        from .utils import determine_grade_from_scales

        if self.total_score is None:
            self.grade = ''
            self.grade_remark = ''
            self.is_passing = False
            return

        if grade_scales is None:
            grade_scales = list(
                grading_system.scales.all().order_by('-min_percentage')
            )

        grade_info = determine_grade_from_scales(self.total_score, grade_scales)
        self.grade = grade_info['grade']
        self.grade_remark = grade_info['grade_remark']
        self.is_passing = grade_info['is_passing']

    class Meta:
        db_table = 'subject_term_grade'
        ordering = ['term', 'subject', '-total_score']
        verbose_name = 'Subject Term Grade'
        verbose_name_plural = 'Subject Term Grades'
        unique_together = ['student', 'subject', 'term']
        indexes = [
            models.Index(fields=['student', 'term']),
            models.Index(fields=['subject', 'term', 'total_score']),
            models.Index(fields=['is_passing']),  # For filtering passing/failing grades
        ]


class TermReport(models.Model):
    """
    Overall term report for a student (report card summary).
    Aggregated from SubjectTermGrades.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name='term_reports',
        db_index=True
    )
    term = models.ForeignKey(
        Term,
        on_delete=models.CASCADE,
        related_name='term_reports',
        db_index=True
    )
    # A student who left the school during this term gets no report card
    # for it (and no position) unless an admin chooses to give one, e.g.
    # they left after the end-of-term exams (TermScope.report_students).
    report_card_on_leaving = models.BooleanField(
        default=False,
        help_text='Give a report card for this term although the student left during it',
    )

    # Aggregated scores
    total_marks = models.DecimalField(
        max_digits=7,
        decimal_places=2,
        default=0,
        help_text='Sum of all subject scores'
    )
    average = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
        help_text='Average percentage across all subjects'
    )

    # Class position
    position = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text='Overall class position'
    )
    out_of = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text='Total students in class'
    )

    # Subject counts
    subjects_taken = models.PositiveSmallIntegerField(default=0)
    subjects_passed = models.PositiveSmallIntegerField(default=0)
    subjects_failed = models.PositiveSmallIntegerField(default=0)

    # Ghana SHS-specific: WASSCE aggregate and credits
    aggregate = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text='WASSCE aggregate (sum of best 6 subject grades, lower is better)'
    )
    credits_count = models.PositiveSmallIntegerField(
        default=0,
        help_text='Number of subjects with credit passes (C6 or better)'
    )
    core_subjects_passed = models.PositiveSmallIntegerField(
        default=0,
        help_text='Number of core subjects passed'
    )
    core_subjects_total = models.PositiveSmallIntegerField(
        default=0,
        help_text='Total number of core subjects taken'
    )

    # Remarks
    class_teacher_remark = models.TextField(blank=True)
    head_teacher_remark = models.TextField(blank=True)

    # Conduct and Behavior Ratings
    CONDUCT_CHOICES = [
        ('A', 'Excellent'),
        ('B', 'Very Good'),
        ('C', 'Good'),
        ('D', 'Fair'),
        ('E', 'Poor'),
    ]
    # One "Conduct and Attitude" rating on report cards (attitude was merged
    # into it: migration 0030)
    conduct_rating = models.CharField(
        max_length=200,
        blank=True,
        help_text='Conduct and attitude (free text)'
    )
    # No longer entered or shown; kept empty so old data could be recovered
    attitude_rating = models.CharField(
        max_length=100,
        blank=True,
        help_text='No longer used: merged into conduct_rating'
    )
    # Labelled "Talent Area" on report cards and the remarks page
    interest_rating = models.CharField(
        max_length=100,
        blank=True,
        help_text='Interest in school activities (free text)'
    )

    # Approval tracking
    class_teacher_signed = models.BooleanField(
        default=False,
        help_text='Class teacher has confirmed the remarks'
    )
    class_teacher_signed_at = models.DateTimeField(null=True, blank=True)
    head_teacher_approved = models.BooleanField(
        default=False,
        help_text='Head teacher has approved the report'
    )
    head_teacher_approved_at = models.DateTimeField(null=True, blank=True)

    # Attendance (optional, pulled from AttendanceRecord)
    attendance_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True
    )
    days_present = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text='Number of days present in the term'
    )
    days_absent = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text='Number of days absent in the term'
    )
    days_excused = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text='Number of valid school days the student was excused'
    )
    total_school_days = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text='Total school days in the term'
    )
    times_late = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text='Number of times student was late in the term'
    )
    holiday_breakdown = models.JSONField(
        null=True,
        blank=True,
        help_text='Snapshot of excluded-day counts by category for the term, e.g. {"Public Holiday": 5, "Weather Closure": 3}'
    )

    # Promotion (for final term)
    promoted = models.BooleanField(
        null=True,
        blank=True,
        help_text='Promotion status (null = not final term)'
    )
    promoted_to = models.ForeignKey(
        'academics.Class',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='promoted_students',
        help_text='Class promoted to (if promoted)'
    )
    promotion_remarks = models.TextField(
        blank=True,
        help_text='Reasons for promotion decision'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.student} - {self.term}: Position {self.position}/{self.out_of}"

    def save(self, *args, **kwargs):
        # Clear promoted_to if not promoted (prevent stale references)
        if self.promoted is not True:
            self.promoted_to = None
        super().save(*args, **kwargs)

    def calculate_aggregates(self, grading_system=None):
        """
        Recalculate all aggregates from SubjectTermGrades.
        Uses grading_system for pass/credit thresholds if provided.
        """
        grades_list = list(SubjectTermGrade.objects.filter(
            student=self.student,
            term=self.term,
            total_score__isnull=False
        ).select_related('subject'))

        if not grades_list:
            return

        total = sum(sg.total_score for sg in grades_list)
        count = len(grades_list)

        self.total_marks = total
        self.average = round(total / count, 2) if count > 0 else Decimal('0.0')
        self.subjects_taken = count

        # Count passed/failed using the is_passing flag set by grade scale
        passed_grades = [sg for sg in grades_list if sg.is_passing]
        self.subjects_passed = len(passed_grades)
        self.subjects_failed = count - self.subjects_passed

        # Count credits using threshold-based grade scale lookup
        if grading_system:
            grade_scales = list(grading_system.scales.all().order_by('-min_percentage'))
            credits = 0
            for sg in grades_list:
                scale = grading_system.get_grade_for_score(sg.total_score, grade_scales)
                if scale and scale.is_credit:
                    credits += 1
            self.credits_count = credits
        else:
            # Fallback: count subjects with is_passing as credits
            self.credits_count = len(passed_grades)

        # Core subjects breakdown
        core_grades = [sg for sg in grades_list if sg.subject.is_core]
        self.core_subjects_total = len(core_grades)
        self.core_subjects_passed = len([
            sg for sg in core_grades if sg.is_passing
        ])

        # Calculate WASSCE aggregate if grading system provided
        if grading_system:
            aggregate, _ = grading_system.calculate_aggregate(grades_list)
            self.aggregate = aggregate

    def calculate_attendance(self):
        """
        Calculate attendance for the term against the real school calendar
        (valid school days = configured working weekdays minus holidays/
        closures), not just however many AttendanceSession rows happen to
        exist. Computes days_present, days_absent, days_excused, times_late,
        and attendance_percentage.

        Delegates the actual day-resolution to compute_term_attendance_stats
        (gradebook.utils) - the same helper the bulk term-report generation
        path uses - so a per-lesson class's mixed-status days and mid-term
        transfers are handled identically here, and the two can't drift back
        out of sync with each other.
        """
        from django.utils import timezone
        from core.utils import get_valid_school_days, get_holiday_dates_with_category
        from .utils import compute_term_attendance_stats

        # Clears rather than leaves stale - matches the bulk generation
        # path's else-branch (_calculate_term_reports), so a student whose
        # attendance data has since become uncomputable (e.g. their
        # records were deleted, or they no longer have a current class)
        # doesn't keep showing old present/absent/percentage figures.
        def _clear_attendance():
            self.days_present = None
            self.days_absent = None
            self.days_excused = None
            self.times_late = None
            self.total_school_days = None
            self.holiday_breakdown = None
            self.attendance_percentage = None

        # Get student's current class
        if not hasattr(self.student, 'current_class') or not self.student.current_class:
            _clear_attendance()
            return

        current_class = self.student.current_class

        # Don't count days beyond today for a term that's still in progress.
        period_end = min(self.term.end_date, timezone.localdate())
        if period_end < self.term.start_date:
            _clear_attendance()
            return

        valid_days = get_valid_school_days(self.term.start_date, period_end, term=self.term)
        if not valid_days:
            _clear_attendance()
            return

        holiday_dates = get_holiday_dates_with_category(self.term.start_date, period_end, term=self.term)
        stats = compute_term_attendance_stats(current_class, valid_days, [self.student_id], holiday_dates)
        att = stats.get(self.student_id)
        if not att or att['total_school_days'] == 0:
            _clear_attendance()
            return

        self.days_present = att['days_present']
        self.days_absent = att['days_absent']
        self.days_excused = att['days_excused']
        self.times_late = att['times_late']
        self.total_school_days = att['total_school_days']
        self.holiday_breakdown = att['holiday_breakdown']
        self.attendance_percentage = round(
            (Decimal(str(self.days_present)) / Decimal(str(self.total_school_days))) * 100,
            2
        )

    def check_promotion(self, grading_system, core_grades=None):
        """
        Check promotion eligibility and store result.
        Returns tuple of (is_eligible, reasons).

        Args:
            grading_system: GradingSystem instance
            core_grades: Optional prefetched core SubjectTermGrades to avoid N+1
        """
        is_eligible, reasons = grading_system.check_promotion_eligibility(
            self, core_grades=core_grades
        )
        self.promotion_remarks = '; '.join(reasons) if reasons else 'Meets all requirements'
        return is_eligible, reasons

    def get_grade_summary(self):
        """
        Get a summary of grades by grade label for display.
        Returns dict like {'A1': 2, 'B2': 3, 'C4': 1, ...}
        """
        from collections import Counter
        subject_grades = SubjectTermGrade.objects.filter(
            student=self.student,
            term=self.term
        ).exclude(grade='')

        return dict(Counter(sg.grade for sg in subject_grades))

    class Meta:
        db_table = 'term_report'
        ordering = ['term', 'position']
        verbose_name = 'Term Report'
        verbose_name_plural = 'Term Reports'
        unique_together = ['student', 'term']
        indexes = [
            models.Index(fields=['term', 'average']),
            models.Index(fields=['term', 'aggregate']),
            models.Index(fields=['term', 'position']),  # For ranking queries
            models.Index(fields=['student', 'term']),  # For student report lookups
        ]


class RemarkTemplate(models.Model):
    """Pre-defined remark templates for teachers."""

    PERFORMANCE_CATEGORY = [
        ('EXCELLENT', 'Excellent (80%+)'),
        ('GOOD', 'Good (60-79%)'),
        ('AVERAGE', 'Average (50-59%)'),
        ('NEEDS_IMPROVEMENT', 'Needs Improvement (<50%)'),
        ('GENERAL', 'General'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    category = models.CharField(
        max_length=20,
        choices=PERFORMANCE_CATEGORY,
        default='GENERAL',
        help_text='Performance category this remark applies to'
    )
    content = models.TextField(
        help_text='Remark text. Use {student_name}, {average}, {position} as placeholders'
    )
    is_active = models.BooleanField(default=True)
    order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.get_category_display()}: {self.content[:50]}..."

    def render(self, context, escape_html=True):
        """
        Render template with context variables.

        Args:
            context: Dictionary of placeholder values
            escape_html: If True, escape HTML in values to prevent XSS (default: True)

        Returns:
            str: Rendered message with placeholders replaced
        """
        message = self.content
        for key, value in context.items():
            safe_value = html_escape(str(value)) if escape_html else str(value)
            message = message.replace(f'{{{key}}}', safe_value)
        return message

    class Meta:
        db_table = 'remark_template'
        ordering = ['category', 'order']
        verbose_name = 'Remark Template'
        verbose_name_plural = 'Remark Templates'
        indexes = [
            models.Index(fields=['is_active', 'category']),  # For filtering active templates
        ]


class ReportDistributionLog(models.Model):
    """Track report distribution to guardians via email and SMS."""

    DISTRIBUTION_TYPE = [
        ('EMAIL', 'Email with PDF'),
        ('SMS', 'SMS Summary'),
        ('BOTH', 'Email and SMS'),
    ]

    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('SENT', 'Sent'),
        ('FAILED', 'Failed'),
        ('DELIVERED', 'Delivered'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    term_report = models.ForeignKey(
        TermReport,
        on_delete=models.CASCADE,
        related_name='distribution_logs'
    )
    distribution_type = models.CharField(
        max_length=10,
        choices=DISTRIBUTION_TYPE
    )

    # Email tracking
    email_status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default='PENDING'
    )
    email_sent_to = models.EmailField(blank=True)
    email_sent_at = models.DateTimeField(null=True, blank=True)
    email_error = models.TextField(blank=True)

    # SMS tracking
    sms_status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default='PENDING'
    )
    sms_sent_to = models.CharField(max_length=20, blank=True)
    sms_sent_at = models.DateTimeField(null=True, blank=True)
    sms_error = models.TextField(blank=True)
    sms_message = models.ForeignKey(
        'communications.SMSMessage',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='report_distributions'
    )

    # Who sent it
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='report_distributions'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.term_report.student} - {self.get_distribution_type_display()} ({self.get_email_status_display()})"

    @property
    def is_successful(self):
        """Check if distribution was successful."""
        if self.distribution_type == 'EMAIL':
            return self.email_status in ['SENT', 'DELIVERED']
        elif self.distribution_type == 'SMS':
            return self.sms_status in ['SENT', 'DELIVERED']
        else:  # BOTH
            return (
                self.email_status in ['SENT', 'DELIVERED'] and
                self.sms_status in ['SENT', 'DELIVERED']
            )

    class Meta:
        db_table = 'report_distribution_log'
        ordering = ['-created_at']
        verbose_name = 'Report Distribution Log'
        verbose_name_plural = 'Report Distribution Logs'
        indexes = [
            models.Index(fields=['term_report', '-created_at']),
            models.Index(fields=['email_status']),
            models.Index(fields=['sms_status']),
        ]


class ClassTermCalculation(models.Model):
    """
    When a class's scores for a term last changed, and when its grades were
    last calculated - so report cards that are out of date say so (see
    gradebook.staleness). Saving a score updates that subject's total at
    once, but averages and positions only on "Calculate".
    """
    class_assigned = models.ForeignKey('academics.Class', on_delete=models.CASCADE, related_name='+')
    term = models.ForeignKey(Term, on_delete=models.CASCADE, related_name='+')
    changed_at = models.DateTimeField(null=True, blank=True)
    calculated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'class_term_calculation'
        constraints = [
            models.UniqueConstraint(fields=['class_assigned', 'term'], name='unique_class_term_calculation'),
        ]

    @property
    def is_stale(self):
        """Changed since the last calculation (or never calculated)."""
        return bool(self.changed_at) and (self.calculated_at is None or self.changed_at > self.calculated_at)
