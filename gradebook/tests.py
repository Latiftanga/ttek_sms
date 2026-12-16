import json
from decimal import Decimal
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.urls import reverse
from django.db import models
from core.testing import SchoolTestCase
from django_tenants.test.client import TenantClient

from io import StringIO

from django.core.management import call_command

from .models import (
    ClassTermCalculation,
    GradingSystem, GradeScale, AssessmentCategory,
    Assignment, Score, SubjectTermGrade, TermReport, RemarkTemplate
)
from .forms import GradeScaleForm, ScoreForm
from .utils import (
    compute_term_attendance_stats, calculate_category_scores,
    compute_report_category_scores, compute_report_category_scores_bulk,
)
from academics.models import (
    Subject, Class, Programme, ClassSubject, StudentSubjectEnrollment,
    AttendanceSession, AttendanceRecord, Period, TimetableEntry,
)
from core.models import AcademicYear, Term, SchoolHoliday, HolidayCategory
from students.models import Student, Guardian, Enrollment


User = get_user_model()


class GradebookTenantTestCase(SchoolTestCase):
    """Base test case for gradebook tests with tenant support."""

    @classmethod
    def setup_tenant(cls, tenant):
        """Called when tenant is created."""
        tenant.name = 'Test School'
        tenant.short_name = 'TEST'

    def setUp(self):
        """Set up test client."""
        super().setUp()
        self.client = TenantClient(self.tenant)

    def _a_class(self):
        """A class for tests whose class doesn't matter (each test belongs to one)."""
        if not hasattr(self, '_fixture_class'):
            self._fixture_class = Class.objects.create(
                level_type='basic', level_number=9, section='Z', is_active=True,
            )
        return self._fixture_class


class GradingSystemModelTest(GradebookTenantTestCase):
    """Tests for GradingSystem model."""

    def setUp(self):
        super().setUp()
        self.grading_system = GradingSystem.objects.create(
            name='WASSCE',
            level='SHS',
            pass_mark=Decimal('40.00'),
            credit_mark=Decimal('50.00'),
            aggregate_subjects_count=6,
            min_subjects_to_pass=6,
            min_average_for_promotion=Decimal('45.00'),
            require_core_pass=True
        )

    def test_grading_system_creation(self):
        """Test GradingSystem can be created."""
        self.assertEqual(self.grading_system.name, 'WASSCE')
        self.assertEqual(self.grading_system.level, 'SHS')
        self.assertTrue(self.grading_system.is_active)

    def test_is_passing_score(self):
        """Test pass mark check."""
        self.assertTrue(self.grading_system.is_passing_score(50))
        self.assertTrue(self.grading_system.is_passing_score(40))
        self.assertFalse(self.grading_system.is_passing_score(39))
        self.assertFalse(self.grading_system.is_passing_score(None))

    def test_is_credit_score(self):
        """Test credit mark check."""
        self.assertTrue(self.grading_system.is_credit_score(60))
        self.assertTrue(self.grading_system.is_credit_score(50))
        self.assertFalse(self.grading_system.is_credit_score(49))

    def test_str_representation(self):
        """Test string representation."""
        self.assertEqual(str(self.grading_system), 'WASSCE (Senior High School)')


class GradeScaleModelTest(GradebookTenantTestCase):
    """Tests for GradeScale model."""

    def setUp(self):
        super().setUp()
        self.grading_system = GradingSystem.objects.create(
            name='WASSCE',
            level='SHS'
        )
        self.grade_a1 = GradeScale.objects.create(
            grading_system=self.grading_system,
            grade_label='A1',
            min_percentage=Decimal('80.00'),
            max_percentage=Decimal('100.00'),
            aggregate_points=1,
            interpretation='Excellent',
            is_pass=True,
            is_credit=True,
            order=1
        )
        self.grade_f9 = GradeScale.objects.create(
            grading_system=self.grading_system,
            grade_label='F9',
            min_percentage=Decimal('0.00'),
            max_percentage=Decimal('39.99'),
            aggregate_points=9,
            interpretation='Fail',
            is_pass=False,
            is_credit=False,
            order=9
        )

    def test_grade_scale_creation(self):
        """Test GradeScale can be created."""
        self.assertEqual(self.grade_a1.grade_label, 'A1')
        self.assertEqual(self.grade_a1.aggregate_points, 1)

    def test_get_grade_for_score(self):
        """Test looking up grade for a score."""
        grade = self.grading_system.get_grade_for_score(85)
        self.assertEqual(grade.grade_label, 'A1')

        grade = self.grading_system.get_grade_for_score(30)
        self.assertEqual(grade.grade_label, 'F9')

    def test_str_representation(self):
        """Test string representation."""
        self.assertIn('A1', str(self.grade_a1))
        self.assertIn('80', str(self.grade_a1))


class AssessmentCategoryModelTest(GradebookTenantTestCase):
    """Tests for AssessmentCategory model."""

    def setUp(self):
        super().setUp()
        self.class_score = AssessmentCategory.objects.create(
            name='Class Score',
            short_name='CA',
            percentage=30,
            order=1
        )
        self.exam = AssessmentCategory.objects.create(
            name='Examination',
            short_name='EXAM',
            percentage=70,
            order=2
        )

    def test_category_creation(self):
        """Test AssessmentCategory can be created."""
        self.assertEqual(self.class_score.name, 'Class Score')
        self.assertEqual(self.class_score.percentage, 30)

    def test_total_percentage(self):
        """Test total percentage equals 100."""
        total = AssessmentCategory.objects.filter(is_active=True).aggregate(
            total=models.Sum('percentage')
        )['total']
        self.assertEqual(total, 100)

    def test_str_representation(self):
        """Test string representation."""
        self.assertEqual(str(self.class_score), 'Class Score (30%)')


class GradeScaleFormTest(GradebookTenantTestCase):
    """Tests for GradeScaleForm."""

    def setUp(self):
        super().setUp()
        self.grading_system = GradingSystem.objects.create(
            name='WASSCE',
            level='SHS'
        )

    def test_valid_form(self):
        """Test form with valid data."""
        form = GradeScaleForm(
            data={
                'grade_label': 'A1',
                'min_percentage': 80,
                'max_percentage': 100,
                'aggregate_points': 1,
                'interpretation': 'Excellent',
                'is_pass': True,
                'is_credit': True,
                'order': 1
            },
            grading_system=self.grading_system
        )
        self.assertTrue(form.is_valid())

    def test_min_greater_than_max_invalid(self):
        """Test form rejects min > max."""
        form = GradeScaleForm(
            data={
                'grade_label': 'A1',
                'min_percentage': 100,
                'max_percentage': 80,
                'aggregate_points': 1,
                'interpretation': 'Excellent',
                'is_pass': True,
                'is_credit': True,
                'order': 1
            },
            grading_system=self.grading_system
        )
        self.assertFalse(form.is_valid())
        self.assertIn('Minimum percentage cannot be greater than maximum percentage', str(form.errors))

    def test_percentage_out_of_range_invalid(self):
        """Test form rejects percentages outside 0-100."""
        form = GradeScaleForm(
            data={
                'grade_label': 'A1',
                'min_percentage': -10,
                'max_percentage': 110,
                'aggregate_points': 1,
                'interpretation': 'Excellent',
                'is_pass': True,
                'is_credit': True,
                'order': 1
            },
            grading_system=self.grading_system
        )
        self.assertFalse(form.is_valid())


class ScoreFormTest(GradebookTenantTestCase):
    """Tests for ScoreForm."""

    def test_valid_score(self):
        """Test form with valid score."""
        form = ScoreForm(
            data={
                'student_id': 1,
                'assignment_id': 'a1b2c3d4-e5f6-7890-abcd-ef1234567890',
                'points': Decimal('85.5')
            },
            max_points=Decimal('100')
        )
        self.assertTrue(form.is_valid())

    def test_score_exceeds_max_invalid(self):
        """Test form rejects score > max points."""
        form = ScoreForm(
            data={
                'student_id': 1,
                'assignment_id': 'a1b2c3d4-e5f6-7890-abcd-ef1234567890',
                'points': Decimal('105')
            },
            max_points=Decimal('100')
        )
        self.assertFalse(form.is_valid())

    def test_negative_score_invalid(self):
        """Test form rejects negative score."""
        form = ScoreForm(
            data={
                'student_id': 1,
                'assignment_id': 'a1b2c3d4-e5f6-7890-abcd-ef1234567890',
                'points': Decimal('-5')
            },
            max_points=Decimal('100')
        )
        self.assertFalse(form.is_valid())

    def test_decimal_score_valid(self):
        """Test form accepts decimal scores."""
        form = ScoreForm(
            data={
                'student_id': 1,
                'assignment_id': 'a1b2c3d4-e5f6-7890-abcd-ef1234567890',
                'points': Decimal('87.75')
            },
            max_points=Decimal('100')
        )
        self.assertTrue(form.is_valid())


class GradeCalculationTest(GradebookTenantTestCase):
    """Tests for grade calculation logic."""

    def setUp(self):
        super().setUp()
        # Create grading system with full scale
        self.grading_system = GradingSystem.objects.create(
            name='WASSCE',
            level='SHS',
            pass_mark=Decimal('40.00'),
            credit_mark=Decimal('50.00')
        )

        # Create grade scales
        scales = [
            ('A1', 80, 100, 1, 'Excellent', True, True),
            ('B2', 70, 79, 2, 'Very Good', True, True),
            ('B3', 65, 69, 3, 'Good', True, True),
            ('C4', 60, 64, 4, 'Credit', True, True),
            ('C5', 55, 59, 5, 'Credit', True, True),
            ('C6', 50, 54, 6, 'Credit', True, True),
            ('D7', 45, 49, 7, 'Pass', True, False),
            ('E8', 40, 44, 8, 'Pass', True, False),
            ('F9', 0, 39, 9, 'Fail', False, False),
        ]

        for i, (label, min_pct, max_pct, points, interp, is_pass, is_credit) in enumerate(scales):
            GradeScale.objects.create(
                grading_system=self.grading_system,
                grade_label=label,
                min_percentage=Decimal(str(min_pct)),
                max_percentage=Decimal(str(max_pct)),
                aggregate_points=points,
                interpretation=interp,
                is_pass=is_pass,
                is_credit=is_credit,
                order=i + 1
            )

    def test_grade_lookup_a1(self):
        """Test grade lookup for A1."""
        grade = self.grading_system.get_grade_for_score(85)
        self.assertEqual(grade.grade_label, 'A1')
        self.assertEqual(grade.aggregate_points, 1)

    def test_grade_lookup_c6(self):
        """Test grade lookup for C6 (credit boundary)."""
        grade = self.grading_system.get_grade_for_score(50)
        self.assertEqual(grade.grade_label, 'C6')
        self.assertTrue(grade.is_credit)

    def test_grade_lookup_d7(self):
        """Test grade lookup for D7 (pass but no credit)."""
        grade = self.grading_system.get_grade_for_score(47)
        self.assertEqual(grade.grade_label, 'D7')
        self.assertTrue(grade.is_pass)
        self.assertFalse(grade.is_credit)

    def test_grade_lookup_f9(self):
        """Test grade lookup for F9 (fail)."""
        grade = self.grading_system.get_grade_for_score(30)
        self.assertEqual(grade.grade_label, 'F9')
        self.assertFalse(grade.is_pass)


class AggregateCalculationTest(GradebookTenantTestCase):
    """Tests for WASSCE aggregate calculation."""

    def setUp(self):
        super().setUp()
        self.grading_system = GradingSystem.objects.create(
            name='WASSCE',
            level='SHS',
            aggregate_subjects_count=6
        )

        # Create grade scales
        for i, (label, points) in enumerate([
            ('A1', 1), ('B2', 2), ('B3', 3), ('C4', 4),
            ('C5', 5), ('C6', 6), ('D7', 7), ('E8', 8), ('F9', 9)
        ]):
            GradeScale.objects.create(
                grading_system=self.grading_system,
                grade_label=label,
                min_percentage=Decimal('0'),
                max_percentage=Decimal('100'),
                aggregate_points=points,
                order=i + 1
            )

    def test_best_aggregate_perfect(self):
        """Test best possible aggregate (6 A1s = 6)."""
        # This would require actual SubjectTermGrade objects
        # For now, test the grading system configuration
        self.assertEqual(self.grading_system.aggregate_subjects_count, 6)

    def test_aggregate_subjects_count(self):
        """Test aggregate uses correct number of subjects."""
        self.assertEqual(self.grading_system.aggregate_subjects_count, 6)


# ============ Report Cards Status Filter Tests ============


class ReportCardsStatusFilterTestCase(GradebookTenantTestCase):
    """Base test case for report cards status filter tests."""

    def setUp(self):
        """Set up test data."""
        super().setUp()

        # Create admin user
        self.admin_user = User.objects.create_user(
            email='admin@school.com',
            password='testpass123',
            is_school_admin=True
        )

        # Create teacher user (non-admin)
        self.teacher_user = User.objects.create_user(
            email='teacher@school.com',
            password='testpass123',
            is_teacher=True
        )

        # Create programme and class
        self.programme = Programme.objects.create(
            name='General Arts',
            code='ART'
        )
        self.test_class = Class.objects.create(
            level_type=Class.LevelType.SHS,
            level_number=3,
            section='A',
            name='SHS 3A',
            programme=self.programme,
            is_active=True
        )

        # Create another class
        self.test_class_2 = Class.objects.create(
            level_type=Class.LevelType.SHS,
            level_number=2,
            section='A',
            name='SHS 2A',
            programme=self.programme,
            is_active=True
        )

        # Create academic year and term
        self.academic_year = AcademicYear.objects.create(
            name='2024/2025',
            start_date=date(2024, 9, 1),
            end_date=date(2025, 7, 31),
            is_current=True
        )
        self.term = Term.objects.create(
            academic_year=self.academic_year,
            name='First Term',
            term_number=1,
            start_date=date(2024, 9, 1),
            end_date=date(2024, 12, 20),
            is_current=True
        )

        # Create a guardian
        self.guardian = Guardian.objects.create(
            full_name='John Parent',
            phone_number='233241234567'
        )

        # Create active students
        self.active_student_1 = Student.objects.create(
            first_name='Active',
            last_name='Student One',
            admission_number='ACT-001',
            date_of_birth=date(2008, 5, 15),
            gender='M',
            admission_date=date(2024, 9, 1),
            current_class=self.test_class,
            status=Student.Status.ACTIVE
        )
        self.active_student_1.add_guardian(self.guardian, Guardian.Relationship.GUARDIAN, is_primary=True)

        self.active_student_2 = Student.objects.create(
            first_name='Active',
            last_name='Student Two',
            admission_number='ACT-002',
            date_of_birth=date(2008, 6, 20),
            gender='F',
            admission_date=date(2024, 9, 1),
            current_class=self.test_class,
            status=Student.Status.ACTIVE
        )
        self.active_student_2.add_guardian(self.guardian, Guardian.Relationship.GUARDIAN, is_primary=True)

        # Create graduated student (was in test_class)
        self.graduated_student = Student.objects.create(
            first_name='Graduated',
            last_name='Student',
            admission_number='GRAD-001',
            date_of_birth=date(2006, 3, 10),
            gender='M',
            admission_date=date(2021, 9, 1),
            current_class=None,  # Graduated students have no current class
            status=Student.Status.GRADUATED
        )
        self.graduated_student.add_guardian(self.guardian, Guardian.Relationship.GUARDIAN, is_primary=True)

        # Create withdrawn student (was in test_class)
        self.withdrawn_student = Student.objects.create(
            first_name='Withdrawn',
            last_name='Student',
            admission_number='WITH-001',
            date_of_birth=date(2007, 8, 5),
            gender='F',
            admission_date=date(2022, 9, 1),
            current_class=None,
            status=Student.Status.WITHDRAWN
        )
        self.withdrawn_student.add_guardian(self.guardian, Guardian.Relationship.GUARDIAN, is_primary=True)

        # Create enrollments for active students
        Enrollment.objects.create(
            student=self.active_student_1,
            academic_year=self.academic_year,
            class_assigned=self.test_class,
            status=Enrollment.Status.ACTIVE
        )
        Enrollment.objects.create(
            student=self.active_student_2,
            academic_year=self.academic_year,
            class_assigned=self.test_class,
            status=Enrollment.Status.ACTIVE
        )

        # In the class since the year began (records made without a date
        # start today, which is after this test year).
        Enrollment.objects.filter(academic_year=self.academic_year).update(
            entry_date=self.academic_year.start_date,
        )

        # The graduated and withdrawn students were in test_class in an
        # earlier year, so they aren't on this term's class list.
        earlier_year = AcademicYear.objects.create(
            name='2023/2024', start_date=date(2023, 9, 1), end_date=date(2024, 7, 31),
        )

        # Create enrollment history for graduated student (was in test_class)
        Enrollment.objects.create(
            student=self.graduated_student,
            academic_year=earlier_year,
            class_assigned=self.test_class,
            status=Enrollment.Status.GRADUATED
        )

        # Create enrollment history for withdrawn student (was in test_class)
        Enrollment.objects.create(
            student=self.withdrawn_student,
            academic_year=earlier_year,
            class_assigned=self.test_class,
            status=Enrollment.Status.WITHDRAWN
        )


