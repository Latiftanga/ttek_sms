from decimal import Decimal
from datetime import date

from django.test import TestCase
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from core.testing import SchoolTestCase

from core.models import (
    AcademicYear, Term, SchoolSettings,
    SchoolHoliday, HolidayCategory,
    DocumentVerification, generate_verification_code, hex_to_oklch_values,
)

User = get_user_model()


class HexToOklchTests(TestCase):
    """Tests for the hex_to_oklch_values color conversion utility."""

    def test_black(self):
        result = hex_to_oklch_values('#000000')
        self.assertTrue(result.startswith('0%'))

    def test_white(self):
        result = hex_to_oklch_values('#ffffff')
        self.assertTrue(result.startswith('100%'))

    def test_without_hash(self):
        """Hex value without leading # should still work."""
        result = hex_to_oklch_values('ff0000')
        self.assertIn('%', result)

    def test_returns_three_parts(self):
        """Result should be 'L% C H' format."""
        result = hex_to_oklch_values('#3366cc')
        parts = result.split()
        self.assertEqual(len(parts), 3)
        self.assertTrue(parts[0].endswith('%'))

    def test_known_color(self):
        """Pure red should have non-zero chroma and hue."""
        result = hex_to_oklch_values('#ff0000')
        parts = result.split()
        chroma = float(parts[1])
        self.assertGreater(chroma, 0)


class GenerateVerificationCodeTests(TestCase):
    """Tests for verification code generation."""

    def test_length(self):
        code = generate_verification_code()
        self.assertEqual(len(code), 12)

    def test_uppercase(self):
        code = generate_verification_code()
        self.assertEqual(code, code.upper())

    def test_uniqueness(self):
        codes = {generate_verification_code() for _ in range(50)}
        self.assertEqual(len(codes), 50)


class AcademicYearModelTests(SchoolTestCase):
    """Tests for the AcademicYear model."""

    def _create_year(self, **kwargs):
        defaults = {
            'name': '2024/2025 Academic Year',
            'start_date': date(2024, 9, 1),
            'end_date': date(2025, 7, 31),
            'is_current': False,
        }
        defaults.update(kwargs)
        return AcademicYear.objects.create(**defaults)

    def test_create_academic_year(self):
        ay = self._create_year()
        self.assertEqual(str(ay), '2024/2025 Academic Year')

    def test_end_date_must_be_after_start_date(self):
        with self.assertRaises(ValidationError):
            self._create_year(
                start_date=date(2025, 7, 31),
                end_date=date(2024, 9, 1),
            )

    def test_max_span_two_years(self):
        with self.assertRaises(ValidationError):
            self._create_year(
                start_date=date(2024, 1, 1),
                end_date=date(2027, 1, 1),
            )

    def test_only_one_current(self):
        ay1 = self._create_year(is_current=True)
        ay2 = self._create_year(
            name='2025/2026',
            start_date=date(2025, 9, 1),
            end_date=date(2026, 7, 31),
            is_current=True,
        )
        ay1.refresh_from_db()
        self.assertFalse(ay1.is_current)
        self.assertTrue(ay2.is_current)

    def test_get_current(self):
        self._create_year(is_current=True)
        current = AcademicYear.get_current()
        self.assertIsNotNone(current)
        self.assertTrue(current.is_current)

    def test_get_current_none(self):
        cache.clear()
        current = AcademicYear.get_current()
        self.assertIsNone(current)