class ReportCardsViewTests(ReportCardsStatusFilterTestCase):
    """Tests for report_cards view basic functionality."""

    def test_report_cards_requires_login(self):
        """Test that report cards page requires authentication."""
        response = self.client.get(reverse('gradebook:reports'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('login', response.url)

    def test_report_cards_loads_for_admin(self):
        """Test that report cards page loads for admin."""
        self.client.login(email='admin@school.com', password='testpass123')
        response = self.client.get(reverse('gradebook:reports'))
        self.assertEqual(response.status_code, 200)

    def test_admin_sees_status_filter(self):
        """Test that admin sees the status filter dropdown."""
        self.client.login(email='admin@school.com', password='testpass123')
        # Need to select a class to see the full form with status filter
        response = self.client.get(
            reverse('gradebook:reports'),
            {'class': self.test_class.pk}
        )
        self.assertContains(response, 'Student Status')


class ReportCardsStatusFilterTests(ReportCardsStatusFilterTestCase):
    """Tests for status filter functionality."""

    def test_default_status_is_active(self):
        """Test that default status filter is 'active'."""
        self.client.login(email='admin@school.com', password='testpass123')
        response = self.client.get(
            reverse('gradebook:reports'),
            {'class': self.test_class.pk}
        )
        self.assertEqual(response.status_code, 200)
        # Should show active students only (template shows "Last, First" format)
        self.assertContains(response, 'Student One, Active')
        self.assertContains(response, 'Student Two, Active')
        # Should not show graduated/withdrawn students
        self.assertNotContains(response, 'Student, Graduated')
        self.assertNotContains(response, 'Student, Withdrawn')

    def test_filter_by_active_status(self):
        """Test filtering by active status explicitly."""
        self.client.login(email='admin@school.com', password='testpass123')
        response = self.client.get(
            reverse('gradebook:reports'),
            {'class': self.test_class.pk, 'status': 'active'}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Student One, Active')
        self.assertContains(response, 'Student Two, Active')
        self.assertNotContains(response, 'Student, Graduated')

    def test_filter_by_graduated_status(self):
        """Test filtering by graduated status shows graduated students."""
        self.client.login(email='admin@school.com', password='testpass123')
        response = self.client.get(
            reverse('gradebook:reports'),
            {'class': self.test_class.pk, 'status': 'graduated'}
        )
        self.assertEqual(response.status_code, 200)
        # Should show graduated student who was enrolled in this class
        self.assertContains(response, 'Student, Graduated')
        # Should not show active or withdrawn students
        self.assertNotContains(response, 'Student One, Active')
        self.assertNotContains(response, 'Student, Withdrawn')

    def test_filter_by_withdrawn_status(self):
        """Test filtering by withdrawn status shows withdrawn students."""
        self.client.login(email='admin@school.com', password='testpass123')
        response = self.client.get(
            reverse('gradebook:reports'),
            {'class': self.test_class.pk, 'status': 'withdrawn'}
        )
        self.assertEqual(response.status_code, 200)
        # Should show withdrawn student who was enrolled in this class
        self.assertContains(response, 'Student, Withdrawn')
        # Should not show active or graduated students
        self.assertNotContains(response, 'Student One, Active')
        self.assertNotContains(response, 'Student, Graduated')

    def test_non_active_filter_uses_enrollment_history(self):
        """Test that non-active status filter uses enrollment history."""
        self.client.login(email='admin@school.com', password='testpass123')

        # Graduated student was enrolled in test_class, not test_class_2
        response = self.client.get(
            reverse('gradebook:reports'),
            {'class': self.test_class_2.pk, 'status': 'graduated'}
        )
        self.assertEqual(response.status_code, 200)
        # Should not show graduated student (was not in test_class_2)
        self.assertNotContains(response, 'Student, Graduated')

    def test_empty_result_for_status_without_students(self):
        """Test empty result when no students match the status filter."""
        self.client.login(email='admin@school.com', password='testpass123')
        response = self.client.get(
            reverse('gradebook:reports'),
            {'class': self.test_class.pk, 'status': 'suspended'}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'No suspended students found for this class')

    def test_info_alert_shown_for_non_active_status(self):
        """Test info alert is shown when filtering by non-active status."""
        self.client.login(email='admin@school.com', password='testpass123')
        response = self.client.get(
            reverse('gradebook:reports'),
            {'class': self.test_class.pk, 'status': 'graduated'}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Viewing')
        self.assertContains(response, 'Graduated')
        self.assertContains(response, 'students who were enrolled in')

    def test_action_buttons_hidden_for_non_active_status(self):
        """Test action buttons are hidden for non-active status."""
        self.client.login(email='admin@school.com', password='testpass123')

        # For active status, should see action buttons
        # Note: Button text uses responsive spans, so we check for the visible text
        response = self.client.get(
            reverse('gradebook:reports'),
            {'class': self.test_class.pk, 'status': 'active'}
        )
        self.assertContains(response, 'Remarks')  # Part of "Enter Remarks" button
        self.assertContains(response, 'remarks/bulk')  # URL for remarks button
        self.assertContains(response, 'distribute')  # URL for distribute button

        # For graduated status, should not see action buttons
        response = self.client.get(
            reverse('gradebook:reports'),
            {'class': self.test_class.pk, 'status': 'graduated'}
        )
        self.assertNotContains(response, 'remarks/bulk')  # URL for remarks button
        self.assertNotContains(response, 'reports/distribute')  # URL for distribute button

    def test_student_count_badge_correct(self):
        """Test that student count badge shows correct count."""
        self.client.login(email='admin@school.com', password='testpass123')

        # Active status: 2 students
        response = self.client.get(
            reverse('gradebook:reports'),
            {'class': self.test_class.pk, 'status': 'active'}
        )
        self.assertContains(response, '2 students')

        # Graduated status: 1 student
        response = self.client.get(
            reverse('gradebook:reports'),
            {'class': self.test_class.pk, 'status': 'graduated'}
        )
        self.assertContains(response, '1 students')

    def test_transcript_link_available_for_all_statuses(self):
        """Test transcript link is available for students of all statuses."""
        self.client.login(email='admin@school.com', password='testpass123')

        # Check transcript link for graduated student
        response = self.client.get(
            reverse('gradebook:reports'),
            {'class': self.test_class.pk, 'status': 'graduated'}
        )
        self.assertContains(response, f"transcript/{self.graduated_student.pk}")


class SubjectTermGradeCalculationTest(GradebookTenantTestCase):
    """Tests for the calculate_scores method of the SubjectTermGrade model."""

    def setUp(self):
        super().setUp()
        self.academic_year = AcademicYear.objects.create(name='2024/2025', start_date=date(2024, 9, 1), end_date=date(2025, 7, 31), is_current=True)
        self.term = Term.objects.create(academic_year=self.academic_year, name='First Term', term_number=1, start_date=date(2024, 9, 1), end_date=date(2024, 12, 20), is_current=True)
        self.student = Student.objects.create(first_name='Test', last_name='Student', admission_number='TEST-001', status='active', date_of_birth=date(2010, 1, 1), admission_date=date(2020, 9, 1))
        self.subject = Subject.objects.create(name='Mathematics', short_name='Math')

        # Assessment categories
        self.class_score_cat = AssessmentCategory.objects.create(name='Class Score', short_name='CA', category_type='CLASS_SCORE', percentage=30)
        self.exam_cat = AssessmentCategory.objects.create(name='Examination', short_name='EXAM', category_type='EXAM', percentage=70)

        # Assignments
        self.assignment1 = Assignment.objects.create(class_assigned=self._a_class(), assessment_category=self.class_score_cat, subject=self.subject, term=self.term, name='Quiz 1', points_possible=20, date=date(2024, 9, 15))
        self.assignment2 = Assignment.objects.create(class_assigned=self._a_class(), assessment_category=self.class_score_cat, subject=self.subject, term=self.term, name='Homework 1', points_possible=10, date=date(2024, 10, 1))
        self.exam_assignment = Assignment.objects.create(class_assigned=self._a_class(), assessment_category=self.exam_cat, subject=self.subject, term=self.term, name='Final Exam', points_possible=100, date=date(2024, 12, 10))

        # Scores
        Score.objects.create(student=self.student, assignment=self.assignment1, points=15)  # 15/20 = 75%
        Score.objects.create(student=self.student, assignment=self.assignment2, points=8)    # 8/10 = 80%
        Score.objects.create(student=self.student, assignment=self.exam_assignment, points=85) # 85/100 = 85%

    def test_calculate_scores(self):
        """Test the calculation of class_score, exam_score, and total_score."""
        subject_grade = SubjectTermGrade(student=self.student, subject=self.subject, term=self.term)
        subject_grade.calculate_scores()

        # CA has two assignments worth different max points (20 and 10) - a
        # category's points are pooled (earned/possible) before applying the
        # category weight, not averaged per-assignment, so an assignment
        # worth more points counts for more. Pooled: (15+8)/(20+10) = 23/30
        # = 76.67%, of the 30% category weight = 23.0. (NOT a simple average
        # of 75% and 80% weighted equally, which would give 23.25 - that was
        # the bug: it let a low-max-point assignment count as much as a
        # high-max-point one, and separately dropped an ungraded
        # assignment's weight instead of excluding it from the pool.)
        expected_class_score = Decimal('23.0')

        # Exam has one assignment, so it's worth 70% of the final grade
        # Exam contribution: (85/100) * 70 = 59.5
        expected_exam_score = Decimal('59.5')

        expected_total_score = expected_class_score + expected_exam_score  # 82.5

        self.assertAlmostEqual(subject_grade.class_score, expected_class_score, places=2)
        self.assertAlmostEqual(subject_grade.exam_score, expected_exam_score, places=2)
        self.assertAlmostEqual(subject_grade.total_score, expected_total_score, places=2)


class CategoryScoreFormulasAgreeTests(GradebookTenantTestCase):
    """
    calculate_category_scores() (produces SubjectTermGrade.total_score -
    the number that actually determines ranking, class average, and
    promotion) and compute_report_category_scores() (used for report card
    display) must always agree. They used to use different formulas and
    disagreed whenever a category had an assignment nobody had scored yet -
    a report card's category columns didn't sum to its own printed Total.
    Locks the two together so they can't drift apart again.
    """

    def setUp(self):
        super().setUp()
        self.academic_year = AcademicYear.objects.create(
            name='2024/2025', start_date=date(2024, 9, 1),
            end_date=date(2025, 7, 31), is_current=True,
        )
        self.term = Term.objects.create(
            academic_year=self.academic_year, name='First Term', term_number=1,
            start_date=date(2024, 9, 1), end_date=date(2024, 12, 20), is_current=True,
        )
        self.student = Student.objects.create(
            first_name='Test', last_name='Student', admission_number='CSA-001',
            status='active', date_of_birth=date(2010, 1, 1), admission_date=date(2020, 9, 1),
        )
        self.subject = Subject.objects.create(name='Science', short_name='Sci')
        self.category = AssessmentCategory.objects.create(
            name='Class Score', short_name='CA', category_type='CLASS_SCORE', percentage=30,
        )

    def _scores(self, points_possible_list, scored):
        """
        Create one Assignment per entry in points_possible_list, score the
        ones named in `scored` ({index: points}), and return the ranking
        formula's category score alongside the display formula's, for the
        exact same underlying data.
        """
        assignments = [
            Assignment.objects.create(
                class_assigned=self._a_class(), assessment_category=self.category, subject=self.subject, term=self.term,
                name=f'A{i}', points_possible=pts, date=date(2024, 9, 15),
            )
            for i, pts in enumerate(points_possible_list)
        ]
        for i, points in scored.items():
            Score.objects.create(student=self.student, assignment=assignments[i], points=points)

        categories = [self.category]
        assignments_by_subject_category = {(self.subject.id, self.category.id): assignments}
        scores_lookup = {
            (s.student_id, s.assignment_id): s
            for s in Score.objects.filter(student=self.student, assignment__in=assignments)
        }

        ranking_result = calculate_category_scores(
            student_id=self.student.id, subject_id=self.subject.id,
            categories=categories,
            assignments_by_subject_category=assignments_by_subject_category,
            scores_lookup=scores_lookup,
        )
        entry = ranking_result['category_scores_json'].get(str(self.category.pk))
        ranking_score = entry['score'] if entry else None

        display_map = compute_report_category_scores(self.student, self.term, categories)
        display_score = display_map.get(self.subject.id, {}).get(self.category.pk)

        return ranking_score, display_score

    def test_fully_graded_category_agrees(self):
        """Assignments with different max points, all graded - points are
        pooled (earned/possible) before applying the category weight, not
        averaged per-assignment."""
        ranking, display = self._scores([20, 10], {0: 15, 1: 8})
        self.assertAlmostEqual(ranking, 23.0, places=2)
        self.assertAlmostEqual(ranking, display, places=2)

    def test_partially_graded_category_agrees(self):
        """The exact scenario that exposed the original bug: 2 of 3
        assignments graded, both at 100% - the ungraded 3rd assignment is
        excluded from the pool entirely (not treated as a zero), so the
        category is prorated up to the full 30% weight rather than
        docked for work that simply hasn't been marked yet."""
        ranking, display = self._scores([10, 10, 10], {0: 10, 1: 10})
        self.assertAlmostEqual(ranking, 30.0, places=2)
        self.assertAlmostEqual(ranking, display, places=2)

    def test_nothing_graded_yet(self):
        """Nothing scored: neither has a figure - the subject has no total
        (not a fake 0%) until something is marked."""
        ranking, display = self._scores([10, 10], {})
        self.assertIsNone(ranking)
        self.assertIsNone(display)


class ComputeReportCategoryScoresBulkTests(GradebookTenantTestCase):
    """
    compute_report_category_scores_bulk() computes report-card category
    scores for a whole class in one query, instead of bulk PDF export
    calling the single-student compute_report_category_scores() once per
    student. Must produce identical results to calling the single-student
    version for each student individually - this is what generate_report_pdf
    relies on when it's handed a pre-fetched shared_context.
    """

    def setUp(self):
        super().setUp()
        self.academic_year = AcademicYear.objects.create(
            name='2024/2025', start_date=date(2024, 9, 1),
            end_date=date(2025, 7, 31), is_current=True,
        )
        self.term = Term.objects.create(
            academic_year=self.academic_year, name='First Term', term_number=1,
            start_date=date(2024, 9, 1), end_date=date(2024, 12, 20), is_current=True,
        )
        self.subject = Subject.objects.create(name='Science', short_name='Sci')
        self.category = AssessmentCategory.objects.create(
            name='Class Score', short_name='CA', category_type='CLASS_SCORE', percentage=30,
        )
        self.a1 = Assignment.objects.create(
            class_assigned=self._a_class(), assessment_category=self.category, subject=self.subject, term=self.term,
            name='A1', points_possible=10, date=date(2024, 9, 15),
        )
        self.a2 = Assignment.objects.create(
            class_assigned=self._a_class(), assessment_category=self.category, subject=self.subject, term=self.term,
            name='A2', points_possible=10, date=date(2024, 9, 20),
        )

        self.student_full = Student.objects.create(
            first_name='Full', last_name='Marks', admission_number='BULK-001',
            status='active', date_of_birth=date(2010, 1, 1), admission_date=date(2020, 9, 1),
        )
        self.student_partial = Student.objects.create(
            first_name='Partial', last_name='Marks', admission_number='BULK-002',
            status='active', date_of_birth=date(2010, 1, 1), admission_date=date(2020, 9, 1),
        )
        self.student_none = Student.objects.create(
            first_name='No', last_name='Scores', admission_number='BULK-003',
            status='active', date_of_birth=date(2010, 1, 1), admission_date=date(2020, 9, 1),
        )

        Score.objects.create(student=self.student_full, assignment=self.a1, points=10)
        Score.objects.create(student=self.student_full, assignment=self.a2, points=10)
        Score.objects.create(student=self.student_partial, assignment=self.a1, points=5)
        # student_none has no Score rows at all; student_partial's a2 also ungraded

    def test_bulk_matches_per_student_calls(self):
        categories = [self.category]
        students = [self.student_full, self.student_partial, self.student_none]

        bulk_result = compute_report_category_scores_bulk(students, self.term, categories)

        for student in students:
            single_result = compute_report_category_scores(student, self.term, categories)
            self.assertEqual(
                bulk_result.get(student.id, {}), single_result,
                f"bulk result for {student} didn't match the single-student call",
            )

        # Sanity-check the actual numbers, not just that they agree with
        # each other (agreeing on a shared bug would still pass otherwise).
        self.assertEqual(bulk_result[self.student_full.id][self.subject.id][self.category.pk], 30.0)
        self.assertEqual(bulk_result[self.student_partial.id][self.subject.id][self.category.pk], 15.0)
        self.assertEqual(bulk_result[self.student_none.id], {})


# ============ cleanup_unenrolled_grades command ============


class CleanupUnenrolledGradesCommandTests(GradebookTenantTestCase):
    """The command should delete SubjectTermGrade rows for students no longer
    enrolled in a subject, then re-rank class positions — without touching
    grades the student is still enrolled in or classes that don't track
    enrollments."""

    def setUp(self):
        super().setUp()
        self.academic_year = AcademicYear.objects.create(
            name='2024/2025', start_date=date(2024, 9, 1),
            end_date=date(2025, 7, 31), is_current=True,
        )
        self.term = Term.objects.create(
            academic_year=self.academic_year, name='First Term', term_number=1,
            start_date=date(2024, 9, 1), end_date=date(2024, 12, 20), is_current=True,
        )
        self.programme = Programme.objects.create(name='General Arts', code='ART')
        self.klass = Class.objects.create(
            level_type='shs', level_number=3, section='A', name='SHS 3A',
            programme=self.programme, is_active=True,
        )
        self.math = Subject.objects.create(name='Mathematics', short_name='MTH')
        self.english = Subject.objects.create(name='English', short_name='ENG')
        self.cs_math = ClassSubject.objects.create(class_assigned=self.klass, subject=self.math)
        self.cs_english = ClassSubject.objects.create(class_assigned=self.klass, subject=self.english)

        self.s1 = Student.objects.create(
            first_name='Ama', last_name='Test', admission_number='STU-001',
            date_of_birth=date(2008, 1, 1), admission_date=date(2024, 9, 1),
            current_class=self.klass, status=Student.Status.ACTIVE,
        )
        self.s2 = Student.objects.create(
            first_name='Kofi', last_name='Test', admission_number='STU-002',
            date_of_birth=date(2008, 1, 1), admission_date=date(2024, 9, 1),
            current_class=self.klass, status=Student.Status.ACTIVE,
        )

        # s1 was unenrolled from Math (inactive); s2 enrolled in both.
        StudentSubjectEnrollment.objects.create(
            student=self.s1, class_subject=self.cs_math, is_active=False
        )
        StudentSubjectEnrollment.objects.create(
            student=self.s1, class_subject=self.cs_english, is_active=True
        )
        StudentSubjectEnrollment.objects.create(
            student=self.s2, class_subject=self.cs_math, is_active=True
        )
        StudentSubjectEnrollment.objects.create(
            student=self.s2, class_subject=self.cs_english, is_active=True
        )

        # Orphaned Math grade for s1 left behind from before the fix.
        self._grade(self.s1, self.math, 80)
        self._grade(self.s1, self.english, 60)
        self._grade(self.s2, self.math, 50)
        self._grade(self.s2, self.english, 90)

        TermReport.objects.create(student=self.s1, term=self.term, out_of=2)
        TermReport.objects.create(student=self.s2, term=self.term, out_of=2)

    def _grade(self, student, subject, score, term=None):
        return SubjectTermGrade.objects.create(
            student=student, subject=subject, term=term or self.term,
            total_score=Decimal(str(score)), is_passing=score >= 50,
        )

    def test_dry_run_changes_nothing(self):
        out = StringIO()
        call_command('cleanup_unenrolled_grades', stdout=out)
        # Orphaned grade still present after a dry run.
        self.assertTrue(
            SubjectTermGrade.objects.filter(
                student=self.s1, subject=self.math, term=self.term
            ).exists()
        )
        self.assertIn('Dry run', out.getvalue())
        self.assertIn('Mathematics', out.getvalue())

    def test_apply_deletes_orphan_only(self):
        call_command('cleanup_unenrolled_grades', apply=True, stdout=StringIO())
        # s1's Math grade (unenrolled) removed...
        self.assertFalse(
            SubjectTermGrade.objects.filter(
                student=self.s1, subject=self.math, term=self.term
            ).exists()
        )
        # ...but everything the students are still enrolled in remains.
        self.assertTrue(SubjectTermGrade.objects.filter(student=self.s1, subject=self.english).exists())
        self.assertTrue(SubjectTermGrade.objects.filter(student=self.s2, subject=self.math).exists())
        self.assertTrue(SubjectTermGrade.objects.filter(student=self.s2, subject=self.english).exists())

    def test_apply_reranks_positions(self):
        call_command('cleanup_unenrolled_grades', apply=True, stdout=StringIO())
        r1 = TermReport.objects.get(student=self.s1, term=self.term)
        r2 = TermReport.objects.get(student=self.s2, term=self.term)
        # s1 now: English 60 -> avg 60; s2: Math 50 + English 90 -> avg 70
        self.assertEqual(r1.average, Decimal('60.00'))
        self.assertEqual(r2.average, Decimal('70.00'))
        self.assertEqual(r2.position, 1)
        self.assertEqual(r1.position, 2)

    def test_skips_class_without_allocations_or_enrollments(self):
        # A class with no subjects allocated and no enrollment tracking is
        # likely misconfigured — leave its grades alone.
        other = Class.objects.create(
            level_type='basic', level_number=4, section='A', name='B4A', is_active=True,
        )
        s3 = Student.objects.create(
            first_name='Yaa', last_name='Test', admission_number='STU-003',
            date_of_birth=date(2012, 1, 1), admission_date=date(2024, 9, 1),
            current_class=other, status=Student.Status.ACTIVE,
        )
        grade = self._grade(s3, self.math, 70)
        call_command('cleanup_unenrolled_grades', apply=True, stdout=StringIO())
        self.assertTrue(SubjectTermGrade.objects.filter(pk=grade.pk).exists())

    def test_detects_unallocated_subject_without_enrollment(self):
        # A class with subjects allocated but NO enrollment tracking: a grade
        # for a subject that isn't allocated (removed from the class) is still
        # detected and removed, while an allocated subject's grade is kept.
        other = Class.objects.create(
            level_type='basic', level_number=4, section='A', name='B4A', is_active=True,
        )
        ClassSubject.objects.create(class_assigned=other, subject=self.english)
        s3 = Student.objects.create(
            first_name='Yaa', last_name='Test', admission_number='STU-003',
            date_of_birth=date(2012, 1, 1), admission_date=date(2024, 9, 1),
            current_class=other, status=Student.Status.ACTIVE,
        )
        TermReport.objects.create(student=s3, term=self.term, out_of=1)
        kept = self._grade(s3, self.english, 70)   # still allocated
        orphan = self._grade(s3, self.math, 80)    # math not allocated to B4A
        call_command('cleanup_unenrolled_grades', apply=True, stdout=StringIO())
        self.assertTrue(SubjectTermGrade.objects.filter(pk=kept.pk).exists())
        self.assertFalse(SubjectTermGrade.objects.filter(pk=orphan.pk).exists())


class TermAttendanceStatsTests(GradebookTenantTestCase):
    """
    Tests for compute_term_attendance_stats (gradebook.utils) - the shared
    day-resolution helper used both by bulk term-report generation
    (_calculate_term_reports) and TermReport.calculate_attendance().

    Term dates are fixed in the past (Sept 2024) so valid-school-day counts
    are deterministic regardless of when the test suite actually runs.
    """

    def setUp(self):
        super().setUp()
        self.academic_year = AcademicYear.objects.create(
            name='2024/2025', start_date=date(2024, 9, 1),
            end_date=date(2025, 7, 31), is_current=True,
        )
        # Two full Mon-Fri weeks -> 10 valid school days, no holidays.
        self.term = Term.objects.create(
            academic_year=self.academic_year, name='First Term', term_number=1,
            start_date=date(2024, 9, 2), end_date=date(2024, 9, 13), is_current=True,
        )
        self.klass = Class.objects.create(
            level_type='basic', level_number=1, section='A', name='B1A', is_active=True,
        )
        self.student = Student.objects.create(
            first_name='Ama', last_name='Mensah', admission_number='ATT-001',
            date_of_birth=date(2015, 1, 1), admission_date=date(2024, 9, 1),
            current_class=self.klass, status=Student.Status.ACTIVE,
        )

    def _valid_days(self):
        from core.utils import get_valid_school_days
        return get_valid_school_days(
            self.term.start_date, self.term.end_date, term=self.term
        )

    def test_daily_attendance_present_absent_excused(self):
        valid_days = self._valid_days()
        self.assertEqual(len(valid_days), 10)

        for day, status in zip(valid_days[:3], ['P', 'A', 'E']):
            session = AttendanceSession.objects.create(
                class_assigned=self.klass, date=day,
                session_type=AttendanceSession.SessionType.DAILY,
            )
            AttendanceRecord.objects.create(session=session, student=self.student, status=status)

        stats = compute_term_attendance_stats(self.klass, valid_days, [self.student.id])
        att = stats[self.student.id]
        self.assertEqual(att['days_present'], 1)
        self.assertEqual(att['days_absent'], 1)
        self.assertEqual(att['days_excused'], 1)
        self.assertEqual(att['total_school_days'], 10)

    def test_per_lesson_mixed_status_same_day_counts_once_as_present(self):
        """
        A per-lesson class where the student is Present in one lesson and
        Absent in another on the SAME day must resolve to exactly one
        present day and zero absent days - not double-count the same day
        into both tallies (the bug being fixed here).
        """
        self.klass.attendance_type = Class.AttendanceType.PER_LESSON
        self.klass.save(update_fields=['attendance_type'])

        valid_days = self._valid_days()
        day = valid_days[0]

        subject = Subject.objects.create(name='Mathematics', short_name='MTH', code='MTH')
        class_subject = ClassSubject.objects.create(class_assigned=self.klass, subject=subject)
        period1 = Period.objects.create(name='Period 1', start_time='08:00', end_time='08:40', order=1)
        period2 = Period.objects.create(name='Period 2', start_time='08:40', end_time='09:20', order=2)
        entry1 = TimetableEntry.objects.create(
            class_subject=class_subject, period=period1, weekday=day.isoweekday(),
        )
        entry2 = TimetableEntry.objects.create(
            class_subject=class_subject, period=period2, weekday=day.isoweekday(),
        )

        session1 = AttendanceSession.objects.create(
            class_assigned=self.klass, date=day, timetable_entry=entry1,
            session_type=AttendanceSession.SessionType.LESSON,
            period=period1, class_subject=class_subject,
        )
        session2 = AttendanceSession.objects.create(
            class_assigned=self.klass, date=day, timetable_entry=entry2,
            session_type=AttendanceSession.SessionType.LESSON,
            period=period2, class_subject=class_subject,
        )
        AttendanceRecord.objects.create(session=session1, student=self.student, status='P')
        AttendanceRecord.objects.create(session=session2, student=self.student, status='A')

        stats = compute_term_attendance_stats(self.klass, valid_days, [self.student.id])
        att = stats[self.student.id]
        self.assertEqual(att['days_present'], 1)
        self.assertEqual(att['days_absent'], 0)

    def test_per_lesson_late_in_two_periods_same_day_counts_once(self):
        """
        A per-lesson class where the student is marked Late in two
        different lessons on the SAME day must count as exactly one late
        day, not two - times_late should be deduplicated per day the same
        way days_present/absent/excused already are.
        """
        self.klass.attendance_type = Class.AttendanceType.PER_LESSON
        self.klass.save(update_fields=['attendance_type'])

        valid_days = self._valid_days()
        day = valid_days[0]

        subject = Subject.objects.create(name='Mathematics', short_name='MTH', code='MTH')
        class_subject = ClassSubject.objects.create(class_assigned=self.klass, subject=subject)
        period1 = Period.objects.create(name='Period 1', start_time='08:00', end_time='08:40', order=1)
        period2 = Period.objects.create(name='Period 2', start_time='08:40', end_time='09:20', order=2)
        entry1 = TimetableEntry.objects.create(
            class_subject=class_subject, period=period1, weekday=day.isoweekday(),
        )
        entry2 = TimetableEntry.objects.create(
            class_subject=class_subject, period=period2, weekday=day.isoweekday(),
        )

        session1 = AttendanceSession.objects.create(
            class_assigned=self.klass, date=day, timetable_entry=entry1,
            session_type=AttendanceSession.SessionType.LESSON,
            period=period1, class_subject=class_subject,
        )
        session2 = AttendanceSession.objects.create(
            class_assigned=self.klass, date=day, timetable_entry=entry2,
            session_type=AttendanceSession.SessionType.LESSON,
            period=period2, class_subject=class_subject,
        )
        AttendanceRecord.objects.create(session=session1, student=self.student, status='L')
        AttendanceRecord.objects.create(session=session2, student=self.student, status='L')

        stats = compute_term_attendance_stats(self.klass, valid_days, [self.student.id])
        att = stats[self.student.id]
        self.assertEqual(att['days_present'], 1)
        self.assertEqual(att['times_late'], 1)

    def test_mid_term_start_shrinks_total_school_days(self):
        """
        A student whose earliest attendance record in this class lands
        partway through the range AND whose admission_date backs up a real
        mid-term transfer (admission after the window started) should have
        total_school_days counted only from that date onward, not the full
        range - otherwise the days before they even joined this class would
        unfairly count against their percentage.
        """
        valid_days = self._valid_days()
        start_index = 3  # 4th valid day
        join_date = valid_days[start_index]

        self.student.admission_date = join_date
        self.student.save(update_fields=['admission_date'])

        session = AttendanceSession.objects.create(
            class_assigned=self.klass, date=join_date,
            session_type=AttendanceSession.SessionType.DAILY,
        )
        AttendanceRecord.objects.create(session=session, student=self.student, status='P')

        stats = compute_term_attendance_stats(self.klass, valid_days, [self.student.id])
        att = stats[self.student.id]
        self.assertEqual(att['total_school_days'], len(valid_days) - start_index)
        self.assertEqual(att['days_present'], 1)

    def test_late_first_record_without_matching_admission_date_does_not_shrink_total_school_days(self):
        """
        The actual bug this guards against: a student enrolled since well
        before the term (admission_date predates it) whose first attendance
        RECORD in this class still lands partway through - e.g. attendance
        tracking itself started late for the whole school, not because this
        student joined late. Without a real transfer to justify it, the
        earliest-record anchor must not apply - total_school_days should be
        the full valid_days range, not shrunk to "days since first tracked".
        """
        valid_days = self._valid_days()
        start_index = 3  # 4th valid day
        first_tracked_date = valid_days[start_index]

        # admission_date already defaults (in setUp) to well before the term.
        session = AttendanceSession.objects.create(
            class_assigned=self.klass, date=first_tracked_date,
            session_type=AttendanceSession.SessionType.DAILY,
        )
        AttendanceRecord.objects.create(session=session, student=self.student, status='P')

        stats = compute_term_attendance_stats(self.klass, valid_days, [self.student.id])
        att = stats[self.student.id]
        self.assertEqual(att['total_school_days'], len(valid_days))
        self.assertEqual(att['days_present'], 1)

    def test_student_with_no_records_is_omitted(self):
        valid_days = self._valid_days()
        stats = compute_term_attendance_stats(self.klass, valid_days, [self.student.id])
        self.assertNotIn(self.student.id, stats)

    def test_wrong_type_session_merges_via_best_status_wins(self):
        """
        A class only ever runs one attendance mode at a time in the UI, but
        attendance_type is a plain mutable field an admin can change after
        sessions already exist (e.g. switching a class from daily to
        per-lesson mid-term) - records aren't filtered by the class's
        CURRENT attendance_type, since doing so would silently erase every
        day recorded under the old mode from every report generated
        afterward (see test_attendance_type_switch_preserves_earlier_history
        below). Instead, a day with sessions of both types resolves through
        the same "best status wins" priority used for same-day per-lesson
        records, regardless of which session_type each one came from - P
        (better) here wins over A even though it comes from a session of a
        different type than the class's current mode, proving this is a
        real merge and not just a filter that happens to agree.
        """
        valid_days = self._valid_days()
        day = valid_days[0]

        daily_session = AttendanceSession.objects.create(
            class_assigned=self.klass, date=day,
            session_type=AttendanceSession.SessionType.DAILY,
        )
        AttendanceRecord.objects.create(session=daily_session, student=self.student, status='A')

        other_type_session = AttendanceSession.objects.create(
            class_assigned=self.klass, date=day,
            session_type=AttendanceSession.SessionType.LESSON,
        )
        AttendanceRecord.objects.create(session=other_type_session, student=self.student, status='P')

        stats = compute_term_attendance_stats(self.klass, valid_days, [self.student.id])
        att = stats[self.student.id]
        self.assertEqual(att['days_present'], 1)
        self.assertEqual(att['days_absent'], 0)

    def test_attendance_type_switch_preserves_earlier_history(self):
        """
        The actual regression this guards against: a class recorded
        attendance under one mode, then got switched to the other mode
        mid-term (a real, supported admin action) - stats generated
        afterward must not lose the earlier days.
        """
        valid_days = self._valid_days()
        daily_day, lesson_day = valid_days[0], valid_days[1]

        daily_session = AttendanceSession.objects.create(
            class_assigned=self.klass, date=daily_day,
            session_type=AttendanceSession.SessionType.DAILY,
        )
        AttendanceRecord.objects.create(session=daily_session, student=self.student, status='P')

        # Admin switches the class to per-lesson attendance after that day.
        self.klass.attendance_type = Class.AttendanceType.PER_LESSON
        self.klass.save(update_fields=['attendance_type'])

        subject = Subject.objects.create(name='Mathematics', short_name='MTH', code='MTH')
        class_subject = ClassSubject.objects.create(class_assigned=self.klass, subject=subject)
        period = Period.objects.create(name='Period 1', start_time='08:00', end_time='08:40', order=1)
        entry = TimetableEntry.objects.create(
            class_subject=class_subject, period=period, weekday=lesson_day.isoweekday(),
        )
        lesson_session = AttendanceSession.objects.create(
            class_assigned=self.klass, date=lesson_day, timetable_entry=entry,
            session_type=AttendanceSession.SessionType.LESSON,
            period=period, class_subject=class_subject,
        )
        AttendanceRecord.objects.create(session=lesson_session, student=self.student, status='P')

        stats = compute_term_attendance_stats(self.klass, valid_days, [self.student.id])
        att = stats[self.student.id]
        # Both the pre-switch DAILY day and the post-switch LESSON day count.
        self.assertEqual(att['days_present'], 2)

    def test_model_method_matches_helper_for_same_student(self):
        """
        TermReport.calculate_attendance() delegates to the same helper - it
        should produce identical numbers to calling the helper directly.
        """
        valid_days = self._valid_days()
        for day, status in zip(valid_days[:4], ['P', 'P', 'A', 'L']):
            session = AttendanceSession.objects.create(
                class_assigned=self.klass, date=day,
                session_type=AttendanceSession.SessionType.DAILY,
            )
            AttendanceRecord.objects.create(session=session, student=self.student, status=status)

        expected = compute_term_attendance_stats(self.klass, valid_days, [self.student.id])[self.student.id]

        report = TermReport.objects.create(student=self.student, term=self.term, out_of=1)
        report.calculate_attendance()

        self.assertEqual(report.days_present, expected['days_present'])
        self.assertEqual(report.days_absent, expected['days_absent'])
        self.assertEqual(report.times_late, expected['times_late'])
        self.assertEqual(report.total_school_days, expected['total_school_days'])
        self.assertEqual(
            report.attendance_percentage,
            round(Decimal(str(expected['days_present'])) / Decimal(str(expected['total_school_days'])) * 100, 2)
        )

    def test_calculate_attendance_clears_stale_data_when_uncomputable(self):
        """
        A TermReport that already has real attendance numbers must have
        them cleared to None (not left stale) if calculate_attendance() is
        re-run and the data is no longer computable - e.g. the student has
        since lost their current_class - matching how the bulk generation
        path (_calculate_term_reports) already clears these fields in the
        equivalent situation.
        """
        valid_days = self._valid_days()
        session = AttendanceSession.objects.create(
            class_assigned=self.klass, date=valid_days[0],
            session_type=AttendanceSession.SessionType.DAILY,
        )
        AttendanceRecord.objects.create(session=session, student=self.student, status='P')

        report = TermReport.objects.create(student=self.student, term=self.term, out_of=1)
        report.calculate_attendance()
        self.assertIsNotNone(report.days_present)
        self.assertIsNotNone(report.total_school_days)

        self.student.current_class = None
        self.student.save(update_fields=['current_class'])

        report.calculate_attendance()
        self.assertIsNone(report.days_present)
        self.assertIsNone(report.days_absent)
        self.assertIsNone(report.days_excused)
        self.assertIsNone(report.times_late)
        self.assertIsNone(report.total_school_days)
        self.assertIsNone(report.holiday_breakdown)
        self.assertIsNone(report.attendance_percentage)

    def test_holiday_breakdown_counted_by_category(self):
        """
        holiday_breakdown tallies excluded days by category over the same
        range used for total_school_days, so total_school_days + sum of
        the breakdown reconstructs the full weekday-pattern range.
        """
        from core.utils import get_holiday_dates_with_category

        # Already seeded by core migrations for every schema - get-or-create.
        public_holiday, _ = HolidayCategory.objects.get_or_create(name='Public Holiday')
        weather, _ = HolidayCategory.objects.get_or_create(name='Weather Closure')
        SchoolHoliday.objects.create(
            name='Founders Day', date=date(2024, 9, 4), category=public_holiday,
        )
        SchoolHoliday.objects.create(
            name='Storm', date=date(2024, 9, 10), category=weather,
        )

        valid_days = self._valid_days()
        self.assertEqual(len(valid_days), 8)  # 10 weekdays minus the 2 holidays

        holiday_dates = get_holiday_dates_with_category(
            self.term.start_date, self.term.end_date, term=self.term
        )

        session = AttendanceSession.objects.create(
            class_assigned=self.klass, date=valid_days[0],
            session_type=AttendanceSession.SessionType.DAILY,
        )
        AttendanceRecord.objects.create(session=session, student=self.student, status='P')

        stats = compute_term_attendance_stats(
            self.klass, valid_days, [self.student.id], holiday_dates
        )
        att = stats[self.student.id]
        self.assertEqual(att['holiday_breakdown'], {'Public Holiday': 1, 'Weather Closure': 1})
        self.assertEqual(att['total_school_days'] + sum(att['holiday_breakdown'].values()), 10)

    def test_holiday_breakdown_respects_mid_term_transfer_window(self):
        """
        A holiday that fell before a genuinely mid-term-transferred
        student's window must not count against them - holiday_breakdown
        is windowed the same way total_school_days already is.
        """
        from core.utils import get_holiday_dates_with_category

        public_holiday, _ = HolidayCategory.objects.get_or_create(name='Public Holiday')
        candidate_days = self._valid_days()  # before adding the holiday
        early_holiday_date = candidate_days[0]
        SchoolHoliday.objects.create(
            name='Early Holiday', date=early_holiday_date, category=public_holiday,
        )

        valid_days = self._valid_days()  # now excludes early_holiday_date
        join_date = valid_days[2]  # a later valid day, after the holiday
        self.student.admission_date = join_date
        self.student.save(update_fields=['admission_date'])

        session = AttendanceSession.objects.create(
            class_assigned=self.klass, date=join_date,
            session_type=AttendanceSession.SessionType.DAILY,
        )
        AttendanceRecord.objects.create(session=session, student=self.student, status='P')

        holiday_dates = get_holiday_dates_with_category(
            self.term.start_date, self.term.end_date, term=self.term
        )
        stats = compute_term_attendance_stats(
            self.klass, valid_days, [self.student.id], holiday_dates
        )
        att = stats[self.student.id]
        self.assertEqual(att['holiday_breakdown'], {})


class AssignmentCreateLimitTests(GradebookTenantTestCase):
    """
    Tests for the assignment_create view's enforcement of
    AssessmentCategory.max_assessments ("single vs multiple assignments
    per category") and default_max_marks pre-fill - previously
    max_assessments was admin-editable but never actually checked when a
    teacher created an assignment.
    """

    def setUp(self):
        super().setUp()
        self.admin_user = User.objects.create_user(
            email='admin@school.com', password='testpass123', is_school_admin=True,
        )
        self.client.login(email='admin@school.com', password='testpass123')

        self.subject = Subject.objects.create(name='Mathematics', short_name='MTH', code='MTH')
        self.academic_year = AcademicYear.objects.create(
            name='2024/2025', start_date=date(2024, 9, 1), end_date=date(2025, 7, 31), is_current=True,
        )
        self.term = Term.objects.create(
            academic_year=self.academic_year, name='First Term', term_number=1,
            start_date=date(2024, 9, 1), end_date=date(2024, 12, 20), is_current=True,
        )
        self.category = AssessmentCategory.objects.create(
            name='Class Score', short_name='CA', percentage=30, max_assessments=1,
        )
        self.klass = self._a_class()
        ClassSubject.objects.create(class_assigned=self.klass, subject=self.subject)

    def _create(self, **overrides):
        data = {
            'class_id': self.klass.pk,
            'subject_id': self.subject.pk,
            'category_id': self.category.pk,
            'date': '2024-09-10',
            'points_possible': '100',
        }
        data.update(overrides)
        return self.client.post(reverse('gradebook:assignment_create'), data)

    def test_first_assignment_in_category_succeeds(self):
        response = self._create()
        self.assertEqual(Assignment.objects.filter(assessment_category=self.category).count(), 1)
        self.assertNotIn(b'already has the maximum', response.content)

    def test_second_assignment_blocked_at_max_assessments_one(self):
        self._create(date='2024-09-10')
        response = self._create(date='2024-09-17')
        self.assertEqual(Assignment.objects.filter(assessment_category=self.category).count(), 1)
        # The refusal comes back as a visible message, not a bare status code.
        self.assertIn('already has the maximum of 1 assessment', response['HX-Trigger'])

    def test_max_assessments_zero_means_unlimited(self):
        self.category.max_assessments = 0
        self.category.save(update_fields=['max_assessments'])
        self._create(date='2024-09-10')
        self._create(date='2024-09-17')
        self._create(date='2024-09-24')
        self.assertEqual(Assignment.objects.filter(assessment_category=self.category).count(), 3)

    def test_limit_is_scoped_per_subject(self):
        """Hitting the limit for one subject must not block a different
        subject in the same category/term."""
        self._create(date='2024-09-10')
        other_subject = Subject.objects.create(name='English', short_name='ENG', code='ENG')
        response = self._create(subject_id=other_subject.pk, date='2024-09-10')
        self.assertEqual(Assignment.objects.filter(subject=other_subject).count(), 1)
        self.assertNotIn('already has the maximum', response['HX-Trigger'])

    def test_limit_is_counted_per_class(self):
        """Basic 9Z using its one class score doesn't use up Basic 1A's."""
        self._create(date='2024-09-10')
        other = Class.objects.create(level_type='basic', level_number=1, section='A', is_active=True)
        ClassSubject.objects.create(class_assigned=other, subject=self.subject)
        response = self._create(class_id=other.pk, date='2024-09-10')
        self.assertNotIn('already has the maximum', response['HX-Trigger'])
        self.assertEqual(Assignment.objects.filter(class_assigned=other).count(), 1)
        sheet = self.client.get(reverse('gradebook:score_entry_form', args=[other.pk, self.subject.pk]))
        self.assertEqual([a.class_assigned_id for a in sheet.context['assignments']], [other.pk])

    def test_default_max_marks_used_when_points_left_blank(self):
        self.category.default_max_marks = Decimal('50.00')
        self.category.save(update_fields=['default_max_marks'])
        self._create(points_possible='')
        assignment = Assignment.objects.get(assessment_category=self.category)
        self.assertEqual(assignment.points_possible, Decimal('50.00'))

    def test_explicit_points_possible_overrides_category_default(self):
        self.category.default_max_marks = Decimal('50.00')
        self.category.save(update_fields=['default_max_marks'])
        self._create(points_possible='75')
        assignment = Assignment.objects.get(assessment_category=self.category)
        self.assertEqual(assignment.points_possible, Decimal('75'))

    def _sheet(self):
        """The admin score sheet for this subject, which carries the add form."""
        return self.client.get(reverse('gradebook:score_entry_form', args=[self.klass.pk, self.subject.pk]))

    def test_full_category_shown_disabled_in_dropdown(self):
        self._create(date='2024-09-10')
        response = self._sheet()
        options = response.context['new_assessment_categories']
        full_option = next(o for o in options if o['value'] == self.category.pk)
        self.assertIn('Full', full_option['label'])
        self.assertEqual(full_option['attrs'].get('disabled'), 'disabled')

    def test_full_category_option_actually_renders_disabled(self):
        """
        The view context can say `attrs: {'disabled': 'disabled'}` while
        the actual <option> tag still renders without it if the shared
        select_input template's two branches (with/without a `label`) go
        out of sync - checking response.context alone (as the test above
        does) can't catch that; this checks the real HTML output.
        """
        self._create(date='2024-09-10')
        response = self._sheet()
        content = response.content.decode()
        option_html = content[content.index(f'value="{self.category.pk}"'):]
        option_html = option_html[:option_html.index('</option>')]
        self.assertIn('disabled="disabled"', option_html)

    def test_default_max_marks_rendered_as_option_data_attribute(self):
        self.category.default_max_marks = Decimal('50.00')
        self.category.save(update_fields=['default_max_marks'])
        response = self._sheet()
        content = response.content.decode()
        option_html = content[content.index(f'value="{self.category.pk}"'):]
        option_html = option_html[:option_html.index('</option>')]
        self.assertIn('data-default-marks="50.00"', option_html)

    def test_editing_assignment_into_full_category_is_blocked(self):
        """
        assignment_create enforces max_assessments, but assignment_edit
        lets an admin move an existing assignment into a different category
        by changing category_id - that reassignment must be checked too,
        or the cap could be bypassed entirely by editing around it.
        """
        self._create(date='2024-09-10')  # fills self.category (max_assessments=1)

        other_category = AssessmentCategory.objects.create(
            name='Exam', short_name='EXM', percentage=20, max_assessments=1,
        )
        other_assignment = Assignment.objects.create(
            class_assigned=self._a_class(), assessment_category=other_category, subject=self.subject, term=self.term,
            name='EXM (Sep 17)', points_possible=100, date=date(2024, 9, 17),
        )

        response = self.client.post(
            reverse('gradebook:assignment_edit', args=[other_assignment.pk]),
            {'category_id': self.category.pk},
        )
        self.assertIn('already has the maximum', response['HX-Trigger'])
        other_assignment.refresh_from_db()
        self.assertEqual(other_assignment.assessment_category, other_category)
        self.assertEqual(Assignment.objects.filter(assessment_category=self.category).count(), 1)

    def test_editing_assignment_into_category_with_room_succeeds(self):
        other_category = AssessmentCategory.objects.create(
            name='Exam', short_name='EXM', percentage=20, max_assessments=1,
        )
        assignment = Assignment.objects.create(
            class_assigned=self._a_class(), assessment_category=other_category, subject=self.subject, term=self.term,
            name='EXM (Sep 17)', points_possible=100, date=date(2024, 9, 17),
        )
        empty_category = AssessmentCategory.objects.create(
            name='Project', short_name='PRJ', percentage=10, max_assessments=1,
        )

        response = self.client.post(
            reverse('gradebook:assignment_edit', args=[assignment.pk]),
            {'category_id': empty_category.pk},
        )
        self.assertIn('assignmentsChanged', response['HX-Trigger'])
        assignment.refresh_from_db()
        self.assertEqual(assignment.assessment_category, empty_category)
        self.assertEqual(assignment.name, 'PRJ (Sep 17)')  # the name follows the category


class CategoryMaxAssessmentsDefaultTests(GradebookTenantTestCase):
    """
    The category form asks "how many tests" as a choice. A post without that
    answer (an old page still open) must not silently change a limit: a new
    category gets the default (as many as needed), a changed one keeps its own.
    """

    def setUp(self):
        super().setUp()
        self.admin_user = User.objects.create_user(
            email='admin@school.com', password='testpass123', is_school_admin=True,
        )
        self.client.login(email='admin@school.com', password='testpass123')

    def test_create_without_a_tests_answer_allows_as_many_as_needed(self):
        response = self.client.post(reverse('gradebook:category_create'), {
            'name': 'Class Score', 'short_name': 'CA', 'category_type': 'CLASS_SCORE', 'percentage': '30',
        })
        self.assertEqual(response.status_code, 204)
        category = AssessmentCategory.objects.get(short_name='CA')
        self.assertEqual(category.max_assessments, 0)
        self.assertEqual(AssessmentCategory._meta.get_field('max_assessments').default, 0)

    def test_edit_without_a_tests_answer_keeps_the_limit(self):
        category = AssessmentCategory.objects.create(
            name='Class Score', short_name='CA', percentage=30, max_assessments=5,
        )
        response = self.client.post(reverse('gradebook:category_edit', args=[category.pk]), {
            'name': 'Class Score', 'short_name': 'CA', 'percentage': '30', 'is_active': 'on',
        })
        self.assertEqual(response.status_code, 204)
        category.refresh_from_db()
        self.assertEqual(category.max_assessments, 5)


class RemarkTemplateModalRendersTests(GradebookTenantTestCase):
    """
    modal_remark_template.html reads `template.category|default:form_data.category`
    (and the same pattern for content/order) - Django resolves a filter's
    argument (the part after `default:`) without the silent-failure handling
    it gives the primary variable, so if `form_data` is missing from the
    context entirely, resolving `form_data.category` raises VariableDoesNotExist
    and 500s instead of just falling through. Every render path below has to
    supply `form_data` (with the actual keys, not just an empty dict - an
    empty dict still fails the same way once `.category` is looked up on it).
    """

    def setUp(self):
        super().setUp()
        self.admin_user = User.objects.create_user(
            email='admin@school.com',
            password='testpass123',
            is_school_admin=True
        )
        self.client.login(email='admin@school.com', password='testpass123')
        self.template = RemarkTemplate.objects.create(
            category='GOOD',
            content='{student_name} performed well.',
            order=1,
        )

    def test_create_get_renders(self):
        response = self.client.get(reverse('gradebook:remark_template_create'))
        self.assertEqual(response.status_code, 200)

    def test_create_post_with_empty_content_rerenders(self):
        response = self.client.post(reverse('gradebook:remark_template_create'), {
            'category': 'GENERAL', 'content': '', 'order': '0',
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Remark content is required', response.content)

    def test_edit_get_renders(self):
        response = self.client.get(
            reverse('gradebook:remark_template_edit', args=[self.template.pk])
        )
        self.assertEqual(response.status_code, 200)

    def test_edit_post_with_empty_content_rerenders(self):
        response = self.client.post(
            reverse('gradebook:remark_template_edit', args=[self.template.pk]),
            {'category': 'AVERAGE', 'content': '', 'order': '2'},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Remark content is required', response.content)


class HeadTeacherMessageOnReportCardTests(ReportCardsStatusFilterTestCase):
    """
    Term.head_teacher_message is a single admin-authored note meant to
    appear on every report card generated for that term (e.g. a reopening
    date) - unlike TermReport.head_teacher_remark, which is per-student.
    Since current_term is already threaded into every report-card render
    path, setting the field should be immediately visible everywhere
    without any per-student wiring.
    """

    def setUp(self):
        super().setUp()
        cache.clear()  # Term.get_current() caches per-tenant for 1h
        self.addCleanup(cache.clear)
        self.client.login(email='admin@school.com', password='testpass123')
        TermReport.objects.create(student=self.active_student_1, term=self.term)

    def test_message_shown_on_web_report_card_when_set(self):
        self.term.head_teacher_message = 'School reopens Monday, January 12th.'
        self.term.save(update_fields=['head_teacher_message'])

        response = self.client.get(reverse('gradebook:student_report', args=[self.active_student_1.pk]))
        self.assertContains(response, 'School reopens Monday, January 12th.')

    def test_message_box_omitted_when_blank(self):
        response = self.client.get(reverse('gradebook:student_report', args=[self.active_student_1.pk]))
        self.assertNotContains(response, "Head Teacher's Message")

    def test_message_shown_on_print_report_card(self):
        self.term.head_teacher_message = 'Congratulations on a great term!'
        self.term.save(update_fields=['head_teacher_message'])

        response = self.client.get(reverse('gradebook:report_card_print', args=[self.active_student_1.pk]))
        self.assertContains(response, 'Congratulations on a great term!')

    def test_message_visible_for_a_student_with_no_term_report_yet(self):
        """The message is a Term-level field, not tied to a computed
        TermReport - it should still show even before grades are entered."""
        self.term.head_teacher_message = 'Reminder: fees due by end of week.'
        self.term.save(update_fields=['head_teacher_message'])

        response = self.client.get(reverse('gradebook:student_report', args=[self.active_student_2.pk]))
        self.assertContains(response, 'Reminder: fees due by end of week.')

    def test_pdf_download_still_succeeds_with_message_set(self):
        self.term.head_teacher_message = 'See you next term!'
        self.term.save(update_fields=['head_teacher_message'])

        response = self.client.get(reverse('gradebook:download_report_pdf', args=[self.active_student_1.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get('Content-Type'), 'application/pdf')

    def test_web_report_card_label_uses_school_headmaster_title(self):
        """A proprietor titled "Director" rather than "Head Teacher"
        should see "Director's Message" on the in-app preview, matching
        what the print/PDF renderers already do with this same field."""
        self.tenant.headmaster_title = 'Director'
        self.tenant.save(update_fields=['headmaster_title'])
        self.term.head_teacher_message = 'Well done this term, everyone.'
        self.term.save(update_fields=['head_teacher_message'])

        response = self.client.get(reverse('gradebook:student_report', args=[self.active_student_1.pk]))
        self.assertContains(response, "Director's Message")
        self.assertNotContains(response, "Head Teacher's Message")


class ReportCardConfigUpdateHeadTeacherMessageTests(ReportCardsStatusFilterTestCase):
    """
    head_teacher_message is edited from the Report Card Settings modal
    (gradebook/settings) alongside the other rc_* display config, even
    though - unlike those - it's saved onto the current Term rather than
    the SchoolSettings singleton, since it's a per-term note rather than a
    permanent display setting.
    """

    def setUp(self):
        super().setUp()
        cache.clear()  # Term.get_current() caches per-tenant for 1h
        self.addCleanup(cache.clear)
        self.client.login(email='admin@school.com', password='testpass123')

    def _post(self, **overrides):
        data = {'rc_title': 'Terminal Report Card', 'rc_display_name': ''}
        data.update(overrides)
        return self.client.post(reverse('gradebook:report_card_config_update'), data)

    def test_settings_page_shows_the_textarea_prefilled(self):
        self.term.head_teacher_message = 'Congratulations on a great term!'
        self.term.save(update_fields=['head_teacher_message'])

        response = self.client.get(reverse('gradebook:settings'))
        self.assertContains(response, 'name="head_teacher_message"')
        self.assertContains(response, 'Congratulations on a great term!')

    def test_settings_page_label_uses_school_headmaster_title(self):
        self.tenant.headmaster_title = 'Director'
        self.tenant.save(update_fields=['headmaster_title'])

        response = self.client.get(reverse('gradebook:settings'))
        self.assertContains(response, "Director's Message")
        self.assertNotContains(response, "Head Teacher's Message")

    def test_posting_a_message_saves_it_to_the_current_term(self):
        response = self._post(head_teacher_message='School reopens Monday, January 12th.')
        self.assertEqual(response.status_code, 200)

        self.term.refresh_from_db()
        self.assertEqual(self.term.head_teacher_message, 'School reopens Monday, January 12th.')

    def test_posting_blank_clears_an_existing_message(self):
        self.term.head_teacher_message = 'Old message'
        self.term.save(update_fields=['head_teacher_message'])

        self._post(head_teacher_message='')

        self.term.refresh_from_db()
        self.assertEqual(self.term.head_teacher_message, '')

    def test_does_not_touch_message_when_no_current_term(self):
        """A tenant with no current term set shouldn't crash saving the
        rest of the report card config."""
        self.term.is_current = False
        self.term.save(update_fields=['is_current'])
        cache.clear()

        response = self._post(head_teacher_message='Should be ignored, no current term')
        self.assertEqual(response.status_code, 200)


class PastTermTestCase(GradebookTenantTestCase):
    """
    Working on an earlier term to clear a backlog: last year's class lists,
    view-only for teachers unless an admin opens the term for catch-up
    (closing by itself after the date), locked terms closed to everyone.
    """

    def setUp(self):
        super().setUp()
        from django.utils import timezone

        from core.models import Term as TermModel
        from teachers.models import Teacher

        cache.clear()
        self.today = timezone.localdate()
        self.last_year = AcademicYear.objects.create(
            name='2024/2025', start_date=date(2024, 9, 1), end_date=date(2025, 7, 31),
        )
        self.past_term = TermModel.objects.create(
            academic_year=self.last_year, name='Third Term', term_number=3,
            start_date=date(2025, 4, 20), end_date=date(2025, 7, 25),
        )
        self.this_year = AcademicYear.objects.create(
            name='2025/2026', start_date=date(2025, 9, 1), end_date=date(2026, 7, 31), is_current=True,
        )
        self.term = TermModel.objects.create(
            academic_year=self.this_year, name='First Term', term_number=1,
            start_date=date(2025, 9, 8), end_date=date(2025, 12, 19), is_current=True,
        )
        self.later_term = TermModel.objects.create(
            academic_year=self.this_year, name='Second Term', term_number=2,
            start_date=date(2026, 1, 6), end_date=date(2026, 4, 2),
        )

        self.b4 = Class.objects.create(level_type='basic', level_number=4, section='A', is_active=True)
        self.b5 = Class.objects.create(level_type='basic', level_number=5, section='A', is_active=True)
        self.maths = Subject.objects.create(name='Mathematics', short_name='MTH')

        self.admin = User.objects.create_user(email='admin@school.com', password='pw', is_school_admin=True)
        self.teacher_user = User.objects.create_user(email='ama@school.com', password='pw', is_teacher=True)
        self.teacher = Teacher.objects.create(
            first_name='Ama', last_name='Mensah', date_of_birth=date(1990, 6, 15), gender='F',
            staff_id='TCH-1', phone_number='024 123 4567', user=self.teacher_user,
        )
        self.cs_b4 = ClassSubject.objects.create(class_assigned=self.b4, subject=self.maths, teacher=self.teacher)
        self.cs_b5 = ClassSubject.objects.create(class_assigned=self.b5, subject=self.maths)

        # Kofi was in B4 last year and has been promoted to B5.
        self.kofi = Student.objects.create(
            first_name='Kofi', last_name='Boateng', admission_number='S-1',
            date_of_birth=date(2015, 1, 1), admission_date=date(2022, 9, 1),
            current_class=self.b5, status=Student.Status.ACTIVE,
        )
        Enrollment.objects.create(
            student=self.kofi, academic_year=self.last_year, class_assigned=self.b4,
            status=Enrollment.Status.PROMOTED,
        )
        Enrollment.objects.create(
            student=self.kofi, academic_year=self.this_year, class_assigned=self.b5,
            status=Enrollment.Status.ACTIVE,
        )
        StudentSubjectEnrollment.objects.update_or_create(
            student=self.kofi, class_subject=self.cs_b4, defaults={'is_active': False},
        )
        StudentSubjectEnrollment.objects.update_or_create(
            student=self.kofi, class_subject=self.cs_b5, defaults={'is_active': True},
        )
        # Esi is in B4 this year.
        self.esi = Student.objects.create(
            first_name='Esi', last_name='Owusu', admission_number='S-2',
            date_of_birth=date(2016, 1, 1), admission_date=date(2025, 9, 1),
            current_class=self.b4, status=Student.Status.ACTIVE,
        )
        Enrollment.objects.create(
            student=self.esi, academic_year=self.this_year, class_assigned=self.b4,
            status=Enrollment.Status.ACTIVE,
        )
        StudentSubjectEnrollment.objects.update_or_create(
            student=self.esi, class_subject=self.cs_b4, defaults={'is_active': True},
        )
        # In their class since the year began (records made without a date
        # start today, which is after these test years).
        for year in (self.last_year, self.this_year):
            Enrollment.objects.filter(academic_year=year).update(entry_date=year.start_date)

        category = AssessmentCategory.objects.create(name='Exam', short_name='EX', percentage=100)
        self.past_assignment = Assignment.objects.create(
            class_assigned=self.b4, assessment_category=category, subject=self.maths, term=self.past_term,
            name='Exam', points_possible=100, date=date(2025, 7, 1),
        )

    def _login(self, user):
        self.client.force_login(user)

    def _pick(self, term):
        return self.client.post(reverse('gradebook:select_term'), {'term': str(term.pk)}, HTTP_HX_REQUEST='true')

    def _save(self, points='70'):
        return self.client.post(reverse('gradebook:score_save'), {
            'student_id': self.kofi.pk, 'assignment_id': self.past_assignment.pk, 'points': points,
        }, HTTP_HX_REQUEST='true')

    def _open_catch_up(self, until):
        Term.objects.filter(pk=self.past_term.pk).update(catch_up_until=until)

    def _sheet_names(self, class_obj):
        response = self.client.get(reverse('gradebook:score_entry_form', args=[class_obj.pk, self.maths.pk]))
        self.assertEqual(response.status_code, 200)
        return [s.first_name for s in response.context['students']]



class PastTermGradebookTests(PastTermTestCase):
    """Gradebook pages working on an earlier term."""

    # Picking a term

    def test_default_is_current_term_and_earlier_terms_can_be_picked(self):
        self._login(self.teacher_user)
        self.assertEqual(self._sheet_names(self.b4), ['Esi'])
        response = self._pick(self.past_term)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.session['gradebook_term'], str(self.past_term.pk))

    def test_future_term_cannot_be_picked(self):
        self._login(self.teacher_user)
        self._pick(self.later_term)
        self.assertNotIn('gradebook_term', self.client.session)

    def test_term_bar_shows_on_score_entry(self):
        self._login(self.teacher_user)
        self._pick(self.past_term)
        response = self.client.get(reverse('gradebook:score_entry'))
        self.assertContains(response, 'Working on')
        self.assertContains(response, 'View only')

    # Last year's class list

    def test_past_term_sheet_lists_last_years_class(self):
        self._login(self.teacher_user)
        self._pick(self.past_term)
        self.assertEqual(self._sheet_names(self.b4), ['Kofi'])

    def test_past_term_sheet_is_view_only_for_teachers(self):
        self._login(self.teacher_user)
        self._pick(self.past_term)
        response = self.client.get(reverse('gradebook:score_entry_form', args=[self.b4.pk, self.maths.pk]))
        self.assertFalse(response.context['editing_allowed'])

    # Who can change a past term

    def test_teacher_cannot_save_to_a_closed_past_term(self):
        self._login(self.teacher_user)
        response = self._save()
        self.assertIn('term_closed', response['HX-Trigger'])
        self.assertFalse(Score.objects.exists())

    def test_teacher_can_save_while_open_for_catch_up_and_it_is_logged(self):
        from gradebook.models import ScoreAuditLog

        self._open_catch_up(self.today + timedelta(days=5))
        self._login(self.teacher_user)
        response = self._save()
        self.assertNotIn('HX-Trigger', response)
        self.assertEqual(Score.objects.get().points, Decimal(70))
        self.assertTrue(ScoreAuditLog.objects.filter(user=self.teacher_user, assignment=self.past_assignment).exists())

    def test_catch_up_closes_by_itself_after_the_date(self):
        self._open_catch_up(self.today - timedelta(days=1))
        self._login(self.teacher_user)
        response = self._save()
        self.assertIn('term_closed', response['HX-Trigger'])
        self.assertFalse(Score.objects.exists())

    def test_catch_up_is_open_on_the_closing_date(self):
        self._open_catch_up(self.today)
        self._login(self.teacher_user)
        self._save()
        self.assertTrue(Score.objects.exists())

    def test_admin_can_save_to_a_closed_past_term_and_it_is_logged(self):
        from gradebook.models import ScoreAuditLog

        self._login(self.admin)
        self._save()
        self.assertTrue(Score.objects.exists())
        self.assertTrue(ScoreAuditLog.objects.filter(user=self.admin).exists())

    def test_locked_past_term_is_closed_even_when_open_for_catch_up(self):
        self._open_catch_up(self.today + timedelta(days=5))
        Term.objects.filter(pk=self.past_term.pk).update(grades_locked=True)
        for user in (self.teacher_user, self.admin):
            self._login(user)
            response = self._save()
            self.assertIn('grades_locked', response['HX-Trigger'])
        self.assertFalse(Score.objects.exists())

    def test_current_term_teacher_cannot_save_for_last_years_class_they_do_not_teach(self):
        """Kofi's B5 maths teacher isn't Ama: she taught him in B4, which is what counts."""
        self._open_catch_up(self.today + timedelta(days=5))
        ClassSubject.objects.filter(pk=self.cs_b4.pk).update(teacher=None)
        self._login(self.teacher_user)
        response = self._save()
        self.assertIn('unauthorized', response['HX-Trigger'])

    # Opening and closing catch-up

    def test_admin_opens_and_closes_catch_up(self):
        self._login(self.admin)
        until = self.today + timedelta(days=14)
        self.client.post(
            reverse('gradebook:catch_up', args=[self.past_term.pk]),
            {'action': 'open', 'until': until.isoformat()}, HTTP_HX_REQUEST='true',
        )
        self.past_term.refresh_from_db()
        self.assertEqual(self.past_term.catch_up_until, until)
        self.assertEqual(self.past_term.catch_up_opened_by, self.admin)

        self.client.post(
            reverse('gradebook:catch_up', args=[self.past_term.pk]), {'action': 'close'}, HTTP_HX_REQUEST='true',
        )
        self.past_term.refresh_from_db()
        self.assertIsNone(self.past_term.catch_up_until)

    def test_catch_up_rejects_a_past_date_and_the_current_term(self):
        self._login(self.admin)
        self.client.post(
            reverse('gradebook:catch_up', args=[self.past_term.pk]),
            {'action': 'open', 'until': (self.today - timedelta(days=1)).isoformat()}, HTTP_HX_REQUEST='true',
        )
        self.client.post(
            reverse('gradebook:catch_up', args=[self.term.pk]),
            {'action': 'open', 'until': (self.today + timedelta(days=3)).isoformat()}, HTTP_HX_REQUEST='true',
        )
        self.assertFalse(Term.objects.exclude(catch_up_until=None).exists())

    def test_teacher_cannot_open_catch_up(self):
        self._login(self.teacher_user)
        self.client.post(
            reverse('gradebook:catch_up', args=[self.past_term.pk]),
            {'action': 'open', 'until': (self.today + timedelta(days=3)).isoformat()}, HTTP_HX_REQUEST='true',
        )
        self.past_term.refresh_from_db()
        self.assertIsNone(self.past_term.catch_up_until)

    # Other pages follow the picked term

    def test_report_cards_list_last_years_class(self):
        self._login(self.admin)
        self._pick(self.past_term)
        response = self.client.get(reverse('gradebook:reports'), {'class': self.b4.pk})
        self.assertEqual([s.first_name for s in response.context['students']], ['Kofi'])

    def test_form_teacher_of_last_years_class_can_view_their_report(self):
        Class.objects.filter(pk=self.b4.pk).update(class_teacher=self.teacher)
        self._login(self.teacher_user)
        response = self.client.get(
            reverse('gradebook:student_report', args=[self.kofi.pk]), {'term': self.past_term.pk},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['current_term'], self.past_term)

    def test_teacher_cannot_save_remarks_for_a_closed_past_term(self):
        Class.objects.filter(pk=self.b4.pk).update(class_teacher=self.teacher)
        self._login(self.teacher_user)
        self._pick(self.past_term)
        self.client.post(reverse('gradebook:bulk_remark_save'), {
            'student_id': self.kofi.pk, 'field': 'class_teacher_remark', 'value': 'Good work',
        })
        self.assertFalse(TermReport.objects.filter(term=self.past_term).exists())

        self._open_catch_up(self.today + timedelta(days=5))
        self.client.post(reverse('gradebook:bulk_remark_save'), {
            'student_id': self.kofi.pk, 'field': 'class_teacher_remark', 'value': 'Good work',
        })
        self.assertEqual(TermReport.objects.get(term=self.past_term).class_teacher_remark, 'Good work')

    def test_calculating_a_past_term_uses_last_years_class(self):
        self._login(self.admin)
        Score.objects.create(student=self.kofi, assignment=self.past_assignment, points=80)
        GradingSystem.objects.create(name='Basic', level='BASIC', is_active=True)
        self._pick(self.past_term)
        response = self.client.post(reverse('gradebook:calculate_class', args=[self.b4.pk]), HTTP_HX_REQUEST='true')
        self.assertEqual(response.status_code, 204, response.content[:300])
        self.assertTrue(SubjectTermGrade.objects.filter(student=self.kofi, term=self.past_term).exists())
        self.assertFalse(SubjectTermGrade.objects.filter(student=self.esi, term=self.past_term).exists())


class LockingPastTermSendsNothingTests(PastTermTestCase):
    def test_locking_an_earlier_term_does_not_auto_send_reports(self):
        from unittest.mock import patch

        from core.models import SchoolSettings

        settings_obj = SchoolSettings.load()
        settings_obj.auto_distribute_on_lock = True
        settings_obj.save()
        TermReport.objects.create(student=self.esi, term=self.term, out_of=1)
        self._login(self.admin)
        with patch('gradebook.tasks.distribute_bulk_reports.delay') as send:
            self.client.post(reverse('gradebook:toggle_lock', args=[self.past_term.pk]), HTTP_HX_REQUEST='true')
            self.past_term.refresh_from_db()
            self.assertTrue(self.past_term.grades_locked)
            send.assert_not_called()

            self.client.post(reverse('gradebook:toggle_lock', args=[self.term.pk]), HTTP_HX_REQUEST='true')
            send.assert_called()


class PastTermTeacherPortalTests(PastTermTestCase):
    """The teacher's own pages (My Grading, enter scores, import) follow the same rules."""

    def _enter(self):
        return self.client.get(reverse('core:enter_scores', args=[self.b4.pk, self.maths.pk]))

    def test_enter_scores_lists_last_years_class_view_only(self):
        self._login(self.teacher_user)
        self._pick(self.past_term)
        response = self._enter()
        self.assertEqual([s.first_name for s in response.context['students']], ['Kofi'])
        self.assertFalse(response.context['editing_allowed'])
        self.assertContains(response, 'View only')
        self.assertContains(response, 'Working on')

    def test_enter_scores_editable_while_open_for_catch_up(self):
        self._open_catch_up(self.today + timedelta(days=5))
        self._login(self.teacher_user)
        self._pick(self.past_term)
        self.assertTrue(self._enter().context['editing_allowed'])

    def test_my_grading_counts_the_picked_terms_class(self):
        self._login(self.teacher_user)
        self._pick(self.past_term)
        response = self.client.get(reverse('core:my_grading'))
        row = next(r for r in response.context['class_data'] if r['class'] == self.b4)
        self.assertEqual((row['student_count'], row['assignments']), (1, 1))

    def test_dashboard_tells_teachers_a_term_is_open_and_switches_to_it(self):
        self._open_catch_up(self.today + timedelta(days=5))
        self._login(self.teacher_user)
        response = self.client.get(reverse('core:index'))
        self.assertContains(response, 'is open for catch-up until')
        response = self.client.post(reverse('gradebook:select_term'), {
            'term': str(self.past_term.pk), 'next': reverse('core:my_grading'),
        }, HTTP_HX_REQUEST='true')
        self.assertEqual(response['HX-Redirect'], reverse('core:my_grading'))
        self.assertEqual(self.client.session['gradebook_term'], str(self.past_term.pk))

    def test_select_term_ignores_an_outside_next_url(self):
        self._login(self.teacher_user)
        response = self.client.post(reverse('gradebook:select_term'), {
            'term': str(self.past_term.pk), 'next': 'https://evil.example/',
        }, HTTP_HX_REQUEST='true')
        self.assertNotIn('HX-Redirect', response)

    def _confirm_import(self, rows):
        session = self.client.session
        session[f'import_scores_{self.b4.pk}_{self.maths.pk}'] = json.dumps(rows)
        session.save()
        return self.client.post(reverse('core:import_scores_confirm', args=[self.b4.pk, self.maths.pk]))

    def test_import_into_a_closed_past_term_is_refused(self):
        self._login(self.teacher_user)
        self._pick(self.past_term)
        response = self._confirm_import([
            {'student_id': self.kofi.pk, 'scores': [{'assignment_id': str(self.past_assignment.pk), 'value': 60}]},
        ])
        self.assertContains(response, 'closed')
        self.assertFalse(Score.objects.exists())

    def test_import_during_catch_up_saves_logs_and_skips_strangers(self):
        from gradebook.models import ScoreAuditLog

        self._open_catch_up(self.today + timedelta(days=5))
        self._login(self.teacher_user)
        self._pick(self.past_term)
        self._confirm_import([
            {'student_id': self.kofi.pk, 'scores': [{'assignment_id': str(self.past_assignment.pk), 'value': 60}]},
            # Esi wasn't in B4 last year
            {'student_id': self.esi.pk, 'scores': [{'assignment_id': str(self.past_assignment.pk), 'value': 50}]},
        ])
        self.assertEqual(list(Score.objects.values_list('student_id', flat=True)), [self.kofi.pk])
        self.assertTrue(ScoreAuditLog.objects.filter(student=self.kofi, user=self.teacher_user).exists())


class AddAssessmentBesideTableTests(PastTermTestCase):
    """The "+" beside the score table adds an assessment from category and day."""

    def setUp(self):
        super().setUp()
        AssessmentCategory.objects.filter(short_name='EX').update(percentage=70)
        self.class_test = AssessmentCategory.objects.create(
            name='Class Test', short_name='CT', percentage=30, max_assessments=0,
        )

    def _add(self, **data):
        category = self.class_test
        payload = {'class_id': self.b4.pk, 'subject_id': self.maths.pk, 'category_id': category.pk, 'date': '2025-10-01',
                   'points_possible': '50', 'inline': '1'}
        payload.update(data)
        return self.client.post(reverse('gradebook:assignment_create'), payload, HTTP_HX_REQUEST='true')

    def test_sheet_shows_the_plus_and_its_form(self):
        self._login(self.teacher_user)
        response = self.client.get(reverse('core:enter_scores', args=[self.b4.pk, self.maths.pk]))
        # Every category has its own + (no tests yet: each is offered)
        self.assertContains(response, 'aria-label="Add an assessment to Exam"')
        self.assertContains(response, 'No assessments yet')
        self.assertContains(response, 'Date given')
        self.assertNotContains(response, 'Day recorded')
        self.assertContains(response, 'value="2025-12-19"')  # the term has ended: its last day

    def test_adding_creates_the_column_and_refreshes_the_table(self):
        self._login(self.teacher_user)
        response = self._add()
        self.assertEqual(response.status_code, 204)
        self.assertIn('assignmentsChanged', response['HX-Trigger'])
        added = Assignment.objects.get(term=self.term, subject=self.maths)
        self.assertEqual((added.date, added.points_possible), (date(2025, 10, 1), Decimal(50)))

        response = self.client.get(reverse('core:enter_scores', args=[self.b4.pk, self.maths.pk]))
        self.assertContains(response, f'title="Change or delete {added.name}"')

    def test_problems_come_back_as_a_message(self):
        self._login(self.teacher_user)
        response = self._add(date='')
        self.assertEqual(response.status_code, 204)
        self.assertIn('showToast', response['HX-Trigger'])
        self.assertFalse(Assignment.objects.filter(term=self.term).exists())

    def test_closed_past_term_refuses_and_open_one_accepts(self):
        self._login(self.teacher_user)
        self._pick(self.past_term)
        response = self._add(date='2025-05-10')
        self.assertIn('closed', response['HX-Trigger'])
        self._open_catch_up(self.today + timedelta(days=3))
        self._add(date='2025-05-10')
        self.assertEqual(Assignment.objects.filter(term=self.past_term).count(), 2)


class ChangeAssessmentFromColumnTests(PastTermTestCase):
    """Clicking a column header changes or deletes that assessment."""

    def setUp(self):
        super().setUp()
        AssessmentCategory.objects.filter(short_name='EX').update(percentage=70)
        self.class_test = AssessmentCategory.objects.create(
            name='Class Test', short_name='CT', percentage=30, max_assessments=0,
        )
        self.ct = Assignment.objects.create(
            class_assigned=self.b4, assessment_category=self.class_test, subject=self.maths, term=self.term,
            name='CT (Oct 01)', points_possible=20, date=date(2025, 10, 1),
        )

    def _edit(self, **data):
        return self.client.post(reverse('gradebook:assignment_edit', args=[self.ct.pk]), data, HTTP_HX_REQUEST='true')

    def _delete(self):
        return self.client.post(reverse('gradebook:assignment_delete', args=[self.ct.pk]), HTTP_HX_REQUEST='true')

    def test_sheet_headers_open_the_edit_form(self):
        self._login(self.teacher_user)
        response = self.client.get(reverse('core:enter_scores', args=[self.b4.pk, self.maths.pk]))
        self.assertContains(response, 'title="Change or delete CT (Oct 01)"')
        self.assertContains(response, reverse('gradebook:assignment_edit', args=[self.ct.pk]))
        self.assertNotContains(response, 'modal_assignments')

    def test_teacher_changes_day_and_marks_and_the_name_follows(self):
        self._login(self.teacher_user)
        response = self._edit(date='2025-10-08', points_possible='25')
        self.assertIn('assignmentsChanged', response['HX-Trigger'])
        self.ct.refresh_from_db()
        self.assertEqual((self.ct.name, self.ct.points_possible), ('CT (Oct 08)', Decimal(25)))

    def test_marks_cannot_go_below_an_entered_score(self):
        Score.objects.create(student=self.esi, assignment=self.ct, points=18)
        self._login(self.teacher_user)
        response = self._edit(points_possible='15')
        self.assertIn("its total marks can't be less", response['HX-Trigger'])
        self.ct.refresh_from_db()
        self.assertEqual(self.ct.points_possible, Decimal(20))

    def test_teacher_cannot_move_it_to_another_category(self):
        exam = AssessmentCategory.objects.get(short_name='EX')
        AssessmentCategory.objects.filter(pk=exam.pk).update(max_assessments=0)
        self._login(self.teacher_user)
        response = self._edit(category_id=exam.pk)
        self.assertIn('Only an admin', response['HX-Trigger'])

    def test_teacher_deletes_only_an_assessment_without_scores(self):
        Score.objects.create(student=self.esi, assignment=self.ct, points=10)
        self._login(self.teacher_user)
        response = self._delete()
        self.assertIn('has 1 mark entered', response['HX-Trigger'])
        self.assertTrue(Assignment.objects.filter(pk=self.ct.pk).exists())

        Score.objects.filter(assignment=self.ct).delete()
        self._delete()
        self.assertFalse(Assignment.objects.filter(pk=self.ct.pk).exists())

    def test_teacher_clears_marks_on_the_sheet_then_deletes(self):
        """Created by mistake and marks already entered: clearing them on
        the score sheet is enough to delete it."""
        self._login(self.teacher_user)
        def save(points):
            return self.client.post(reverse('gradebook:score_save'), {
                'student_id': self.esi.pk, 'assignment_id': self.ct.pk, 'points': points,
            }, HTTP_HX_REQUEST='true')
        save('12')
        self.assertTrue(Score.objects.filter(assignment=self.ct).exists())
        sheet = self.client.get(reverse('core:enter_scores', args=[self.b4.pk, self.maths.pk]))
        self.assertContains(sheet, reverse('gradebook:assignment_delete', args=[self.ct.pk]))

        save('')
        self.assertFalse(Score.objects.filter(assignment=self.ct).exists())
        response = self._delete()
        self.assertIn('Deleted CT (Oct 01)', response['HX-Trigger'])
        self.assertFalse(Assignment.objects.filter(pk=self.ct.pk).exists())

    def test_admin_cannot_delete_one_with_marks_either(self):
        """Marks are never lost by deleting an assessment: an admin clears
        them first too (e.g. after showing teachers how to enter marks)."""
        Score.objects.create(student=self.esi, assignment=self.ct, points=10)
        self._login(self.admin)
        response = self._delete()
        self.assertIn('Clear them on the score sheet first', response['HX-Trigger'])
        self.assertTrue(Assignment.objects.filter(pk=self.ct.pk).exists())
        self.assertTrue(Score.objects.filter(assignment=self.ct).exists())

        Score.objects.filter(assignment=self.ct).delete()
        response = self._delete()
        self.assertIn('Deleted CT (Oct 01)', response['HX-Trigger'])
        self.assertFalse(Assignment.objects.filter(pk=self.ct.pk).exists())

    def test_closed_past_term_assessment_cannot_be_changed_by_teacher(self):
        self._login(self.teacher_user)
        response = self.client.post(
            reverse('gradebook:assignment_edit', args=[self.past_assignment.pk]), {'points_possible': '90'},
        )
        self.assertIn('closed', response['HX-Trigger'])


class ReleaseReviewFixesTests(PastTermTestCase):
    """Problems found reviewing the past-term gradebook before release."""

    def test_student_promoted_this_year_counts_only_in_their_old_class(self):
        """Recalculating the class a student was promoted into must not pull
        them in (it would rewrite their old class's report card)."""
        from gradebook.term_scope import scope_for_term

        Enrollment.objects.filter(student=self.esi, academic_year=self.this_year).update(
            status=Enrollment.Status.PROMOTED,
        )
        Student.objects.filter(pk=self.esi.pk).update(current_class=self.b5)
        scope = scope_for_term(self.term)

        self.assertIn(self.esi, scope.students(self.b4))
        self.assertNotIn(self.esi, scope.students(self.b5))
        self.assertIn(self.kofi, scope.students(self.b5))  # in B5 all this year
        self.assertEqual(scope.class_of(Student.objects.get(pk=self.esi.pk)), self.b4)

    def _promote_esi_before_year_switch(self):
        """As promotion does: Esi's B4 record ends when next year starts, her
        B4 subjects are switched off, and current_class jumps to B5."""
        next_year = AcademicYear.objects.create(
            name='2026/2027', start_date=date(2026, 9, 1), end_date=date(2027, 7, 31),
        )
        Enrollment.objects.filter(student=self.esi, academic_year=self.this_year).update(
            status=Enrollment.Status.PROMOTED, entry_date=date(2025, 9, 1),
            exit_date=next_year.start_date, exit_type=Enrollment.ExitType.PROMOTED,
        )
        Enrollment.objects.create(
            student=self.esi, academic_year=next_year, class_assigned=self.b5,
            status=Enrollment.Status.ACTIVE, entry_date=next_year.start_date,
            entry_type=Enrollment.EntryType.PROMOTED,
        )
        StudentSubjectEnrollment.objects.filter(student=self.esi).update(is_active=False)
        Student.objects.filter(pk=self.esi.pk).update(current_class=self.b5)

    def test_progress_counts_keep_promoted_student_in_old_class(self):
        from gradebook.utils import get_class_subject_progress, get_classes_needing_scores

        test = Assignment.objects.create(
            class_assigned=self.b4, assessment_category=AssessmentCategory.objects.get(short_name='EX'), subject=self.maths,
            term=self.term, name='EX', points_possible=100, date=date(2025, 10, 1),
        )
        Score.objects.create(student=self.esi, assignment=test, points=60)
        Assignment.objects.create(  # B5's own test (B4's isn't B5's)
            class_assigned=self.b5, assessment_category=test.assessment_category, subject=self.maths,
            term=self.term, name='EX', points_possible=100, date=date(2025, 10, 1),
        )
        self._promote_esi_before_year_switch()

        b4 = next(row for row in get_classes_needing_scores(self.term, [self.b4, self.b5]) if row['class'] == self.b4)
        self.assertEqual((b4['total_in_class'], b4['expected_scores'], b4['actual_scores']), (1, 1, 1))
        b5 = next(row for row in get_classes_needing_scores(self.term, [self.b4, self.b5]) if row['class'] == self.b5)
        self.assertEqual(b5['total_in_class'], 1)  # Kofi only, not Esi yet

        maths = get_class_subject_progress(self.term, self.b4.pk)
        self.assertEqual(len(maths), 1)
        self.assertEqual((maths[0]['expected_scores'], maths[0]['actual_scores']), (1, 1))

    def test_promoted_student_still_listed_for_sending_report_cards(self):
        self._promote_esi_before_year_switch()
        self._login(self.admin)

        response = self.client.get(reverse('gradebook:report_distribution', args=[self.b4.pk]))
        self.assertContains(response, 'Owusu')

        response = self.client.get(reverse('gradebook:report_distribution', args=[self.b5.pk]))
        self.assertNotContains(response, 'Owusu')

    def test_deactivated_category_stays_selected_when_changing_an_assessment(self):
        from gradebook.views.scores import _category_options

        quiz = AssessmentCategory.objects.create(name='Quiz', short_name='QZ', percentage=0, max_assessments=0)
        quiz_test = Assignment.objects.create(
            class_assigned=self.b4, assessment_category=quiz, subject=self.maths, term=self.term,
            name='QZ (Oct 01)', points_possible=20, date=date(2025, 10, 1),
        )
        AssessmentCategory.objects.filter(pk=quiz.pk).update(is_active=False)

        options = _category_options(self.b4, self.maths, self.term, moving=quiz_test)

        own = [o for o in options if o['selected']]
        self.assertEqual([o['value'] for o in own], [quiz.pk])
        self.assertIn('no longer used', own[0]['label'])
        self._login(self.admin)
        self.client.post(reverse('gradebook:assignment_edit', args=[quiz_test.pk]),
                         {'category_id': quiz.pk, 'points_possible': '25'}, HTTP_HX_REQUEST='true')
        quiz_test.refresh_from_db()
        self.assertEqual((quiz_test.assessment_category_id, quiz_test.points_possible), (quiz.pk, Decimal(25)))

    def test_distribution_pdf_is_the_term_being_sent(self):
        self._login(self.admin)
        self._pick(self.past_term)

        response = self.client.get(reverse('gradebook:report_distribution', args=[self.b4.pk]))

        self.assertContains(response, f'?term={self.term.pk}')
        self.assertNotContains(response, f'?term={self.past_term.pk}')

    def test_standalone_sheet_reloads_itself_after_changes(self):
        self._login(self.admin)
        response = self.client.get(reverse('gradebook:score_entry_form', args=[self.b4.pk, self.maths.pk]))
        self.assertContains(response, 'data-reload-url=')
        self.assertContains(response, "addEventListener('assignmentsChanged'")

    def test_malformed_ids_get_a_message_not_an_error(self):
        self._login(self.admin)

        response = self.client.post(reverse('gradebook:select_term'), {'term': 'abc'}, HTTP_HX_REQUEST='true')
        self.assertIn('not available', response['HX-Trigger'])

        response = self.client.get(reverse('gradebook:download_report_pdf', args=[self.esi.pk]) + '?term=abc')
        self.assertEqual(response.status_code, 404)

        response = self.client.post(reverse('gradebook:assignment_create'),
                                    {'subject_id': 'x', 'category_id': 'y', 'date': '2025-10-01'},
                                    HTTP_HX_REQUEST='true')
        self.assertEqual(response.status_code, 204)
        self.assertIn('Missing required fields', response['HX-Trigger'])

        response = self.client.post(reverse('gradebook:assignment_create'),
                                    {'class_id': self.b4.pk, 'subject_id': self.maths.pk, 'category_id': 'y', 'date': '2025-10-01'},
                                    HTTP_HX_REQUEST='true')
        self.assertIn('Choose a category', response['HX-Trigger'])

        # A real category id still works (categories have UUID keys).
        category = AssessmentCategory.objects.create(name='Quiz', short_name='QZ', percentage=0, max_assessments=0)
        self.client.post(reverse('gradebook:assignment_create'),
                         {'class_id': self.b4.pk, 'subject_id': self.maths.pk, 'category_id': str(category.pk), 'date': '2025-10-01'},
                         HTTP_HX_REQUEST='true')
        self.assertTrue(Assignment.objects.filter(assessment_category=category).exists())


class ReportCardClassTests(PastTermTestCase):
    """A report card names the class the student was in that term, and its
    class teacher only for the current year (earlier years' aren't recorded)."""

    def setUp(self):
        super().setUp()
        from gradebook.models import TermReport

        Class.objects.filter(pk=self.b4.pk).update(class_teacher=self.teacher)
        self.b4.refresh_from_db()
        self.kofi_past = TermReport.objects.create(student=self.kofi, term=self.past_term)
        self.esi_now = TermReport.objects.create(student=self.esi, term=self.term)
        self._login(self.admin)

    def _print(self, student, term):
        return self.client.get(
            reverse('gradebook:report_card_print', args=[student.pk]) + f'?term={term.pk}'
        ).content.decode()

    def test_last_years_report_names_last_years_class_without_a_teacher(self):
        page = self._print(self.kofi, self.past_term)

        self.assertIn(self.b4.name, page)
        self.assertNotIn(f'>{self.b5.name}<', page)
        self.assertNotIn('Ama Mensah', page)

    def test_this_years_report_names_the_class_and_its_teacher(self):
        from core.models import SchoolSettings

        SchoolSettings.objects.update(rc_show_class_teacher=True)
        page = self._print(self.esi, self.term)

        self.assertIn(self.b4.name, page)
        self.assertIn('Ama Mensah', page)

    def test_on_screen_report_and_message_use_that_terms_class(self):
        from gradebook.tasks import build_feedback_context

        response = self.client.get(
            reverse('gradebook:student_report', args=[self.kofi.pk]) + f'?term={self.past_term.pk}'
        )
        self.assertEqual(response.context['term_class'], self.b4)
        self.assertIsNone(response.context['term_class_teacher'])
        self.assertEqual(build_feedback_context(self.kofi_past)['class_name'], self.b4.name)


class ScoreAuditRetentionTests(GradebookTenantTestCase):
    def test_audit_logs_are_kept_for_two_years(self):
        from django.utils import timezone

        from gradebook.models import ScoreAuditLog

        year = AcademicYear.objects.create(name='2025/2026', start_date=date(2025, 9, 1), end_date=date(2026, 7, 31))
        term = Term.objects.create(
            academic_year=year, name='First Term', term_number=1,
            start_date=date(2025, 9, 8), end_date=date(2025, 12, 19),
        )
        subject = Subject.objects.create(name='Science', short_name='SCI')
        category = AssessmentCategory.objects.create(name='Exam', short_name='EX', percentage=100)
        assignment = Assignment.objects.create(
            assessment_category=category, subject=subject, term=term, name='Exam', points_possible=100,
            class_assigned=self._a_class(),
            date=date(2025, 10, 1),
        )
        student = Student.objects.create(
            first_name='Abena', last_name='Asare', admission_number='S-9',
            date_of_birth=date(2015, 1, 1), admission_date=date(2022, 9, 1),
        )
        recent = ScoreAuditLog.objects.create(student=student, assignment=assignment, action='CREATE', new_value=1)
        old = ScoreAuditLog.objects.create(student=student, assignment=assignment, action='CREATE', new_value=2)
        ScoreAuditLog.objects.filter(pk=recent.pk).update(created_at=timezone.now() - timedelta(days=400))
        ScoreAuditLog.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=800))

        year._purge_old_audit_logs()

        self.assertTrue(ScoreAuditLog.objects.filter(pk=recent.pk).exists())
        self.assertFalse(ScoreAuditLog.objects.filter(pk=old.pk).exists())


class ReviewFixTestCase(PastTermTestCase):
    """B4 this term: Maths with an exam, English with nothing marked yet."""

    def setUp(self):
        super().setUp()
        self.system = GradingSystem.objects.create(name='Basic', level='BASIC', is_active=True)
        for label, low, high, points, passing in (('1', 80, 100, 1, True), ('9', 0, 79.99, 9, False)):
            GradeScale.objects.create(
                grading_system=self.system, grade_label=label, min_percentage=Decimal(str(low)),
                max_percentage=Decimal(str(high)), aggregate_points=points, is_pass=passing,
            )
        self.exam = AssessmentCategory.objects.get(short_name='EX')
        self.maths_exam = Assignment.objects.create(
            class_assigned=self.b4, assessment_category=self.exam, subject=self.maths, term=self.term,
            name='Exam', points_possible=100, date=date(2025, 11, 1),
        )
        # English is taught in B4, but nothing has been marked yet.
        self.english = Subject.objects.create(name='English', short_name='ENG')
        cs = ClassSubject.objects.create(class_assigned=self.b4, subject=self.english)
        StudentSubjectEnrollment.objects.update_or_create(
            student=self.esi, class_subject=cs, defaults={'is_active': True},
        )
        Assignment.objects.create(
            class_assigned=self.b4, assessment_category=self.exam, subject=self.english, term=self.term,
            name='Exam', points_possible=100, date=date(2025, 11, 2),
        )
        self._login(self.admin)

    def _calculate(self):
        response = self.client.post(reverse('gradebook:calculate_class', args=[self.b4.pk]), HTTP_HX_REQUEST='true')
        self.assertEqual(response.status_code, 204, response.content[:300])

    def _save(self, points='85'):
        response = self.client.post(reverse('gradebook:score_save'), {
            'student_id': self.esi.pk, 'assignment_id': self.maths_exam.pk, 'points': points,
        }, HTTP_HX_REQUEST='true')
        self.assertNotIn('scoreError', response.get('HX-Trigger', ''))

    def _out_of_date(self):
        response = self.client.get(reverse('gradebook:reports') + f'?class={self.b4.pk}')
        self.assertEqual(response.status_code, 200)
        return response.context['needs_recalculation']



class GradebookReviewFixTests(ReviewFixTestCase):
    """
    From the gradebook review: a subject with nothing marked gets no grade
    (not 0% and an F), and report cards say when they're out of date.
    """

    def test_unmarked_subject_gets_no_grade_and_is_left_out(self):
        self._save('85')
        self._calculate()

        english = SubjectTermGrade.objects.get(student=self.esi, subject=self.english, term=self.term)
        self.assertIsNone(english.total_score)
        self.assertEqual(english.grade, '')
        self.assertIsNone(english.position)
        report = TermReport.objects.get(student=self.esi, term=self.term)
        self.assertEqual(report.subjects_taken, 1)
        self.assertEqual(report.subjects_failed, 0)
        self.assertEqual(report.average, Decimal('85.00'))

    def test_clearing_the_only_score_clears_grade_and_report(self):
        self._save('85')
        self._calculate()
        self._save('')
        maths = SubjectTermGrade.objects.get(student=self.esi, subject=self.maths, term=self.term)
        self.assertIsNone(maths.total_score)
        self.assertEqual(maths.grade, '')

        self._calculate()
        report = TermReport.objects.get(student=self.esi, term=self.term)
        self.assertEqual(report.subjects_taken, 0)
        self.assertEqual(report.average, Decimal('0'))
        self.assertIsNone(report.position)
        self.assertIsNone(report.aggregate)

    def test_reports_say_when_out_of_date(self):
        self.assertFalse(self._out_of_date())  # nothing calculated or changed yet
        self._save('85')
        self._calculate()
        self.assertFalse(self._out_of_date())

        self._save('60')
        self.assertTrue(self._out_of_date())
        response = self.client.get(reverse('gradebook:reports') + f'?class={self.b4.pk}')
        self.assertContains(response, 'These report cards are out of date')

        self._calculate()
        self.assertFalse(self._out_of_date())

    def test_changing_a_tests_marks_or_a_grade_scale_marks_reports_out_of_date(self):
        self._save('85')
        self._calculate()
        self.client.post(reverse('gradebook:assignment_edit', args=[self.maths_exam.pk]), {'points_possible': '90'})
        self.maths_exam.refresh_from_db()
        self.assertEqual(self.maths_exam.points_possible, 90)
        self.assertTrue(self._out_of_date())

        self._calculate()
        GradeScale.objects.filter(grading_system=self.system, grade_label='1').update(min_percentage=90)
        self.assertFalse(self._out_of_date())  # .update() skips signals; saving does not
        scale = GradeScale.objects.get(grading_system=self.system, grade_label='1')
        scale.save()
        self.assertTrue(self._out_of_date())

    def test_another_class_is_not_marked(self):
        ClassTermCalculation.objects.all().delete()  # setUp's grade scales mark every class
        self._save('85')
        self._calculate()
        self.assertFalse(
            ClassTermCalculation.objects.filter(class_assigned=self.b5, term=self.term, changed_at__isnull=False).exists()
        )


class TermClassAndLastTermTests(ReviewFixTestCase):
    """
    Promotion is decided in the year's last term, however many there are;
    analytics, transcripts and sending on lock use the class a student was
    in that term, not today.
    """

    def test_semesters_last_one_is_the_last_term(self):
        self.assertFalse(self.term.is_last_of_year)
        self.assertTrue(self.later_term.is_last_of_year)  # two-semester year

    def test_promotion_decided_in_the_last_semester(self):
        self._save('85')
        self._calculate()
        self.assertIsNone(TermReport.objects.get(student=self.esi, term=self.term).promoted)

        self.later_term.delete()  # now the year's last semester
        self._calculate()
        self.assertIsNotNone(TermReport.objects.get(student=self.esi, term=self.term).promoted)

    def test_analytics_count_a_class_after_promotion(self):
        self._save('85')
        self._calculate()
        # Esi is promoted out of B4 to B5.
        Enrollment.objects.filter(student=self.esi, academic_year=self.this_year).update(
            status=Enrollment.Status.PROMOTED,
        )
        Student.objects.filter(pk=self.esi.pk).update(current_class=self.b5)

        response = self.client.get(reverse('gradebook:analytics_class', args=[self.b4.pk]))
        self.assertEqual(response.context['total_students'], 1)
        response = self.client.get(reverse('gradebook:analytics_overview'))
        names = [s['class'].name for s in response.context['class_stats']]
        self.assertIn(self.b4.name, names)
        self.assertNotIn(self.b5.name, names)

    def test_form_teacher_sees_a_graduated_students_transcript(self):
        Class.objects.filter(pk=self.b4.pk).update(class_teacher=self.teacher)
        Enrollment.objects.filter(student=self.esi).update(status=Enrollment.Status.GRADUATED)
        Student.objects.filter(pk=self.esi.pk).update(current_class=None, status=Student.Status.GRADUATED)
        self._login(self.teacher_user)
        response = self.client.get(reverse('gradebook:transcript', args=[self.esi.pk]))
        self.assertEqual(response.status_code, 200)

    def test_locking_sends_a_class_whose_students_were_promoted(self):
        from unittest import mock

        from core.models import SchoolSettings

        settings_obj = SchoolSettings.load()
        settings_obj.auto_distribute_on_lock = True
        settings_obj.save()
        # Everyone in B4 has moved on; B5 had nobody this term before them.
        Enrollment.objects.filter(student=self.esi, academic_year=self.this_year).update(
            status=Enrollment.Status.PROMOTED, exit_date=self.term.end_date,
        )
        Student.objects.filter(pk=self.esi.pk).update(current_class=self.b5)
        with mock.patch('gradebook.tasks.distribute_bulk_reports.delay') as send:
            self.client.post(reverse('gradebook:toggle_lock', args=[self.term.pk]))
        sent = {call.args[0] for call in send.call_args_list}
        self.assertIn(self.b4.pk, sent)


class TestsBelongToAClassTests(PastTermTestCase):
    """Each class has its own tests: shown, limited and changed per class."""

    def setUp(self):
        super().setUp()
        self.exam = AssessmentCategory.objects.get(short_name='EX')
        self.b4_test = Assignment.objects.create(
            class_assigned=self.b4, assessment_category=self.exam, subject=self.maths, term=self.term,
            name='EX (Oct 01)', points_possible=50, date=date(2025, 10, 1),
        )
        self.b5_test = Assignment.objects.create(
            class_assigned=self.b5, assessment_category=self.exam, subject=self.maths, term=self.term,
            name='EX (Oct 01)', points_possible=100, date=date(2025, 10, 1),
        )

    def test_each_sheet_shows_only_its_own_tests(self):
        self._login(self.admin)
        response = self.client.get(reverse('gradebook:score_entry_form', args=[self.b4.pk, self.maths.pk]))
        self.assertEqual(response.context['assignments'], [self.b4_test])
        self._login(self.teacher_user)
        response = self.client.get(reverse('core:enter_scores', args=[self.b4.pk, self.maths.pk]))
        self.assertEqual(response.context['assignments'], [self.b4_test])

    def test_a_score_cannot_go_on_another_classs_test(self):
        self._login(self.admin)
        response = self.client.post(reverse('gradebook:score_save'), {
            'student_id': self.esi.pk, 'assignment_id': self.b5_test.pk, 'points': '40',
        }, HTTP_HX_REQUEST='true')
        self.assertIn('not_enrolled', response['HX-Trigger'])
        self.assertFalse(Score.objects.filter(student=self.esi).exists())

        self.client.post(reverse('gradebook:score_save'), {
            'student_id': self.esi.pk, 'assignment_id': self.b4_test.pk, 'points': '40',
        }, HTTP_HX_REQUEST='true')
        self.assertTrue(Score.objects.filter(student=self.esi, assignment=self.b4_test).exists())

    def test_teacher_changes_only_their_own_classs_tests(self):
        self._login(self.teacher_user)  # teaches B4 Maths, not B5
        response = self.client.post(
            reverse('gradebook:assignment_edit', args=[self.b5_test.pk]), {'points_possible': '20'},
        )
        self.assertIn('not assigned to teach', response['HX-Trigger'])
        self.b5_test.refresh_from_db()
        self.assertEqual(self.b5_test.points_possible, 100)

        self.client.post(reverse('gradebook:assignment_edit', args=[self.b4_test.pk]), {'points_possible': '60'})
        self.b4_test.refresh_from_db()
        self.assertEqual(self.b4_test.points_possible, 60)

    def test_changing_a_test_marks_only_its_class_out_of_date(self):
        from gradebook.models import ClassTermCalculation

        ClassTermCalculation.objects.all().delete()
        self._login(self.admin)
        self.client.post(reverse('gradebook:assignment_edit', args=[self.b4_test.pk]), {'points_possible': '60'})
        changed = set(ClassTermCalculation.objects.filter(changed_at__isnull=False).values_list('class_assigned', flat=True))
        self.assertEqual(changed, {self.b4.pk})

    def test_sheet_groups_by_category_and_matches_the_grade(self):
        AssessmentCategory.objects.filter(pk=self.exam.pk).update(percentage=70)
        ca = AssessmentCategory.objects.create(
            name='Class Assessment', short_name='CA', percentage=30, max_assessments=0, order=0,
        )
        quiz = Assignment.objects.create(
            class_assigned=self.b4, assessment_category=ca, subject=self.maths, term=self.term,
            name='Quiz 1', points_possible=10, date=date(2025, 9, 20),
        )
        Assignment.objects.create(
            class_assigned=self.b4, assessment_category=ca, subject=self.maths, term=self.term,
            name='Quiz 2', points_possible=20, date=date(2025, 9, 27),
        )
        Score.objects.create(student=self.esi, assignment=quiz, points=8)
        Score.objects.create(student=self.esi, assignment=self.b4_test, points=35)  # out of 50

        self._login(self.teacher_user)
        response = self.client.get(reverse('core:enter_scores', args=[self.b4.pk, self.maths.pk]))
        sheet = response.context['sheet']
        self.assertEqual([g['category'].short_name for g in sheet['groups']], ['CA', 'EX'])
        self.assertEqual([t.name for t in sheet['groups'][0]['tests']], ['Quiz 1', 'Quiz 2'])
        (row,) = sheet['rows']
        # CA: 8 of 10 marked so far (Quiz 2 blank) = 80% of 30; exam 35/50 = 70% of 70
        self.assertEqual([g['result'] for g in row['groups']], [Decimal('24.0'), Decimal('49.0')])
        self.assertEqual(row['total'], Decimal('73.00'))
        self.assertEqual(sheet['missing'], 1)
        grade = SubjectTermGrade.objects.get(student=self.esi, subject=self.maths, term=self.term)
        self.assertEqual(grade.total_score, row['total'])
        self.assertContains(response, 'data-result data-category')

    def test_one_student_views_show_results_and_total(self):
        Score.objects.create(student=self.esi, assignment=self.b4_test, points=40)  # 40/50 of 100% = 80
        self._login(self.teacher_user)
        response = self.client.get(
            reverse('core:enter_scores', args=[self.b4.pk, self.maths.pk]) + f'?view=student&student_id={self.esi.pk}'
        )
        self.assertEqual(response.context['current_row']['total'], Decimal('80.00'))
        self.assertContains(response, 'Total so far')
        self.assertContains(response, 'data-category="%s"' % self.exam.pk)

        self._login(self.admin)
        response = self.client.get(
            reverse('gradebook:score_entry_student', args=[self.b4.pk, self.maths.pk, self.esi.pk])
        )
        self.assertContains(response, 'Total so far')
        self.assertContains(response, '80.0')

    def test_dashboards_count_each_classs_own_tests(self):
        from gradebook.utils import marking_grid

        Score.objects.create(student=self.esi, assignment=self.b4_test, points=40)
        grid = marking_grid(self.term)
        b4_row = next(r for r in grid['rows'] if r['class'] == self.b4)
        (cell,) = [c for c in b4_row['cells'] if c]
        self.assertEqual((cell['tests'], cell['entered'], cell['expected'], cell['percent']), (1, 1, 1, 100))

        self._login(self.admin)
        response = self.client.get(reverse('gradebook:index'))
        self.assertContains(response, 'Show all subjects at once')

        self._login(self.teacher_user)
        response = self.client.get(reverse('core:my_grading'))
        (item,) = response.context['class_data']
        self.assertEqual((item['assignments'], item['missing'], item['progress']), (1, 0, 100))
        exam = next(c for c in item['categories'] if c['category'] == self.exam)
        self.assertEqual(exam['count'], 1)

    def test_teacher_going_back_to_gradebook_lands_on_their_grading_page(self):
        """Report cards' back arrow leads to the Gradebook page, which is the admin's."""
        self._login(self.teacher_user)
        response = self.client.get(reverse('gradebook:index'))
        self.assertRedirects(response, reverse('core:my_grading'), fetch_redirect_response=False)
        followed = self.client.get(reverse('gradebook:index'), follow=True)
        self.assertNotContains(followed, 'You do not have permission')
        htmx = self.client.get(reverse('gradebook:index'), HTTP_HX_REQUEST='true')
        self.assertIn(reverse('core:my_grading'), htmx['HX-Location'])

    def test_gradebook_page_says_what_is_still_to_do(self):
        from gradebook.utils import marks_overview

        # Yaw is in B5 but takes no subject: no marks expected, no report card
        yaw = Student.objects.create(
            first_name='Yaw', last_name='Darko', admission_number='S-9', date_of_birth=date(2016, 1, 1),
            admission_date=date(2025, 9, 1), current_class=self.b5, status=Student.Status.ACTIVE,
        )
        Enrollment.objects.create(student=yaw, academic_year=self.this_year, class_assigned=self.b5,
                                  status=Enrollment.Status.ACTIVE, entry_date=self.this_year.start_date)

        o = marks_overview(self.term)
        self.assertEqual((o['classes_done'], o['classes_total'], o['all_in']), (0, 2, False))
        self.assertEqual([(t['class'], t['subject'], t['teacher'], t['missing']) for t in o['todo']],
                         [(self.b4, self.maths, self.teacher, 1), (self.b5, self.maths, None, 1)])
        self.assertEqual([(n['class'], n['count']) for n in o['no_subjects']], [(self.b5, 1)])

        self._login(self.admin)
        page = self.client.get(reverse('gradebook:index'))
        self.assertContains(page, '<strong>0 of 2</strong> classes have all their marks in', html=False)
        self.assertContains(page, 'Ama Mensah')
        self.assertContains(page, '(no teacher set)')
        self.assertContains(page, f'{self.b5.name} (1)')
        self.assertContains(page, 'Show all subjects at once')
        for gone in ('Score Entry Progress', 'Recent Activity', 'Assign.'):
            self.assertNotContains(page, gone)

        Score.objects.create(student=self.esi, assignment=self.b4_test, points=40)
        Score.objects.create(student=self.kofi, assignment=self.b5_test, points=60)
        o = marks_overview(self.term)
        self.assertEqual((o['classes_done'], o['todo'], o['all_in']), (2, [], False))  # Yaw still

        StudentSubjectEnrollment.objects.create(student=yaw, class_subject=self.cs_b5, is_active=True)
        Score.objects.create(student=yaw, assignment=self.b5_test, points=50)
        self.assertTrue(marks_overview(self.term)['all_in'])
        page = self.client.get(reverse('gradebook:index'))
        self.assertContains(page, 'All the marks are in, for every class.')
        self.assertContains(page, 'Calculate grades')

    # ---- Category setup in plain language ----

    def _category_post(self, **overrides):
        data = {'name': 'Class Test', 'short_name': 'ct', 'category_type': 'CLASS_SCORE', 'percentage': '0',
                'tests': 'up_to', 'tests_limit': '4', 'default_max_marks': '20'}
        data.update(overrides)
        return data

    def test_category_form_saves_plain_answers(self):
        self._login(self.admin)
        response = self.client.get(reverse('gradebook:category_create'))
        self.assertContains(response, 'Share of the final 100 marks')

        response = self.client.post(reverse('gradebook:category_create'), self._category_post())
        self.assertEqual(response.status_code, 204)
        added = AssessmentCategory.objects.get(short_name='CT')
        self.assertEqual((added.max_assessments, added.default_max_marks), (4, Decimal('20')))
        self.assertGreater(added.order, self.exam.order)  # goes to the end

        # Changing it keeps its place; "Just one" and "As many as needed"
        self.exam.refresh_from_db()
        place = self.exam.order
        self.client.post(reverse('gradebook:category_edit', args=[self.exam.pk]), self._category_post(
            name='Exam', short_name='EX', percentage=str(self.exam.percentage), tests='one',
            default_max_marks='', is_active='on'))
        self.exam.refresh_from_db()
        self.assertEqual((self.exam.max_assessments, self.exam.order, self.exam.default_max_marks), (1, place, None))
        self.client.post(reverse('gradebook:category_edit', args=[added.pk]), self._category_post(tests='many', is_active='on'))
        added.refresh_from_db()
        self.assertEqual(added.max_assessments, 0)

    def test_category_form_explains_refusals_and_keeps_answers(self):
        self._login(self.admin)
        others = AssessmentCategory.objects.filter(is_active=True).aggregate(t=models.Sum('percentage'))['t']
        response = self.client.post(reverse('gradebook:category_create'),
                                    self._category_post(percentage=str(101 - others)))
        self.assertContains(response, f'can have at most {100 - others}%')
        self.assertContains(response, 'value="Class Test"')  # answers kept
        response = self.client.post(reverse('gradebook:category_create'), self._category_post(tests_limit='1'))
        self.assertContains(response, '2 or more')
        response = self.client.post(reverse('gradebook:category_create'), self._category_post(category_type=''))
        self.assertContains(response, 'formative (class work) or summative')
        self.assertFalse(AssessmentCategory.objects.filter(short_name='CT').exists())

    def test_categories_move_up_and_down(self):
        self._login(self.admin)
        AssessmentCategory.objects.create(name='Zz Last', short_name='ZZ', percentage=0, order=99)
        first, second = AssessmentCategory.objects.order_by('order', 'name')[:2]
        self.client.post(reverse('gradebook:category_move', args=[second.pk, 'up']))
        self.assertEqual(list(AssessmentCategory.objects.order_by('order', 'name')[:2]), [second, first])

    def test_starting_setups_only_for_a_school_without_categories(self):
        self._login(self.admin)
        url = reverse('gradebook:category_preset')
        before = AssessmentCategory.objects.count()
        self.client.post(url, {'preset': 'ca_exam'})
        self.assertEqual(AssessmentCategory.objects.count(), before)  # has some: refused

        Score.objects.all().delete()
        Assignment.objects.all().delete()
        AssessmentCategory.objects.all().delete()
        response = self.client.get(reverse('gradebook:settings'))
        self.assertContains(response, 'No categories yet')
        self.client.post(url, {'preset': 'detailed'})
        cats = list(AssessmentCategory.objects.order_by('order'))
        self.assertEqual([c.short_name for c in cats], ['CE', 'CT', 'MT', 'EXAM'])
        self.assertEqual(sum(c.percentage for c in cats), 100)
        self.assertEqual([c.max_assessments for c in cats], [0, 0, 1, 1])

    def test_big_sheets_show_one_category_at_a_time(self):
        from gradebook.sheet import TABS_ABOVE_COLUMNS

        url = reverse('core:enter_scores', args=[self.b4.pk, self.maths.pk])
        self._login(self.teacher_user)
        small = self.client.get(url).context['sheet']
        self.assertEqual((small['tabbed'], small['start_view']), (False, 'all'))

        # Enough class work tests to go over the limit, all marked for Esi
        AssessmentCategory.objects.filter(pk=self.exam.pk).update(percentage=70, order=2)
        ca = AssessmentCategory.objects.create(
            name='Class Work', short_name='CW', percentage=30, max_assessments=0, order=1,
        )
        for n in range(TABS_ABOVE_COLUMNS):
            test = Assignment.objects.create(
                class_assigned=self.b4, assessment_category=ca, subject=self.maths, term=self.term,
                name=f'Exercise {n + 1}', points_possible=10, date=date(2025, 9, 20),
            )
            Score.objects.create(student=self.esi, assignment=test, points=5)

        response = self.client.get(url)
        sheet = response.context['sheet']
        self.assertTrue(sheet['tabbed'])
        # Opens on the first category with blanks: the exam, not class work
        self.assertEqual(sheet['start_view'], str(self.exam.pk))
        self.assertEqual([g['missing'] for g in sheet['groups']], [0, 1])
        self.assertContains(response, f'data-tab="{ca.pk}"')
        self.assertContains(response, 'Overview')
        self.assertContains(response, '1 missing')

        Score.objects.create(student=self.esi, assignment=self.b4_test, points=40)
        self.assertEqual(self.client.get(url).context['sheet']['start_view'], 'overview')


class CategoriesChangeBetweenTermsTests(ReviewFixTestCase):
    """
    Categories belong to the school, not a year: a school that used CA + EX
    last year and moves to other categories this year must still get last
    year's report cards exactly as they were calculated.
    """

    def setUp(self):
        super().setUp()
        from core.models import SchoolSettings

        AssessmentCategory.objects.filter(pk=self.exam.pk).update(percentage=70)
        self.ca = AssessmentCategory.objects.create(
            name='Continuous Assessment', short_name='CA', percentage=30, category_type='CLASS_SCORE',
        )
        ca_test = Assignment.objects.create(
            class_assigned=self.b4, assessment_category=self.ca, subject=self.maths, term=self.past_term,
            name='Class test', points_possible=20, date=date(2025, 6, 1),
        )
        Score.objects.create(student=self.kofi, assignment=ca_test, points=15)  # 22.5 of 30
        Score.objects.create(student=self.kofi, assignment=self.past_assignment, points=70)  # 49 of 70
        self._pick(self.past_term)
        self._calculate()
        self.settings = SchoolSettings.load()

    def _past_grade(self):
        return SubjectTermGrade.objects.get(student=self.kofi, subject=self.maths, term=self.past_term)

    def _report(self, view='gradebook:student_report'):
        response = self.client.get(reverse(view, args=[self.kofi.pk]) + f'?term={self.past_term.pk}')
        self.assertEqual(response.status_code, 200)
        (grade,) = response.context['subject_grades']
        return response.context['categories'], grade

    def _move_to_new_categories(self):
        AssessmentCategory.objects.filter(pk__in=[self.ca.pk, self.exam.pk]).update(is_active=False)
        for name, short, weight, kind in (('Class Test', 'CT', 15, 'CLASS_SCORE'),
                                          ('Project Work', 'PW', 15, 'CLASS_SCORE'),
                                          ('End of Term Exams', 'ETE', 70, 'EXAM')):
            AssessmentCategory.objects.create(name=name, short_name=short, percentage=weight, category_type=kind)

    def test_calculation_saves_the_split(self):
        grade = self._past_grade()
        self.assertEqual((grade.class_score, grade.exam_score, grade.total_score),
                         (Decimal('22.50'), Decimal('49.00'), Decimal('71.50')))
        self.assertEqual(grade.class_score + grade.exam_score, grade.total_score)

    def test_old_report_card_unchanged_after_new_categories_and_edits(self):
        Term.objects.filter(pk=self.past_term.pk).update(grades_locked=True)
        self._move_to_new_categories()
        # Even renaming and reweighting the retired one leaves the locked term alone
        AssessmentCategory.objects.filter(pk=self.exam.pk).update(name='Final Paper', percentage=60)

        for view in ('gradebook:student_report', 'gradebook:report_card_print'):
            columns, grade = self._report(view)
            self.assertEqual([(c.short_name, c.percentage) for c in columns], [('Class Score', 30), ('Exam', 70)])
            self.assertEqual(grade.result_scores, {'formative': 22.5, 'summative': 49.0})
            self.assertEqual(grade.total_score, Decimal('71.50'))

        self.settings.rc_score_layout = 'per_category'
        self.settings.save()
        columns, grade = self._report()
        self.assertEqual([(c.name, c.short_name, c.percentage) for c in columns],
                         [('Continuous Assessment', 'CA', 30), ('Exam', 'EX', 70)])
        self.assertEqual(list(grade.result_scores.values()), [22.5, 49.0])

        # Bulk export builds the same columns from the same grades
        from .utils import build_result_columns
        columns = build_result_columns([self._past_grade()], layout='per_category')
        self.assertEqual([c.name for c in columns], ['Continuous Assessment', 'Exam'])

    def test_editing_a_category_used_earlier_warns(self):
        response = self.client.get(reverse('gradebook:category_edit', args=[self.ca.pk]))
        self.assertContains(response, 'Used in Third Term - 2024/2025')
        self.assertContains(response, 'Formative or summative?')
        new = AssessmentCategory.objects.create(name='Group Work', short_name='GW', percentage=0)
        response = self.client.get(reverse('gradebook:category_edit', args=[new.pk]))
        self.assertNotContains(response, 'Used in')

    def test_locked_term_is_not_recalculated(self):
        Term.objects.filter(pk=self.past_term.pk).update(grades_locked=True)
        response = self.client.post(reverse('gradebook:calculate_class', args=[self.b4.pk]), HTTP_HX_REQUEST='true')
        self.assertEqual(response.status_code, 403)

    def test_teachers_cannot_pick_a_retired_category(self):
        self._move_to_new_categories()
        # A test this term in CA, from before it was retired
        Assignment.objects.create(
            class_assigned=self.b4, assessment_category=self.ca, subject=self.maths, term=self.term,
            name='Old quiz', points_possible=10, date=date(2025, 9, 20),
        )
        self._pick(self.term)
        self._login(self.teacher_user)
        response = self.client.get(reverse('gradebook:score_entry_form', args=[self.b4.pk, self.maths.pk]))
        self.assertEqual(response.status_code, 200)
        offered = [str(opt['value']) for opt in response.context['new_assessment_categories']]
        self.assertNotIn(str(self.ca.pk), offered)
        self.assertIn(str(AssessmentCategory.objects.get(short_name='CT').pk), offered)
        body = response.content.decode()
        self.assertNotIn(f"adding = '{self.ca.pk}'", body)  # no + on its column
        self.assertIn('no longer used', body)
        # And the server refuses it anyway
        self.client.post(reverse('gradebook:assignment_create'), {
            'class_id': self.b4.pk, 'subject_id': self.maths.pk, 'category_id': str(self.ca.pk),
            'name': 'Sneaky', 'points_possible': '10', 'date': '2025-10-01',
        }, HTTP_HX_REQUEST='true')
        self.assertFalse(Assignment.objects.filter(name='Sneaky').exists())

    def test_retiring_mid_term_never_takes_a_total_over_100(self):
        self._move_to_new_categories()
        # A CA test from before it was retired, and one in its replacement
        for category, name in ((self.ca, 'Old quiz'), (AssessmentCategory.objects.get(short_name='CT'), 'Test 1')):
            test = Assignment.objects.create(
                class_assigned=self.b4, assessment_category=category, subject=self.maths, term=self.term,
                name=name, points_possible=10, date=date(2025, 10, 1),
            )
            Score.objects.create(student=self.esi, assignment=test, points=10)
        self._save('100')  # the exam
        self._pick(self.term)
        self._calculate()
        grade = SubjectTermGrade.objects.get(student=self.esi, subject=self.maths, term=self.term)
        self.assertLessEqual(grade.total_score, 100)
        self.assertNotIn(str(self.ca.pk), grade.category_scores)
        # The score sheet's totals agree
        response = self.client.get(reverse('gradebook:score_entry_form', args=[self.b4.pk, self.maths.pk]))
        (row,) = [r for r in response.context['sheet']['rows'] if r['student'] == self.esi]
        self.assertLessEqual(row['total'], 100)

    def test_unmarked_category_does_not_break_calculate_scores(self):
        self._move_to_new_categories()
        Assignment.objects.create(
            class_assigned=self.b4, assessment_category=AssessmentCategory.objects.get(short_name='CT'),
            subject=self.maths, term=self.term, name='Test 1', points_possible=10, date=date(2025, 10, 1),
        )
        self._save('85')
        grade = SubjectTermGrade.objects.get(student=self.esi, subject=self.maths, term=self.term)
        self.assertIn('CT', grade.calculate_scores())

    def test_recalculating_counts_retired_categories(self):
        self._move_to_new_categories()
        self._calculate()
        grade = self._past_grade()
        self.assertEqual(grade.total_score, Decimal('71.50'))
        self.assertEqual({e['short_name'] for e in grade.category_scores.values()}, {'CA', 'EX'})

    def test_this_term_shows_its_own_categories(self):
        self._move_to_new_categories()
        test = Assignment.objects.create(
            class_assigned=self.b4, assessment_category=AssessmentCategory.objects.get(short_name='CT'),
            subject=self.maths, term=self.term, name='Test 1', points_possible=10, date=date(2025, 10, 1),
        )
        Score.objects.create(student=self.esi, assignment=test, points=5)
        self._pick(self.term)
        self._calculate()
        self.settings.rc_score_layout = 'per_category'
        self.settings.save()
        response = self.client.get(reverse('gradebook:student_report', args=[self.esi.pk]))
        names = [c.short_name for c in response.context['categories']]
        self.assertIn('CT', names)
        self.assertNotIn('CA', names)

    def test_category_with_tests_but_nothing_marked_is_blank(self):
        self._move_to_new_categories()
        ct = AssessmentCategory.objects.get(short_name='CT')
        Assignment.objects.create(
            class_assigned=self.b4, assessment_category=ct, subject=self.maths, term=self.term,
            name='Test 1', points_possible=10, date=date(2025, 10, 1),
        )
        self._save('85')  # Esi's exam, the only mark
        self._pick(self.term)
        self._calculate()
        grade = SubjectTermGrade.objects.get(student=self.esi, subject=self.maths, term=self.term)
        self.assertIsNone(grade.category_scores[str(ct.pk)]['score'])
        self.assertEqual(grade.class_score + grade.exam_score, grade.total_score)


class CategoryTypeTests(GradebookTenantTestCase):
    """Every category is formative or summative."""

    def test_presets_say_formative_or_summative(self):
        User.objects.create_user(email='admin@school.com', password='pw', is_school_admin=True)
        self.client.login(email='admin@school.com', password='pw')
        self.client.post(reverse('gradebook:category_preset'), {'preset': 'detailed'})
        types = dict(AssessmentCategory.objects.values_list('short_name', 'category_type'))
        self.assertEqual(types, {'CE': 'CLASS_SCORE', 'CT': 'CLASS_SCORE', 'MT': 'CLASS_SCORE', 'EXAM': 'EXAM'})

    def test_type_from_name_keeps_mid_term_exams_formative(self):
        from .models import guess_category_type
        cases = {
            'End of Term Exam': 'EXAM', 'Examination': 'EXAM', 'Final Exam': 'EXAM',
            'Supervised Termly Assessment': 'EXAM', 'Mid-semester Exam': 'CLASS_SCORE',
            'Mid-term Test': 'CLASS_SCORE', 'Midterm Exam': 'CLASS_SCORE', 'Class Test': 'CLASS_SCORE',
            'Group Work': 'CLASS_SCORE', 'Continuous Assessment': 'CLASS_SCORE',
        }
        self.assertEqual({name: guess_category_type(name) for name in cases}, cases)

    def test_code_that_does_not_say_gets_it_from_the_name(self):
        exam = AssessmentCategory.objects.create(name='End of Term Exams', short_name='ETE', percentage=60)
        work = AssessmentCategory.objects.create(name='Project Work', short_name='PW', percentage=40)
        self.assertEqual((exam.category_type, work.category_type), ('EXAM', 'CLASS_SCORE'))

    def test_migration_types_other_categories_and_saved_breakdowns(self):
        import importlib
        from django.apps import apps as django_apps
        from academics.models import Subject as SubjectModel

        migration = importlib.import_module('gradebook.migrations.0025_category_formative_summative')
        test = AssessmentCategory.objects.create(name='Class Test', short_name='CT', percentage=15)
        exam = AssessmentCategory.objects.create(name='End of Term Exams', short_name='ETE', percentage=40)
        AssessmentCategory.objects.filter(pk__in=[test.pk, exam.pk]).update(category_type='OTHER')
        year = AcademicYear.objects.create(name='2025/2026', start_date=date(2025, 9, 1), end_date=date(2026, 7, 31))
        term = Term.objects.create(academic_year=year, name='First Term', term_number=1,
                                   start_date=date(2025, 9, 8), end_date=date(2025, 12, 19))
        student = Student.objects.create(
            first_name='Ama', last_name='Owusu', admission_number='S-9', date_of_birth=date(2015, 1, 1),
            admission_date=date(2022, 9, 1), current_class=self._a_class(), status=Student.Status.ACTIVE,
        )
        grade = SubjectTermGrade.objects.create(
            student=student, subject=SubjectModel.objects.create(name='Science', short_name='SCI'), term=term,
            total_score=Decimal('40.00'),
            category_scores={
                str(test.pk): {'score': 12.0, 'name': 'Class Test', 'short_name': 'CT', 'category_type': 'OTHER'},
                str(exam.pk): {'score': 28.0, 'name': 'End of Term Exams', 'short_name': 'ETE',
                               'category_type': 'OTHER'},
            },
        )

        migration.forwards(django_apps, None)

        test.refresh_from_db()
        exam.refresh_from_db()
        self.assertEqual((test.category_type, exam.category_type), ('CLASS_SCORE', 'EXAM'))
        grade.refresh_from_db()
        self.assertEqual(grade.category_scores[str(exam.pk)]['category_type'], 'EXAM')
        self.assertEqual((grade.class_score, grade.exam_score, grade.total_score),
                         (Decimal('12.00'), Decimal('28.00'), Decimal('40.00')))


class ScoreEntryRoomTests(PastTermTestCase):
    """Score entry on a phone: room for the marks, students told apart."""

    def _entry_page(self, term):
        self._login(self.teacher_user)
        self._pick(term)
        response = self.client.get(reverse('core:enter_scores', args=[self.b4.pk, self.maths.pk]))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_current_term_is_one_line_and_no_student_view_tip(self):
        body = self._entry_page(self.term)
        self.assertIn('id="gradebook-term-bar" class="mb-3 flex', body)  # the one-line term picker
        self.assertNotIn('Back to current term', body)
        self.assertNotIn('Student View is easier', body)

    def test_an_earlier_term_keeps_the_full_bar(self):
        body = self._entry_page(self.past_term)
        self.assertIn('Back to current term', body)
        self.assertIn('View only', body)

    def test_students_shown_with_full_first_name_and_admission_number(self):
        body = self._entry_page(self.term)
        self.assertIn('Owusu, Esi', body)
        self.assertIn('S-2', body)


class ScorePageTestCase(PastTermTestCase):
    """The teacher's score entry page, with one assessment to mark."""

    PHONE = 'Mozilla/5.0 (Linux; Android 14; Pixel 5) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36'
    DESKTOP = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36'

    def setUp(self):
        super().setUp()
        self.test = Assignment.objects.create(
            class_assigned=self.b4, assessment_category=AssessmentCategory.objects.get(short_name='EX'),
            subject=self.maths, term=self.term, name='Class test 1', points_possible=20, date=date(2025, 10, 1),
        )
        self._login(self.teacher_user)
        self._pick(self.term)

    def _page(self, query='', **headers):
        url = reverse('core:enter_scores', args=[self.b4.pk, self.maths.pk]) + query
        response = self.client.get(url, **headers)
        self.assertEqual(response.status_code, 200)
        return response


class MarkATestTests(ScorePageTestCase):
    """Enter marks: the phone way to enter one assessment's marks, book by book."""

    def test_phones_open_in_mark_a_test_and_computers_in_the_table(self):
        self.assertEqual(self._page(HTTP_USER_AGENT=self.PHONE).context['view_mode'], 'test')
        self.assertEqual(self._page(HTTP_SEC_CH_UA_MOBILE='?1').context['view_mode'], 'test')
        self.assertEqual(self._page(HTTP_USER_AGENT=self.DESKTOP).context['view_mode'], 'table')

    def test_the_teachers_pick_is_remembered_and_view_wins(self):
        self.client.cookies['score_layout'] = 'table'
        self.assertEqual(self._page(HTTP_USER_AGENT=self.PHONE).context['view_mode'], 'table')
        self.assertEqual(self._page('?view=test', HTTP_USER_AGENT=self.DESKTOP).context['view_mode'], 'test')
        self.client.cookies['score_layout'] = 'student'  # not remembered: only for one student at a time
        self.assertEqual(self._page(HTTP_USER_AGENT=self.DESKTOP).context['view_mode'], 'table')

    def test_one_mark_box_per_student_per_test_saving_as_the_table_does(self):
        response = self._page('?view=test')
        body = response.content.decode()
        self.assertIn('data-mark-test', body)
        self.assertIn('Find a student', body)
        boxes = body.count('class="input input-bordered w-24 h-12 px-2 text-center text-lg font-bold score-input')
        self.assertEqual(boxes, len(response.context['sheet']['rows']) * len(response.context['assignments']))
        self.assertIn(f'data-assignment="{self.test.pk}"', body)
        self.assertIn(reverse('gradebook:score_save'), body)
        # Rows can be found by any name or the admission number
        self.assertIn('data-find="esi owusu s-2"', body)

    def test_by_test_lists_every_student_with_their_mark(self):
        Score.objects.create(student=self.esi, assignment=self.test, points=15)
        sheet = self._page('?view=test').context['sheet']
        (item,) = [t for t in sheet['by_test'] if t['test'] == self.test]
        self.assertEqual(item['marked'], 1)
        self.assertEqual({m['student'].first_name: m['points'] for m in item['marks']}, {'Esi': Decimal('15')})

    def test_view_only_term_has_no_find_box_or_saving(self):
        body = self._page('?view=test').content.decode()
        self.assertIn('Find a student', body)
        self.term.grades_locked = True
        self.term.save()
        body = self._page('?view=test').content.decode()
        self.assertNotIn('Find a student', body)
        self.assertNotIn(reverse('gradebook:score_save'), body)


class OneScorePageTests(ScorePageTestCase):
    """The entry page: two tabs in words, one student's card from a name."""

    def test_two_tabs_in_words_and_no_icon_switcher(self):
        body = self._page('?view=test').content.decode()
        self.assertIn('Enter marks', body)
        self.assertIn('All marks', body)
        self.assertNotIn('aria-label="Show marks as"', body)
        self.assertEqual(body.count('role="tab"'), 2)

    def test_menu_in_plain_words_without_csv(self):
        body = self._page('?view=table').content.decode()
        self.assertIn('Download marks (Excel)', body)
        self.assertIn('Upload marks from Excel', body)
        self.assertIn('History of changes', body)
        self.assertNotIn('Export CSV', body)

    def test_tapping_a_name_opens_their_card_under_all_marks(self):
        url = reverse('core:enter_scores', args=[self.b4.pk, self.maths.pk])
        body = self._page('?view=table').content.decode()
        self.assertIn(f'{url}?view=student&amp;student_id={self.esi.pk}', body)

        response = self._page(f'?view=student&student_id={self.esi.pk}')
        self.assertEqual(response.context['card_student'], self.esi)
        self.assertEqual(response.context['card_back_url'], f'{url}?view=table')
        body = response.content.decode()
        self.assertIn('Student 1 of', body)
        self.assertIn('Marks entered for', body)
        self.assertIn('</span> of 1 assessment', body)
        self.assertIn('tab-active', body.split('All marks')[0][-400:])  # All marks is the open tab

    def test_admins_page_has_the_same_tabs_and_card(self):
        url = reverse('gradebook:score_entry_form', args=[self.b4.pk, self.maths.pk])
        body = self.client.get(url + '?view=test').content.decode()
        self.assertIn('Enter marks', body)
        self.assertIn('data-mark-test', body)
        response = self.client.get(reverse('gradebook:score_entry_student', args=[self.b4.pk, self.maths.pk, self.esi.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['card_back_url'], url + '?view=table')
        self.assertIn('id="student-score-view"', response.content.decode())


class AdminScorePageTests(PastTermTestCase):
    """The admin's score page looks and works like the teacher's."""

    def setUp(self):
        super().setUp()
        self._login(self.admin)
        self._pick(self.term)

    def test_a_link_to_a_class_opens_the_whole_page_with_it_picked(self):
        url = reverse('gradebook:score_entry_form', args=[self.b4.pk, self.maths.pk])
        response = self.client.get(url + '?view=table')
        body = response.content.decode()
        self.assertTemplateUsed(response, 'gradebook/score_entry.html')
        self.assertEqual((response.context['picked_class'], response.context['picked_subject']), (self.b4.pk, self.maths.pk))
        self.assertIn('id="class-select"', body)
        self.assertIn('id="gradebook-term"', body)
        self.assertIn('All marks', body)

    def test_the_page_asking_for_marks_gets_only_the_marks(self):
        url = reverse('gradebook:score_entry_form', args=[self.b4.pk, self.maths.pk])
        response = self.client.get(url, HTTP_HX_REQUEST='true')
        self.assertTemplateNotUsed(response, 'gradebook/score_entry.html')
        self.assertNotIn('id="class-select"', response.content.decode())

    def test_lock_is_in_the_menu_not_a_button_on_the_page(self):
        body = self.client.get(reverse('gradebook:score_entry')).content.decode()
        self.assertIn('Lock marks for', body)
        self.assertIn('id="modal_grade_lock"', body)
        self.assertNotIn('Lock Grades', body)
        self.assertNotIn('Grades Open', body)

    def test_term_list_is_a_solid_select(self):
        body = self.client.get(reverse('gradebook:score_entry')).content.decode()
        self.assertNotIn('select-ghost', body)
        self.assertIn('bg-base-100 font-medium', body)


class OneClassListTests(PastTermTestCase):
    """
    The attendance register and the gradebook read one class list
    (students.rosters): anyone on the register on a day of a term is in that
    term's gradebook and nobody else is. A student who leaves part-way stays
    on that term's lists (the register up to their last day) and is on
    neither from the next term.
    """

    def _term_days(self, term):
        day = term.start_date
        while day <= term.end_date:
            yield day
            day += timedelta(days=1)

    def _assert_register_matches_gradebook(self, term, class_obj):
        from gradebook.term_scope import scope_for_term
        from students.rosters import students_in_class

        on_register = set()
        for day in self._term_days(term):
            on_register |= set(students_in_class(class_obj, day).values_list('pk', flat=True))
        in_gradebook = set(scope_for_term(term).students(class_obj).values_list('pk', flat=True))
        self.assertEqual(on_register, in_gradebook, f'{class_obj} in {term}')

    def _esi_leaves(self, last_day):
        from students import enrollment as records
        error = records.record_leaving(self.esi, Enrollment.ExitType.DROPPED_OUT, last_day)
        self.assertIsNone(error)
        self.esi.refresh_from_db()

    def test_register_and_gradebook_agree(self):
        self._esi_leaves(date(2025, 10, 15))
        for term in (self.past_term, self.term, self.later_term):
            for class_obj in (self.b4, self.b5):
                self._assert_register_matches_gradebook(term, class_obj)

    def test_leaver_stays_on_the_term_they_left_in(self):
        from gradebook.term_scope import scope_for_term
        from students.rosters import students_in_class

        self._esi_leaves(date(2025, 10, 15))
        scope = scope_for_term(self.term)
        self.assertIn(self.esi, scope.students(self.b4))
        self.assertIn(self.esi, scope.subject_students(self.cs_b4))
        self.assertIn(self.esi, students_in_class(self.b4, date(2025, 10, 15)))
        self.assertNotIn(self.esi, students_in_class(self.b4, date(2025, 10, 16)))
        self.assertEqual(scope.class_of(self.esi), self.b4)

        self._login(self.admin)
        self.assertIn('Esi', self._sheet_names(self.b4))

    def test_leaver_is_gone_from_the_next_term(self):
        from gradebook.term_scope import scope_for_term

        self._esi_leaves(date(2025, 12, 19))
        self.assertIn(self.esi, scope_for_term(self.term).students(self.b4))
        self.assertNotIn(self.esi, scope_for_term(self.later_term).students(self.b4))