class TermModelTests(SchoolTestCase):
    """Tests for the Term model."""

    def setUp(self):
        self.ay = AcademicYear.objects.create(
            name='2024/2025',
            start_date=date(2024, 9, 1),
            end_date=date(2025, 7, 31),
            is_current=True,
        )

    def _create_term(self, **kwargs):
        defaults = {
            'academic_year': self.ay,
            'name': 'First Term',
            'term_number': 1,
            'start_date': date(2024, 9, 1),
            'end_date': date(2024, 12, 20),
            'is_current': False,
        }
        defaults.update(kwargs)
        return Term.objects.create(**defaults)

    def test_create_term(self):
        term = self._create_term()
        self.assertEqual(str(term), 'First Term - 2024/2025')

    def test_end_date_must_be_after_start_date(self):
        with self.assertRaises(ValidationError):
            self._create_term(
                start_date=date(2024, 12, 20),
                end_date=date(2024, 9, 1),
            )

    def test_term_dates_within_academic_year(self):
        with self.assertRaises(ValidationError):
            self._create_term(
                start_date=date(2024, 8, 1),  # Before AY start
                end_date=date(2024, 12, 20),
            )

    def test_term_end_after_academic_year(self):
        with self.assertRaises(ValidationError):
            self._create_term(
                start_date=date(2025, 4, 1),
                end_date=date(2025, 8, 31),  # After AY end
            )

    def test_only_one_current_term(self):
        t1 = self._create_term(is_current=True)
        t2 = self._create_term(
            name='Second Term',
            term_number=2,
            start_date=date(2025, 1, 6),
            end_date=date(2025, 4, 15),
            is_current=True,
        )
        t1.refresh_from_db()
        self.assertFalse(t1.is_current)
        self.assertTrue(t2.is_current)

    def test_get_current(self):
        self._create_term(is_current=True)
        current = Term.get_current()
        self.assertIsNotNone(current)
        self.assertTrue(current.is_current)

    def test_lock_grades(self):
        term = self._create_term()
        user = User.objects.create_user(email='admin@test.com', password='pass')
        term.lock_grades(user)
        term.refresh_from_db()
        self.assertTrue(term.grades_locked)
        self.assertIsNotNone(term.grades_locked_at)
        self.assertEqual(term.grades_locked_by, user)

    def test_unlock_grades(self):
        term = self._create_term()
        user = User.objects.create_user(email='admin@test.com', password='pass')
        term.lock_grades(user)
        term.unlock_grades()
        term.refresh_from_db()
        self.assertFalse(term.grades_locked)
        self.assertIsNone(term.grades_locked_at)
        self.assertIsNone(term.grades_locked_by)

    def test_unique_together_academic_year_term_number(self):
        self._create_term(term_number=1)
        with self.assertRaises(ValidationError):  # Term.save() validates first
            self._create_term(name='Another First Term', term_number=1)

    def test_school_days_blank_inherits_global(self):
        cache.clear()
        SchoolSettings.objects.all().delete()
        settings = SchoolSettings.load()
        settings.school_days = '1,2,3,4,5'
        settings.save()

        term = self._create_term()  # school_days left blank
        self.assertEqual(term.school_days_set, {1, 2, 3, 4, 5})
        self.assertTrue(term.is_school_day(1))  # Monday
        self.assertFalse(term.is_school_day(6))  # Saturday

    def test_school_days_custom_overrides_global(self):
        cache.clear()
        SchoolSettings.objects.all().delete()
        settings = SchoolSettings.load()
        settings.school_days = '1,2,3,4,5'
        settings.save()

        term = self._create_term(school_days='1,2,3,4')  # no Friday
        self.assertEqual(term.school_days_set, {1, 2, 3, 4})
        self.assertTrue(term.is_school_day(1))
        self.assertFalse(term.is_school_day(5))  # Friday excluded by override

    def test_school_days_can_include_weekend(self):
        term = self._create_term(school_days='1,2,3,4,5,6')  # adds Saturday
        self.assertTrue(term.is_school_day(6))

    def test_school_days_invalid_value_raises(self):
        with self.assertRaises(ValidationError):
            self._create_term(school_days='not-a-number')

    def test_school_days_out_of_range_raises(self):
        with self.assertRaises(ValidationError):
            self._create_term(school_days='0,8')


class GetValidSchoolDaysTests(SchoolTestCase):
    """Tests for core.utils.is_valid_school_day / get_valid_school_days,
    which resolve a per-term school_days override before falling back to
    the school-wide SchoolSettings default."""

    def setUp(self):
        cache.clear()
        SchoolSettings.objects.all().delete()
        settings = SchoolSettings.load()
        settings.school_days = '1,2,3,4,5'  # Mon-Fri
        settings.save()

        self.ay = AcademicYear.objects.create(
            name='2024/2025',
            start_date=date(2024, 9, 1),
            end_date=date(2025, 7, 31),
            is_current=True,
        )

    def test_falls_back_to_global_when_no_term_covers_range(self):
        from core.utils import get_valid_school_days
        # Aug 5-9, 2024 (Mon-Fri) - before any term exists
        days = get_valid_school_days(date(2024, 8, 5), date(2024, 8, 9))
        self.assertEqual(len(days), 5)

    def test_term_override_excludes_a_global_working_day(self):
        from core.utils import get_valid_school_days
        Term.objects.create(
            academic_year=self.ay, name='First Term', term_number=1,
            start_date=date(2024, 9, 1), end_date=date(2024, 12, 20),
            school_days='1,2,3,4',  # no Friday
        )
        # Sept 2-6, 2024: Mon-Fri
        days = get_valid_school_days(date(2024, 9, 2), date(2024, 9, 6))
        weekdays = {d.isoweekday() for d in days}
        self.assertEqual(weekdays, {1, 2, 3, 4})

    def test_term_override_includes_a_global_non_working_day(self):
        from core.utils import get_valid_school_days
        Term.objects.create(
            academic_year=self.ay, name='First Term', term_number=1,
            start_date=date(2024, 9, 1), end_date=date(2024, 12, 20),
            school_days='1,2,3,4,5,6',  # adds Saturday
        )
        # Sept 2 (Mon) - Sept 7 (Sat), 2024
        days = get_valid_school_days(date(2024, 9, 2), date(2024, 9, 7))
        weekdays = {d.isoweekday() for d in days}
        self.assertIn(6, weekdays)

    def test_range_spanning_two_terms_with_different_patterns(self):
        from core.utils import get_valid_school_days
        Term.objects.create(
            academic_year=self.ay, name='First Term', term_number=1,
            start_date=date(2024, 9, 1), end_date=date(2024, 9, 6),
            school_days='1,2,3,4',  # no Friday
        )
        Term.objects.create(
            academic_year=self.ay, name='Second Term', term_number=2,
            start_date=date(2024, 9, 7), end_date=date(2024, 9, 13),
            school_days='1,2,3,4,5,6,7',  # every day
        )
        # Sept 2 (Mon) through Sept 8 (Sun): first term's Friday (Sept 6) and
        # the weekend before the second term starts (Sept 7-8, which IS
        # inside the second term) should differ.
        days = get_valid_school_days(date(2024, 9, 2), date(2024, 9, 8))
        day_set = set(days)
        self.assertNotIn(date(2024, 9, 6), day_set)  # Friday, excluded by term 1
        self.assertIn(date(2024, 9, 7), day_set)  # Saturday, included by term 2
        self.assertIn(date(2024, 9, 8), day_set)  # Sunday, included by term 2

    def test_is_valid_school_day_hint_not_covering_date_is_ignored(self):
        """A `term` hint that doesn't actually cover the date is safely
        ignored in favor of a fresh lookup - e.g. passing `current_term`
        for a date that belongs to a different, earlier term."""
        from core.utils import is_valid_school_day
        covering_term = Term.objects.create(
            academic_year=self.ay, name='First Term', term_number=1,
            start_date=date(2024, 9, 1), end_date=date(2024, 12, 20),
            school_days='1,2,3,4',  # no Friday
        )
        unrelated_term = Term.objects.create(
            academic_year=self.ay, name='Second Term', term_number=2,
            start_date=date(2025, 1, 6), end_date=date(2025, 4, 15),
            school_days='1,2,3,4,5,6',  # includes Saturday
        )
        friday = date(2024, 9, 6)  # excluded by covering_term, would be a
                                    # school day under unrelated_term's own
                                    # pattern if that hint were used verbatim
        monday = date(2024, 9, 2)  # a school day under both terms' patterns

        # `unrelated_term` doesn't cover `friday` at all, so passing it as a
        # hint must be ignored in favor of looking up the term that actually
        # covers this date (covering_term, which excludes Friday) - not
        # silently answered via the wrong term's pattern (which would wrongly
        # say True, since Friday=5 is in unrelated_term's own school_days).
        self.assertFalse(is_valid_school_day(friday, term=unrelated_term))
        # A hint that DOES cover the date is used directly (no extra lookup).
        self.assertTrue(is_valid_school_day(monday, term=covering_term))


class GetHolidayDatesWithCategoryTests(SchoolTestCase):
    """Tests for core.utils.get_holiday_dates_with_category - the
    breakdown counterpart to get_valid_school_days used to show
    "Public Holidays: 5, Weather Closure: 3" on report cards."""

    def setUp(self):
        cache.clear()
        SchoolSettings.objects.all().delete()
        settings = SchoolSettings.load()
        settings.school_days = '1,2,3,4,5'  # Mon-Fri
        settings.save()
        # These two categories are already seeded by the core migrations
        # (0027_add_holiday_category) for every schema, so get-or-create
        # rather than assume the table starts empty.
        self.public_holiday, _ = HolidayCategory.objects.get_or_create(name='Public Holiday')
        self.weather_closure, _ = HolidayCategory.objects.get_or_create(name='Weather Closure')

    def test_excludes_weekends_and_only_lists_actual_holidays(self):
        from core.utils import get_holiday_dates_with_category
        # Sept 2-8, 2024: Mon-Sun (no term -> falls back to global Mon-Fri).
        # A Saturday holiday shouldn't appear - it was never a school day.
        SchoolHoliday.objects.create(
            name='Weekend Fair', date=date(2024, 9, 7), category=self.public_holiday,
        )
        SchoolHoliday.objects.create(
            name='Founders Day', date=date(2024, 9, 4), category=self.public_holiday,
        )
        breakdown = get_holiday_dates_with_category(date(2024, 9, 2), date(2024, 9, 8))
        self.assertEqual(breakdown, {date(2024, 9, 4): 'Public Holiday'})

    def test_category_is_attached_per_date(self):
        from core.utils import get_holiday_dates_with_category
        SchoolHoliday.objects.create(
            name='Republic Day', date=date(2024, 9, 3), category=self.public_holiday,
        )
        SchoolHoliday.objects.create(
            name='Storm Closure', date=date(2024, 9, 5), category=self.weather_closure,
        )
        breakdown = get_holiday_dates_with_category(date(2024, 9, 2), date(2024, 9, 6))
        self.assertEqual(breakdown, {
            date(2024, 9, 3): 'Public Holiday',
            date(2024, 9, 5): 'Weather Closure',
        })

    def test_recurring_annual_holiday_matched_by_month_day(self):
        from core.utils import get_holiday_dates_with_category
        SchoolHoliday.objects.create(
            name='Independence Day', date=date(2020, 9, 2),
            category=self.public_holiday, recurring_annually=True,
        )
        breakdown = get_holiday_dates_with_category(date(2024, 9, 2), date(2024, 9, 2))
        self.assertEqual(breakdown, {date(2024, 9, 2): 'Public Holiday'})


class SchoolSettingsModelTests(SchoolTestCase):
    """Tests for the SchoolSettings singleton model."""

    def test_load_creates_if_not_exists(self):
        cache.clear()
        SchoolSettings.objects.all().delete()
        settings = SchoolSettings.load()
        self.assertIsNotNone(settings)
        self.assertEqual(SchoolSettings.objects.count(), 1)

    def test_load_returns_existing(self):
        cache.clear()
        SchoolSettings.objects.all().delete()
        s1 = SchoolSettings.load()
        s2 = SchoolSettings.load()
        self.assertEqual(s1.pk, s2.pk)

    def test_singleton_pk_is_always_1(self):
        cache.clear()
        SchoolSettings.objects.all().delete()
        settings = SchoolSettings.load()
        self.assertEqual(settings.pk, 1)

    def test_period_label_term(self):
        settings = SchoolSettings.load()
        settings.academic_period_type = 'term'
        self.assertEqual(settings.period_label, 'Term')
        self.assertEqual(settings.period_label_plural, 'Terms')

    def test_period_label_semester(self):
        settings = SchoolSettings.load()
        settings.academic_period_type = 'semester'
        self.assertEqual(settings.period_label, 'Semester')
        self.assertEqual(settings.period_label_plural, 'Semesters')

    def test_default_values(self):
        cache.clear()
        SchoolSettings.objects.all().delete()
        settings = SchoolSettings.load()
        self.assertEqual(settings.sms_backend, 'console')
        self.assertEqual(settings.email_backend, 'console')
        self.assertFalse(settings.sms_enabled)
        self.assertFalse(settings.email_enabled)
        self.assertFalse(settings.setup_completed)
        self.assertFalse(settings.allow_past_term_attendance)


class DocumentVerificationModelTests(SchoolTestCase):
    """Tests for the DocumentVerification model."""

    def test_create_verification(self):
        doc = DocumentVerification.objects.create(
            document_type=DocumentVerification.DocumentType.REPORT_CARD,
            student_name='John Doe',
            student_admission_number='STU-2024-001',
            document_title='Report Card - Term 1 2024/2025',
        )
        self.assertEqual(len(doc.verification_code), 12)
        self.assertEqual(doc.verification_count, 0)

    def test_record_verification(self):
        doc = DocumentVerification.objects.create(
            document_type=DocumentVerification.DocumentType.TRANSCRIPT,
            student_name='Jane Doe',
            student_admission_number='STU-2024-002',
            document_title='Transcript',
        )
        doc.record_verification()
        doc.refresh_from_db()
        self.assertEqual(doc.verification_count, 1)
        self.assertIsNotNone(doc.last_verified_at)

    def test_record_verification_increments(self):
        doc = DocumentVerification.objects.create(
            document_type=DocumentVerification.DocumentType.STUDENT_PROFILE,
            student_name='Test Student',
            student_admission_number='STU-001',
            document_title='Student Profile',
        )
        doc.record_verification()
        doc.record_verification()
        doc.refresh_from_db()
        self.assertEqual(doc.verification_count, 2)

    def test_str(self):
        doc = DocumentVerification.objects.create(
            document_type=DocumentVerification.DocumentType.REPORT_CARD,
            student_name='Test',
            student_admission_number='STU-001',
            document_title='Report Card',
        )
        self.assertIn(doc.verification_code, str(doc))
        self.assertIn('Report Card', str(doc))


class AcademicSettingsUpdateViewTests(SchoolTestCase):
    """Tests for the settings_update_academic view (Academic Calendar card)."""

    @classmethod
    def setup_tenant(cls, tenant):
        tenant.name = 'Test School'
        tenant.short_name = 'TEST'

    def setUp(self):
        super().setUp()
        from django_tenants.test.client import TenantClient
        cache.clear()  # SchoolSettings.load() caches per-tenant for 24h
        self.addCleanup(cache.clear)
        self.client = TenantClient(self.tenant)
        self.admin_user = User.objects.create_user(
            email='admin@school.com', password='testpass123', is_school_admin=True
        )
        self.client.login(email='admin@school.com', password='testpass123')

    def test_get_not_allowed(self):
        response = self.client.get(reverse('core:settings_update_academic'))
        self.assertEqual(response.status_code, 405)

    def test_enables_past_term_attendance(self):
        response = self.client.post(
            reverse('core:settings_update_academic'),
            {'academic_period_type': 'term', 'allow_past_term_attendance': 'true'},
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(response.status_code, 200)
        settings = SchoolSettings.load()
        self.assertTrue(settings.allow_past_term_attendance)

    def test_disables_past_term_attendance_when_unchecked(self):
        settings = SchoolSettings.load()
        settings.allow_past_term_attendance = True
        settings.save()

        # Unchecked checkboxes aren't sent in the POST body at all.
        response = self.client.post(
            reverse('core:settings_update_academic'),
            {'academic_period_type': 'term'},
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(response.status_code, 200)
        settings.refresh_from_db()
        self.assertFalse(settings.allow_past_term_attendance)


class TermFormSchoolDaysTests(SchoolTestCase):
    """Tests for TermForm's custom school_days field/toggle."""

    def setUp(self):
        self.ay = AcademicYear.objects.create(
            name='2024/2025',
            start_date=date(2024, 9, 1),
            end_date=date(2025, 7, 31),
            is_current=True,
        )

    def _base_data(self, **overrides):
        data = {
            'academic_year': self.ay.pk,
            'name': 'First Term',
            'term_number': 1,
            'start_date': '2024-09-01',
            'end_date': '2024-12-20',
        }
        data.update(overrides)
        return data

    def test_toggle_off_saves_blank_school_days(self):
        from core.forms import TermForm
        form = TermForm(data=self._base_data(school_days=['1', '2', '3']))
        self.assertTrue(form.is_valid(), form.errors)
        term = form.save()
        self.assertEqual(term.school_days, '')

    def test_toggle_on_saves_selected_days(self):
        from core.forms import TermForm
        form = TermForm(data=self._base_data(
            use_custom_school_days='on', school_days=['1', '2', '3', '4'],
        ))
        self.assertTrue(form.is_valid(), form.errors)
        term = form.save()
        self.assertEqual(term.school_days, '1,2,3,4')

    def test_toggle_on_with_no_days_is_invalid_not_a_crash(self):
        from core.forms import TermForm
        form = TermForm(data=self._base_data(use_custom_school_days='on'))
        self.assertFalse(form.is_valid())
        self.assertIn('school_days', form.errors)

    def test_editing_existing_override_prefills_form(self):
        from core.forms import TermForm
        term = Term.objects.create(
            academic_year=self.ay, name='First Term', term_number=1,
            start_date=date(2024, 9, 1), end_date=date(2024, 12, 20),
            school_days='1,3,5',
        )
        form = TermForm(instance=term)
        self.assertTrue(form.fields['use_custom_school_days'].initial)
        self.assertEqual(set(form.fields['school_days'].initial), {'1', '3', '5'})


class WardDetailAttendanceStatsTests(SchoolTestCase):
    """
    core.views.ward_detail's attendance_stats must use the same day-level,
    holiday-aware calculation (compute_term_attendance_stats) as the
    report card - not a raw per-AttendanceRecord count, which would never
    exclude holiday dates and would double-count a per-lesson class's
    multiple records for the same day.
    """

    def setUp(self):
        from django_tenants.test.client import TenantClient
        from academics.models import Class, AttendanceSession, AttendanceRecord
        from students.models import Student, Guardian, StudentGuardian

        cache.clear()  # Term.get_current() caches per-tenant for 1h
        self.addCleanup(cache.clear)
        SchoolSettings.objects.all().delete()
        settings = SchoolSettings.load()
        settings.school_days = '1,2,3,4,5'  # Mon-Fri
        settings.save()

        self.client = TenantClient(self.tenant)

        self.guardian_user = User.objects.create_user(
            email='guardian@school.com', password='testpass123',
        )
        self.client.login(email='guardian@school.com', password='testpass123')

        self.ay = AcademicYear.objects.create(
            name='2024/2025', start_date=date(2024, 9, 1),
            end_date=date(2025, 7, 31), is_current=True,
        )
        self.term = Term.objects.create(
            academic_year=self.ay, name='First Term', term_number=1,
            start_date=date(2024, 9, 2), end_date=date(2024, 9, 13),
            is_current=True,
        )
        self.klass = Class.objects.create(
            level_type='basic', level_number=1, section='A', name='B1A', is_active=True,
        )
        self.student = Student.objects.create(
            first_name='Ama', last_name='Mensah', admission_number='WD-001',
            date_of_birth=date(2015, 1, 1), admission_date=date(2024, 9, 1),
            current_class=self.klass, status=Student.Status.ACTIVE,
        )
        guardian = Guardian.objects.create(
            user=self.guardian_user, full_name='Test Guardian', phone_number='0201234567',
        )
        StudentGuardian.objects.create(student=self.student, guardian=guardian, is_primary=True)

        self.AttendanceSession = AttendanceSession
        self.AttendanceRecord = AttendanceRecord

    def _valid_days(self):
        from core.utils import get_valid_school_days
        return get_valid_school_days(self.term.start_date, self.term.end_date, term=self.term)

    def _ward_grade_with_categories(self):
        """Saved grade over three categories in use and one since retired (with a real 0)."""
        from datetime import date
        from academics.models import Subject
        from core.models import SchoolSettings
        from gradebook.models import AssessmentCategory, Assignment, Score, SubjectTermGrade

        cats = [AssessmentCategory.objects.create(name=n, short_name=sn, percentage=p, order=o)
                for o, (n, sn, p) in enumerate([('Class Exercise', 'CE', 10), ('Mid-term Test', 'MT', 30),
                                                ('End of Term Exam', 'EXAM', 60)], 1)]
        old = AssessmentCategory.objects.create(name='Old Quiz', short_name='OQ', percentage=0,
                                                is_active=False, order=9)
        AssessmentCategory.objects.create(name='Unused', short_name='UN', percentage=0,
                                          is_active=False, order=10)
        maths = Subject.objects.create(name='Mathematics', short_name='MATH')
        midterm = Assignment.objects.create(
            class_assigned=self.klass, assessment_category=cats[1], subject=maths, term=self.term,
            name='Mid-term', points_possible=30, date=date.today())
        Score.objects.create(student=self.student, assignment=midterm, points=0)
        SubjectTermGrade.objects.update_or_create(
            student=self.student, subject=maths, term=self.term,
            defaults={'total_score': Decimal('48'), 'category_scores': {
                str(cats[0].pk): {'score': 8.0}, str(cats[1].pk): {'score': 0.0},
                str(cats[2].pk): {'score': 40.0}, str(old.pk): {'score': 0.0}}},
        )
        return cats, old, SchoolSettings.load()

    def test_results_show_a_column_for_each_category(self):
        cats, old, settings = self._ward_grade_with_categories()
        settings.rc_score_layout = 'per_category'
        settings.save()
        resp = self.client.get(reverse('core:ward_detail', args=[self.student.pk]))
        self.assertEqual([c.name for c in resp.context['categories']],
                         [c.name for c in cats] + [old.name])  # not the unused one
        body = resp.content.decode()
        for name in ('Class Exercise', 'Mid-term Test', 'End of Term Exam', 'Old Quiz'):
            self.assertIn(f'title="{name}', body)
        self.assertNotIn('title="Unused', body)
        self.assertIn('<td class="text-center">0.0</td>', body)  # a real 0 is shown, not "-"
        # Old Quiz's 0 was never marked: "-"
        self.assertEqual(body.count('<td class="text-center">0.0</td>'), 1)

    def test_existing_schools_keep_a_column_per_category(self):
        import importlib
        from django.apps import apps as django_apps
        from core.models import SchoolSettings

        settings = SchoolSettings.load()
        self.assertEqual(settings.rc_score_layout, 'class_exam')  # a new school's default
        migration = importlib.import_module('core.migrations.0031_schoolsettings_rc_score_layout')
        migration.keep_existing_layout(django_apps, None)
        settings.refresh_from_db()
        self.assertEqual(settings.rc_score_layout, 'per_category')

    def test_results_show_class_score_and_exam_by_default(self):
        self._ward_grade_with_categories()
        resp = self.client.get(reverse('core:ward_detail', args=[self.student.pk]))
        columns = resp.context['categories']
        self.assertEqual([(c.short_name, c.percentage) for c in columns], [('Class Score', 40), ('Exam', 60)])
        (grade,) = resp.context['subject_grades']
        self.assertEqual(grade.result_scores, {'formative': 8.0, 'summative': 40.0})

    def test_holiday_dated_record_excluded_from_stats(self):
        """A day later marked a holiday must not count toward present/total,
        even though an AttendanceRecord already exists for it - matching
        how the report card's own total_school_days excludes it."""
        valid_days = self._valid_days()
        holiday_day, normal_day = valid_days[0], valid_days[1]

        for day, status in [(holiday_day, 'P'), (normal_day, 'P')]:
            session = self.AttendanceSession.objects.create(
                class_assigned=self.klass, date=day,
                session_type=self.AttendanceSession.SessionType.DAILY,
            )
            self.AttendanceRecord.objects.create(session=session, student=self.student, status=status)

        category, _ = HolidayCategory.objects.get_or_create(name='Public Holiday')
        SchoolHoliday.objects.create(name='Surprise Closure', date=holiday_day, category=category)

        resp = self.client.get(reverse('core:ward_detail', args=[self.student.pk]))
        self.assertEqual(resp.status_code, 200)
        stats = resp.context['attendance_stats']
        self.assertEqual(stats['present'], 1)  # only normal_day counts
        self.assertEqual(stats['total'], len(valid_days) - 1)

    def test_late_days_counted_within_present_not_as_extra_bucket(self):
        """days_present already includes 'Late' days (best-status-wins) -
        'late' is a supplementary count of how many present days were
        late, not an additional bucket layered on top of present."""
        valid_days = self._valid_days()
        for day, status in zip(valid_days[:4], ['L', 'A', 'E', 'P']):
            session = self.AttendanceSession.objects.create(
                class_assigned=self.klass, date=day,
                session_type=self.AttendanceSession.SessionType.DAILY,
            )
            self.AttendanceRecord.objects.create(session=session, student=self.student, status=status)

        resp = self.client.get(reverse('core:ward_detail', args=[self.student.pk]))
        stats = resp.context['attendance_stats']
        self.assertEqual(stats['present'], 2)  # 'L' and 'P' both count as present
        self.assertEqual(stats['absent'], 1)
        self.assertEqual(stats['excused'], 1)
        self.assertEqual(stats['late'], 1)
        self.assertEqual(stats['total'], len(valid_days))


class _FakeSMTP:
    """Stands in for the SMTP backend: records the login each email went through."""

    sent = []          # (login, message)
    rejected = set()   # logins whose app password no longer works

    def __init__(self, username=None, **kwargs):
        self.username = username

    def send_messages(self, messages):
        from smtplib import SMTPAuthenticationError

        if self.username in self.rejected:
            raise SMTPAuthenticationError(535, b'Username and Password not accepted')
        self.sent.extend((self.username, m) for m in messages)
        return len(messages)


class SchoolEmailSendingTests(SchoolTestCase):
    """
    Schools' email goes out through the platform by default, shown as coming
    from the school; a school's own account (e.g. Gmail) can't silently stop
    email when its app password breaks.
    """

    PLATFORM = {
        'DEFAULT_EMAIL_BACKEND': 'django.core.mail.backends.smtp.EmailBackend',
        'EMAIL_HOST': 'smtp.platform.test',
        'EMAIL_HOST_USER': 'platform-login',
        'DEFAULT_FROM_EMAIL': 'TTEK SMS <noreply@ttek.test>',
    }

    def setUp(self):
        from unittest.mock import patch

        from django.db import connection
        from django.test import override_settings

        cache.clear()
        _FakeSMTP.sent, _FakeSMTP.rejected = [], set()
        smtp = patch('core.email_backend.DjangoSMTPBackend', _FakeSMTP)
        smtp.start()
        self.addCleanup(smtp.stop)
        platform = override_settings(**self.PLATFORM)
        platform.enable()
        self.addCleanup(platform.disable)
        from schools.models import School

        tenant = connection.tenant
        self._saved_tenant = (tenant.name, tenant.short_name, tenant.email)
        tenant.name, tenant.short_name, tenant.email = 'Willgif School', '', 'willgif@gmail.com'
        School.objects.filter(pk=tenant.pk).update(name=tenant.name, short_name='', email=tenant.email)
        self.addCleanup(self._restore_tenant)
        self.admin = User.objects.create_user(email='head@willgif.test', password='x', is_school_admin=True)

    def _restore_tenant(self):
        from django.db import connection
        connection.tenant.name, connection.tenant.short_name, connection.tenant.email = self._saved_tenant

    def _use_own_gmail(self):
        school_settings = SchoolSettings.load()
        school_settings.email_enabled = True
        school_settings.email_backend = 'smtp'
        school_settings.email_host = 'smtp.gmail.com'
        school_settings.email_host_user = 'willgif@gmail.com'
        school_settings.email_host_password = 'app-password'
        school_settings.email_from_address = ''
        school_settings.save()
        cache.clear()

    def _send(self, **kwargs):
        from django.conf import settings
        from django.core.mail import EmailMessage

        from core.email_backend import TenantEmailBackend

        message = EmailMessage('Hi', 'Body', settings.DEFAULT_FROM_EMAIL, ['teacher@x.test'], **kwargs)
        TenantEmailBackend().send_messages([message])
        return message

    def test_platform_sends_as_the_school_with_replies_to_the_school(self):
        message = self._send()

        self.assertEqual(_FakeSMTP.sent[0][0], 'platform-login')
        self.assertEqual(message.from_email, 'Willgif School <noreply@ttek.test>')
        self.assertEqual(message.reply_to, ['willgif@gmail.com'])

    def test_background_tasks_also_send_as_the_school(self):
        from django_tenants.utils import schema_context

        # Celery tasks run inside schema_context, where the tenant is only a stand-in.
        with schema_context(self.tenant.schema_name):
            message = self._send()

        self.assertEqual(message.from_email, 'Willgif School <noreply@ttek.test>')
        self.assertEqual(message.reply_to, ['willgif@gmail.com'])

    def test_explicit_reply_to_is_kept(self):
        message = self._send(reply_to=['office@willgif.test'])
        self.assertEqual(message.reply_to, ['office@willgif.test'])

    def test_own_account_sends_from_its_own_address(self):
        self._use_own_gmail()
        message = self._send()

        self.assertEqual(_FakeSMTP.sent[0][0], 'willgif@gmail.com')
        # Not the platform address: Yahoo and Outlook reject that, Gmail rewrites it.
        self.assertEqual(message.from_email, 'Willgif School <willgif@gmail.com>')

    def test_rejected_own_account_falls_back_to_platform_and_alerts_admins_once(self):
        from core.models import Notification

        self._use_own_gmail()
        _FakeSMTP.rejected.add('willgif@gmail.com')

        first = self._send()
        self._send()

        self.assertEqual([login for login, _ in _FakeSMTP.sent], ['platform-login', 'platform-login'])
        self.assertEqual(first.from_email, 'Willgif School <noreply@ttek.test>')
        self.assertEqual(Notification.objects.filter(user=self.admin).count(), 1)
        self.assertIsNotNone(SchoolSettings.load().own_email_failing_since)

        # Once a new app password works, the warning clears.
        _FakeSMTP.rejected.clear()
        self._send()
        self.assertIsNone(SchoolSettings.load().own_email_failing_since)

    def test_no_fallback_when_testing_the_account(self):
        from smtplib import SMTPAuthenticationError

        from django.core.mail import EmailMessage

        from core.email_backend import TenantEmailBackend

        self._use_own_gmail()
        _FakeSMTP.rejected.add('willgif@gmail.com')

        with self.assertRaises(SMTPAuthenticationError):
            TenantEmailBackend(platform_fallback=False).send_messages([EmailMessage('Hi', 'Body', to=['a@x.test'])])
        self.assertEqual(_FakeSMTP.sent, [])

    def test_settings_card_explains_platform_sending(self):
        from django.template.loader import render_to_string

        html = render_to_string('core/settings/partials/card_email.html', {'school_settings': SchoolSettings.load()})

        self.assertIn('Sent by the system', html)
        self.assertIn('Willgif School &lt;noreply@ttek.test&gt;', html)
        self.assertIn('willgif@gmail.com', html)


class HtmxMessagesMiddlewareTests(TestCase):
    """Django messages queued in an HTMX request reach the page straight away."""

    def _run(self, view, *, htmx=True):
        from django.contrib.messages.middleware import MessageMiddleware
        from django.contrib.sessions.middleware import SessionMiddleware
        from django.test import RequestFactory
        from django_htmx.middleware import HtmxMiddleware

        from core.middleware import HtmxMessagesMiddleware

        headers = {'HTTP_HX_REQUEST': 'true'} if htmx else {}
        request = RequestFactory().post('/x/', **headers)
        handler = SessionMiddleware(MessageMiddleware(HtmxMiddleware(HtmxMessagesMiddleware(view))))
        return handler(request)

    @staticmethod
    def _view(*messages, **headers):
        from django.contrib import messages as django_messages
        from django.http import HttpResponse

        def view(request):
            for level, text in messages:
                django_messages.add_message(request, level, text)
            response = HttpResponse('ok')
            for name, value in headers.items():
                response[name] = value
            return response
        return view

    def _flashes(self, response):
        import json
        return json.loads(response['HX-Trigger'])['flashMessages']

    def test_messages_become_a_trigger_with_their_type(self):
        from django.contrib import messages

        response = self._run(self._view((messages.SUCCESS, 'Saved <b>Ama</b>'), (messages.ERROR, 'Oops')))

        self.assertEqual(self._flashes(response), [
            {'message': 'Saved <b>Ama</b>', 'type': 'success'},
            {'message': 'Oops', 'type': 'error'},
        ])

    def test_existing_triggers_are_kept(self):
        import json

        from django.contrib import messages

        json_view = self._view((messages.INFO, 'Hi'), **{'HX-Trigger': json.dumps({'showToast': {'message': 'x'}})})
        names_view = self._view((messages.INFO, 'Hi'), **{'HX-Trigger': 'closeModal, accessChanged'})

        triggers = json.loads(self._run(json_view)['HX-Trigger'])
        self.assertEqual(triggers['showToast'], {'message': 'x'})
        self.assertIn('flashMessages', triggers)
        triggers = json.loads(self._run(names_view)['HX-Trigger'])
        self.assertEqual(set(triggers), {'closeModal', 'accessChanged', 'flashMessages'})

    def test_left_for_the_next_page_when_the_page_changes_or_not_htmx(self):
        from django.contrib import messages

        for response in (
            self._run(self._view((messages.SUCCESS, 'Saved')), htmx=False),
            self._run(self._view((messages.SUCCESS, 'Saved'), **{'HX-Redirect': '/next/'})),
            self._run(self._view((messages.SUCCESS, 'Saved'), **{'HX-Refresh': 'true'})),
        ):
            self.assertFalse(response.has_header('HX-Trigger'))

    def test_no_trigger_without_messages(self):
        self.assertFalse(self._run(self._view()).has_header('HX-Trigger'))


class FlashMessagesOnPageTests(SchoolTestCase):
    """Full page loads show queued messages, escaped, unless the page already did."""

    def _render(self, body=''):
        from django.contrib import messages
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.contrib.sessions.backends.db import SessionStore
        from django.template import engines
        from django.test import RequestFactory

        request = RequestFactory().get('/')
        request.user = get_user_model().objects.create_user(
            email='flash-admin@test.com', password='pass-12345', is_school_admin=True,
        )
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        request.htmx = False
        messages.warning(request, 'Check <Ama>')
        template = engines['django'].from_string(
            '{% extends "core/base.html" %}{% block content %}' + body + '{% endblock %}'
        )
        return template.render({}, request)

    def test_queued_message_is_shown_escaped(self):
        html = self._render()
        self.assertIn('id="flash-messages"', html)
        self.assertIn('alert-warning', html)
        self.assertIn('Check &lt;Ama&gt;', html)

    def test_not_shown_twice_when_the_page_already_showed_it(self):
        html = self._render('{% for m in messages %}<p class="shown">{{ m }}</p>{% endfor %}')
        self.assertEqual(html.count('Check &lt;Ama&gt;'), 1)
