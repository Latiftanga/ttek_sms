import io
import json
from datetime import date, datetime
from unittest.mock import patch

from django.test import TestCase
from django.core.cache import cache
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from core.testing import SchoolTestCase
from django_tenants.test.client import TenantClient
import pandas as pd

from students.models import Student, Guardian, Enrollment, StudentGuardian
from students.views.utils import parse_date, clean_value
from academics.models import Class, ClassSubject, Programme, Subject, StudentSubjectEnrollment
from teachers.models import Teacher
from core.models import AcademicYear

User = get_user_model()


class ParseDateTests(TestCase):
    """Tests for the parse_date utility function."""

    def test_parse_date_none(self):
        """Test parsing None returns None."""
        self.assertIsNone(parse_date(None))

    def test_parse_date_nan(self):
        """Test parsing NaN returns None."""
        self.assertIsNone(parse_date(float('nan')))

    def test_parse_date_empty_string(self):
        """Test parsing empty string returns None."""
        self.assertIsNone(parse_date(''))
        self.assertIsNone(parse_date('   '))

    def test_parse_date_datetime_object(self):
        """Test parsing datetime object returns date."""
        dt = datetime(2024, 5, 15, 10, 30)
        result = parse_date(dt)
        self.assertEqual(result, date(2024, 5, 15))

    def test_parse_date_iso_format(self):
        """Test parsing ISO format (YYYY-MM-DD)."""
        result = parse_date('2024-05-15')
        self.assertEqual(result, date(2024, 5, 15))

    def test_parse_date_uk_format(self):
        """Test parsing UK format (DD/MM/YYYY)."""
        result = parse_date('15/05/2024')
        self.assertEqual(result, date(2024, 5, 15))

    def test_parse_date_us_format(self):
        """Test parsing US format (MM/DD/YYYY)."""
        result = parse_date('05/15/2024')
        self.assertEqual(result, date(2024, 5, 15))

    def test_parse_date_dash_format(self):
        """Test parsing dash format (DD-MM-YYYY)."""
        result = parse_date('15-05-2024')
        self.assertEqual(result, date(2024, 5, 15))

    def test_parse_date_invalid_format(self):
        """Test parsing invalid format returns None."""
        self.assertIsNone(parse_date('May 15, 2024'))
        self.assertIsNone(parse_date('invalid'))

    def test_parse_date_pandas_timestamp(self):
        """Test parsing pandas Timestamp."""
        ts = pd.Timestamp('2024-05-15')
        result = parse_date(ts)
        self.assertEqual(result, date(2024, 5, 15))


class CleanValueTests(TestCase):
    """Tests for the clean_value utility function."""

    def test_clean_value_none(self):
        """Test cleaning None returns empty string."""
        self.assertEqual(clean_value(None), '')

    def test_clean_value_nan(self):
        """Test cleaning NaN returns empty string."""
        self.assertEqual(clean_value(float('nan')), '')

    def test_clean_value_string(self):
        """Test cleaning string strips whitespace."""
        self.assertEqual(clean_value('  hello  '), 'hello')
        self.assertEqual(clean_value('hello'), 'hello')

    def test_clean_value_number(self):
        """Test cleaning number converts to string."""
        self.assertEqual(clean_value(123), '123')
        self.assertEqual(clean_value(45.67), '45.67')


class BulkImportTestCase(SchoolTestCase):
    """Base test case with common setup for bulk import tests."""

    @classmethod
    def setup_tenant(cls, tenant):
        """Called when tenant is created."""
        tenant.name = 'Test School'
        tenant.short_name = 'TEST'

    def setUp(self):
        """Set up test data."""
        super().setUp()
        self.client = TenantClient(self.tenant)

        # Create admin user
        self.admin_user = User.objects.create_user(
            email='admin@school.com',
            password='testpass123',
            is_school_admin=True
        )
        self.client.login(email='admin@school.com', password='testpass123')

        # Create a programme and class
        self.programme = Programme.objects.create(
            name='General Arts',
            code='ART'
        )
        self.test_class = Class.objects.create(
            level_type=Class.LevelType.BASIC,
            level_number=1,
            section='A',
            name='B1-A',
            is_active=True
        )

        # Create academic year
        self.academic_year = AcademicYear.objects.create(
            name='2024/2025',
            start_date=date(2024, 9, 1),
            end_date=date(2025, 7, 31),
            is_current=True
        )

    def create_csv_file(self, data):
        """Create a CSV file from data dictionary."""
        df = pd.DataFrame(data)
        csv_buffer = io.BytesIO()
        df.to_csv(csv_buffer, index=False)
        csv_buffer.seek(0)
        return SimpleUploadedFile(
            'students.csv',
            csv_buffer.read(),
            content_type='text/csv'
        )

    def create_excel_file(self, data):
        """Create an Excel file from data dictionary."""
        df = pd.DataFrame(data)
        excel_buffer = io.BytesIO()
        with pd.ExcelWriter(excel_buffer, engine='openpyxl') as writer:
            df.to_excel(writer, index=False)
        excel_buffer.seek(0)
        return SimpleUploadedFile(
            'students.xlsx',
            excel_buffer.read(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )

    def get_valid_student_data(self):
        """Get valid student data for import."""
        return {
            'first_name': ['John', 'Jane'],
            'middle_name': ['', 'Marie'],
            'last_name': ['Doe', 'Smith'],
            'date_of_birth': ['2010-05-15', '2011-08-22'],
            'gender': ['M', 'F'],
            'guardian_name': ['James Doe', 'Mary Smith'],
            # Use phone numbers without leading zeros to avoid pandas type conversion issues
            'guardian_phone': ['233241234567', '233551234567'],
            'guardian_email': ['james@email.com', ''],
            'admission_number': ['STU-2024-001', 'STU-2024-002'],
            'admission_date': ['2024-09-01', '2024-09-01'],
            'class_name': ['B1-A', 'B1-A'],
        }


class BulkImportViewTests(BulkImportTestCase):
    """Tests for the bulk_import view."""

    def test_bulk_import_get_returns_form(self):
        """Test GET request returns the import form."""
        response = self.client.get(reverse('students:bulk_import'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('students:bulk_import_template'))  # download the student form

    def test_bulk_import_requires_authentication(self):
        """Test view requires authentication."""
        self.client.logout()
        response = self.client.get(reverse('students:bulk_import'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('login', response.url)

    def test_bulk_import_requires_admin(self):
        """Test view requires admin permission."""
        # Create non-admin user
        User.objects.create_user(
            email='user@school.com',
            password='testpass123'
        )
        self.client.login(email='user@school.com', password='testpass123')
        response = self.client.get(reverse('students:bulk_import'))
        self.assertEqual(response.status_code, 302)

    def test_bulk_import_post_without_file(self):
        """Test POST without file returns error."""
        response = self.client.post(reverse('students:bulk_import'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('error', response.context)
        self.assertIn('select a file', response.context['error'])

    def test_bulk_import_post_invalid_file_type(self):
        """Test POST with invalid file type returns error."""
        file = SimpleUploadedFile('students.txt', b'content', content_type='text/plain')
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn('error', response.context)
        self.assertIn('.xlsx and .csv', response.context['error'])

    def test_bulk_import_post_empty_file(self):
        """Test POST with empty file returns error."""
        df = pd.DataFrame()
        csv_buffer = io.BytesIO()
        df.to_csv(csv_buffer, index=False)
        csv_buffer.seek(0)
        file = SimpleUploadedFile('empty.csv', csv_buffer.read(), content_type='text/csv')

        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn('error', response.context)
        # Error can be "empty" or "No columns to parse"
        self.assertTrue(
            'empty' in response.context['error'].lower() or
            'no columns' in response.context['error'].lower()
        )

    def test_bulk_import_valid_csv(self):
        """Test POST with valid CSV returns preview."""
        file = self.create_csv_file(self.get_valid_student_data())
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn('valid_rows', response.context)
        self.assertEqual(len(response.context['valid_rows']), 2)
        self.assertEqual(response.context['valid_count'], 2)
        self.assertEqual(response.context['error_count'], 0)

    def test_bulk_import_valid_excel(self):
        """Test POST with valid Excel file returns preview."""
        file = self.create_excel_file(self.get_valid_student_data())
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn('valid_rows', response.context)
        self.assertEqual(len(response.context['valid_rows']), 2)

    def test_bulk_import_missing_required_fields(self):
        """Test POST with missing required fields returns errors."""
        data = {
            'first_name': ['John', ''],  # Second row missing first_name
            'last_name': ['Doe', 'Smith'],
            'date_of_birth': ['2010-05-15', '2011-08-22'],
            'gender': ['M', 'F'],
            'guardian_name': ['James Doe', 'Mary Smith'],
            # Use phone numbers without leading zeros to avoid pandas type conversion issues
            'guardian_phone': ['233241234567', '233551234567'],
            'admission_number': ['STU-2024-001', 'STU-2024-002'],
            'admission_date': ['2024-09-01', '2024-09-01'],
        }
        file = self.create_csv_file(data)
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['valid_count'], 1)
        self.assertEqual(response.context['error_count'], 1)
        self.assertIn('First name is required', response.context['all_errors'][0]['errors'])

    def test_bulk_import_duplicate_admission_number(self):
        """Test POST with duplicate admission number returns error."""
        # Create existing student
        guardian = Guardian.objects.create(
            full_name='Existing Guardian',
            phone_number='0201234567'
        )
        student = Student.objects.create(
            first_name='Existing',
            last_name='Student',
            date_of_birth=date(2010, 1, 1),
            gender='M',
            admission_number='STU-2024-001',
            admission_date=date(2024, 1, 1),
        )
        student.add_guardian(guardian, Guardian.Relationship.GUARDIAN, is_primary=True)

        data = self.get_valid_student_data()
        file = self.create_csv_file(data)
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['error_count'], 1)
        error_messages = response.context['all_errors'][0]['errors']
        self.assertTrue(any('already exists' in e for e in error_messages))

    def test_bulk_import_invalid_class(self):
        """Test POST with non-existent class returns error."""
        data = self.get_valid_student_data()
        data['class_name'] = ['INVALID-CLASS', 'B1-A']
        file = self.create_csv_file(data)
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['error_count'], 1)
        error_messages = response.context['all_errors'][0]['errors']
        self.assertTrue(any('not found' in e for e in error_messages))

    def test_bulk_import_invalid_gender(self):
        """Test POST with invalid gender returns error."""
        data = self.get_valid_student_data()
        data['gender'] = ['X', 'F']  # Invalid gender
        file = self.create_csv_file(data)
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['error_count'], 1)

    def test_bulk_import_creates_guardian(self):
        """Test bulk import creates guardian during confirm step."""
        data = self.get_valid_student_data()
        file = self.create_csv_file(data)

        self.assertEqual(Guardian.objects.count(), 0)

        # Step 1: Preview (parses file, validates, stores in session)
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.status_code, 200)
        # Guardians are deferred to confirm step
        self.assertEqual(Guardian.objects.count(), 0)

        # Step 2: Confirm (creates students and guardians)
        response = self.client.post(
            reverse('students:bulk_import_confirm')
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Guardian.objects.count(), 2)

    def test_bulk_import_reuses_existing_guardian(self):
        """Test bulk import reuses guardian with same phone."""
        # Create guardian with normalized phone (233551234567 becomes 0551234567 after validation)
        existing_guardian = Guardian.objects.create(
            full_name='Pre-existing Guardian',
            phone_number='0551234567'  # Normalized form of 233551234567
        )

        data = self.get_valid_student_data()
        file = self.create_csv_file(data)
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.status_code, 200)

        # Verify the existing guardian is referenced in valid_rows for Jane
        valid_rows = response.context['valid_rows']
        jane_row = next(r for r in valid_rows if r['first_name'] == 'Jane')
        self.assertEqual(jane_row['guardians'][0]['pk'], existing_guardian.pk)
        self.assertEqual(jane_row['guardians'][0]['name'], 'Mary Smith')  # Name from CSV, not from DB

    def test_bulk_import_stores_session_data(self):
        """Test bulk import stores valid data in cache (referenced via session key)."""
        from django.core.cache import cache
        data = self.get_valid_student_data()
        file = self.create_csv_file(data)
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.status_code, 200)
        session = self.client.session
        self.assertIn('bulk_import_cache_key', session)
        cached = cache.get(session['bulk_import_cache_key'])
        self.assertIsNotNone(cached)
        stored_data = json.loads(cached)
        self.assertEqual(len(stored_data), 2)

    def test_bulk_import_gender_normalization(self):
        """Test gender is normalized (MALE -> M, FEMALE -> F)."""
        data = self.get_valid_student_data()
        data['gender'] = ['MALE', 'FEMALE']
        file = self.create_csv_file(data)
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['valid_count'], 2)
        valid_rows = response.context['valid_rows']
        self.assertEqual(valid_rows[0]['gender'], 'M')
        self.assertEqual(valid_rows[1]['gender'], 'F')

    def test_bulk_import_invalid_guardian_relationship(self):
        """Test an unrecognized guardian_relationship value is rejected."""
        data = self.get_valid_student_data()
        data['guardian_relationship'] = ['stepfather', 'mother']
        file = self.create_csv_file(data)
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['valid_count'], 1)
        self.assertEqual(response.context['error_count'], 1)
        error_messages = response.context['all_errors'][0]['errors']
        self.assertTrue(any('relationship' in e.lower() for e in error_messages))

    def test_bulk_import_blank_guardian_relationship_defaults(self):
        """Test a blank guardian_relationship column defaults to 'guardian'."""
        data = self.get_valid_student_data()
        file = self.create_csv_file(data)
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.context['error_count'], 0)
        valid_rows = response.context['valid_rows']
        self.assertEqual(valid_rows[0]['guardians'][0]['relationship'], 'guardian')

    def test_bulk_import_optional_health_id_language_fields(self):
        """Test the new health/ID/language columns are parsed through when present."""
        data = self.get_valid_student_data()
        data['blood_group'] = ['O+', '']
        data['health_conditions'] = ['Asthma', '']
        data['ghana_card_number'] = ['GHA-123456789-0', '']
        data['nhis_number'] = ['NHIS-9999', '']
        data['mother_tongue'] = ['Twi', 'Ga']
        data['other_languages'] = ['English, French', '']
        file = self.create_csv_file(data)
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.context['error_count'], 0)
        row = response.context['valid_rows'][0]
        self.assertEqual(row['blood_group'], 'O+')
        self.assertEqual(row['health_conditions'], 'Asthma')
        self.assertEqual(row['ghana_card_number'], 'GHA-123456789-0')
        self.assertEqual(row['nhis_number'], 'NHIS-9999')
        self.assertEqual(row['mother_tongue'], 'Twi')
        self.assertEqual(row['other_languages'], 'English, French')

    def test_bulk_import_missing_health_id_language_columns_default_blank(self):
        """Test rows import fine when the new optional columns are absent entirely."""
        data = self.get_valid_student_data()
        file = self.create_csv_file(data)
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.context['error_count'], 0)
        row = response.context['valid_rows'][0]
        self.assertEqual(row['blood_group'], '')
        self.assertEqual(row['mother_tongue'], '')

    def test_bulk_import_invalid_blood_group(self):
        """Test an unrecognized blood_group value is rejected."""
        data = self.get_valid_student_data()
        data['blood_group'] = ['Z+', 'O+']
        file = self.create_csv_file(data)
        response = self.client.post(
            reverse('students:bulk_import'),
            {'file': file}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['valid_count'], 1)
        self.assertEqual(response.context['error_count'], 1)
        error_messages = response.context['all_errors'][0]['errors']
        self.assertTrue(any('blood group' in e.lower() for e in error_messages))


class BulkImportConfirmViewTests(BulkImportTestCase):
    """Tests for the bulk_import_confirm view."""

    def test_bulk_import_confirm_get_not_allowed(self):
        """Test GET request is not allowed."""
        response = self.client.get(reverse('students:bulk_import_confirm'))
        self.assertEqual(response.status_code, 405)

    def test_bulk_import_confirm_no_session_data(self):
        """Test POST without session data returns error."""
        response = self.client.post(reverse('students:bulk_import_confirm'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('error', response.context)
        self.assertIn('Session expired', response.context['error'])

    def test_bulk_import_confirm_invalid_session_data(self):
        """Test POST with invalid cached data returns error."""
        from django.core.cache import cache
        cache_key = 'bulk_import_data:test_invalid'
        cache.set(cache_key, 'invalid json {', 1800)
        session = self.client.session
        session['bulk_import_cache_key'] = cache_key
        session.save()

        response = self.client.post(reverse('students:bulk_import_confirm'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('error', response.context)
        self.assertIn('Invalid', response.context['error'])

    def test_bulk_import_confirm_creates_students(self):
        """Test POST with valid session data creates students."""
        # First, upload file to create session data
        data = self.get_valid_student_data()
        file = self.create_csv_file(data)
        self.client.post(reverse('students:bulk_import'), {'file': file})

        # Confirm import
        self.assertEqual(Student.objects.count(), 0)
        response = self.client.post(reverse('students:bulk_import_confirm'))

        self.assertEqual(response.status_code, 302)  # Redirects on success
        self.assertEqual(Student.objects.count(), 2)

        # Verify student data
        john = Student.objects.get(admission_number='STU-2024-001')
        self.assertEqual(john.first_name, 'John')
        self.assertEqual(john.last_name, 'Doe')
        self.assertEqual(john.gender, 'M')
        self.assertTrue(john.guardians.exists())
        self.assertEqual(john.current_class, self.test_class)

    def test_bulk_import_confirm_saves_health_id_language_fields(self):
        """Test the new optional columns are persisted onto the created student."""
        data = self.get_valid_student_data()
        data['blood_group'] = ['O+', '']
        data['health_conditions'] = ['Asthma', '']
        data['ghana_card_number'] = ['GHA-123456789-0', '']
        data['nhis_number'] = ['NHIS-9999', '']
        data['mother_tongue'] = ['Twi', 'Ga']
        data['other_languages'] = ['English, French', '']
        file = self.create_csv_file(data)
        self.client.post(reverse('students:bulk_import'), {'file': file})
        self.client.post(reverse('students:bulk_import_confirm'))

        john = Student.objects.get(admission_number='STU-2024-001')
        self.assertEqual(john.blood_group, 'O+')
        self.assertEqual(john.health_conditions, 'Asthma')
        self.assertEqual(john.ghana_card_number, 'GHA-123456789-0')
        self.assertEqual(john.nhis_number, 'NHIS-9999')
        self.assertEqual(john.mother_tongue, 'Twi')
        self.assertEqual(john.other_languages, 'English, French')

    def test_bulk_import_confirm_creates_enrollments(self):
        """Test POST creates enrollments when academic year exists."""
        data = self.get_valid_student_data()
        file = self.create_csv_file(data)
        self.client.post(reverse('students:bulk_import'), {'file': file})

        self.assertEqual(Enrollment.objects.count(), 0)
        self.client.post(reverse('students:bulk_import_confirm'))

        # Both students should have enrollments
        self.assertEqual(Enrollment.objects.count(), 2)
        enrollment = Enrollment.objects.first()
        self.assertEqual(enrollment.academic_year, self.academic_year)
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)

    def test_bulk_import_confirm_no_enrollment_without_class(self):
        """Test no enrollment created for students without class."""
        data = self.get_valid_student_data()
        data['class_name'] = ['', '']  # No class assigned
        file = self.create_csv_file(data)
        self.client.post(reverse('students:bulk_import'), {'file': file})

        self.client.post(reverse('students:bulk_import_confirm'))

        self.assertEqual(Student.objects.count(), 2)
        self.assertEqual(Enrollment.objects.count(), 0)

    def test_bulk_import_confirm_clears_session(self):
        """Test cached data is cleared after confirm."""
        from django.core.cache import cache
        data = self.get_valid_student_data()
        file = self.create_csv_file(data)
        self.client.post(reverse('students:bulk_import'), {'file': file})

        self.assertIn('bulk_import_cache_key', self.client.session)
        cache_key = self.client.session['bulk_import_cache_key']
        self.assertIsNotNone(cache.get(cache_key))

        self.client.post(reverse('students:bulk_import_confirm'))

        # Cache and session key should be cleared
        self.assertIsNone(cache.get(cache_key))
        self.assertNotIn('bulk_import_cache_key', self.client.session)

    def test_bulk_import_confirm_htmx_response(self):
        """Test HTMX request returns refresh header."""
        data = self.get_valid_student_data()
        file = self.create_csv_file(data)
        self.client.post(reverse('students:bulk_import'), {'file': file})

        response = self.client.post(
            reverse('students:bulk_import_confirm'),
            HTTP_HX_REQUEST='true'
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['HX-Refresh'], 'true')

    def test_bulk_import_confirm_race_condition_admission_number(self):
        """
        Test a row whose admission number was taken by someone else after the
        file was uploaded (but before confirm) is skipped with a warning,
        rather than a single collision aborting the entire batch.
        """
        data = self.get_valid_student_data()
        file = self.create_csv_file(data)
        self.client.post(reverse('students:bulk_import'), {'file': file})

        # Simulate another entry taking John's admission number in the window
        # between preview and confirm.
        Student.objects.create(
            first_name='Race', last_name='Condition',
            date_of_birth=date(2010, 1, 1), gender='M',
            admission_number='STU-2024-001',
            admission_date=date(2024, 1, 1),
            status=Student.Status.ACTIVE,
        )

        response = self.client.post(reverse('students:bulk_import_confirm'))
        self.assertEqual(response.status_code, 302)

        # Jane (no collision) is still created...
        self.assertEqual(Student.objects.filter(admission_number='STU-2024-002').count(), 1)
        # ...while John (the collision) is not - and only one 'Race' row exists.
        self.assertEqual(Student.objects.filter(first_name='John').count(), 0)
        self.assertEqual(Student.objects.filter(admission_number='STU-2024-001').count(), 1)

        warnings = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any('skipped' in m.lower() for m in warnings))

    def test_bulk_import_confirm_race_condition_student_email(self):
        """Test a row whose student_email was taken since upload is skipped."""
        data = self.get_valid_student_data()
        data['student_email'] = ['john.doe@school.com', '']
        file = self.create_csv_file(data)
        self.client.post(reverse('students:bulk_import'), {'file': file})

        User.objects.create_user(email='john.doe@school.com', password='x')

        response = self.client.post(reverse('students:bulk_import_confirm'))
        self.assertEqual(response.status_code, 302)

        self.assertEqual(Student.objects.filter(first_name='John').count(), 0)
        self.assertEqual(Student.objects.filter(first_name='Jane').count(), 1)

    def test_bulk_import_confirm_deleted_class_skipped(self):
        """
        Test rows whose class was deleted between preview and confirm are
        skipped with a warning instead of silently creating classless students.
        """
        data = self.get_valid_student_data()
        file = self.create_csv_file(data)
        self.client.post(reverse('students:bulk_import'), {'file': file})

        self.test_class.delete()

        response = self.client.post(reverse('students:bulk_import_confirm'))
        self.assertEqual(response.status_code, 302)

        # Both rows referenced the now-deleted class, so neither is created.
        self.assertEqual(Student.objects.count(), 0)
        warnings = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any('no longer exists' in m for m in warnings))

    def test_bulk_import_confirm_queues_login_emails(self):
        """Bulk-created accounts get their login details through the logged email queue."""
        from django.core import mail

        from accounts.testing import sending_account_emails
        from communications.models import EmailMessage

        data = self.get_valid_student_data()
        data['student_email'] = ['john.doe@school.com', '']
        file = self.create_csv_file(data)
        self.client.post(reverse('students:bulk_import'), {'file': file})

        with sending_account_emails(self):
            response = self.client.post(reverse('students:bulk_import_confirm'))

        self.assertEqual(response.status_code, 302)
        john = Student.objects.get(first_name='John')
        self.assertEqual(john.user.email, 'john.doe@school.com')
        self.assertTrue(john.user.must_change_password)

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(john.admission_number, mail.outbox[0].body)
        record = EmailMessage.objects.get(recipient_email='john.doe@school.com')
        self.assertEqual(record.status, EmailMessage.Status.SENT)
        self.assertIn('[hidden]', record.message)


class BulkImportTemplateViewTests(BulkImportTestCase):
    """Tests for the bulk_import_template view."""

    def _form(self):
        from openpyxl import load_workbook
        response = self.client.get(reverse('students:bulk_import_template'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('student_form.xlsx', response['Content-Disposition'])
        return load_workbook(io.BytesIO(response.content))

    def test_form_has_students_and_guardians_sheets_with_plain_headings(self):
        wb = self._form()
        self.assertEqual(wb.sheetnames, ['How to fill this in', 'Students', 'Guardians', 'Lists'])
        self.assertEqual(wb['Lists'].sheet_state, 'hidden')
        students = [c.value for c in wb['Students'][1]]
        self.assertEqual(students[:6], ['Surname', 'First name', 'Other names', 'Boy or girl', 'Date of birth', 'Class'])
        guardians = [c.value for c in wb['Guardians'][1]]
        self.assertEqual(guardians[:4], ['Student', "Guardian's full name", 'Relationship', 'Phone'])
        self.assertIn('Primary?', guardians)

    def test_form_has_no_example_rows_and_keeps_phone_zeros(self):
        wb = self._form()
        self.assertIsNone(wb['Students']['A2'].value)  # examples are only on the help sheet
        self.assertIsNone(wb['Guardians']['B2'].value)
        self.assertEqual(wb['Guardians']['D2'].number_format, '@')  # text: the leading 0 stays

    def test_form_lists_the_schools_classes_in_a_dropdown(self):
        wb = self._form()
        lists = wb['Lists']
        class_col = next(c.column for c in lists[1] if c.value == 'class')
        classes = [lists.cell(row=r, column=class_col).value for r in range(2, 10)]
        self.assertIn(self.test_class.name, classes)
        self.assertTrue(any(dv.sqref and 'F2' in str(dv.sqref) for dv in wb['Students'].data_validations.dataValidation))


class StudentFormImportTests(BulkImportTestCase):
    """The two-sheet student form: filled in as a school would, then imported."""

    def _upload(self, students, guardians):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(self.client.get(reverse('students:bulk_import_template')).content))
        for sheet, rows in (('Students', students), ('Guardians', guardians)):
            ws = wb[sheet]
            col = {c.value: c.column for c in ws[1]}
            for r, row in enumerate(rows, 2):
                for heading, value in row.items():
                    ws.cell(row=r, column=col[heading], value=value)
        buffer = io.BytesIO()
        wb.save(buffer)
        upload = SimpleUploadedFile('form.xlsx', buffer.getvalue())
        return self.client.post(reverse('students:bulk_import'), {'file': upload}, HTTP_HX_REQUEST='true')

    def _student(self, surname, first, gender='Girl', **more):
        return {'Surname': surname, 'First name': first, 'Boy or girl': gender, 'Class': 'B1-A', **more}

    def _guardian(self, student, name, relationship, phone, primary='', **more):
        return {'Student': student, "Guardian's full name": name, 'Relationship': relationship,
                'Phone': phone, 'Primary?': primary, **more}

    def test_a_family_comes_in_with_all_its_guardians(self):
        preview = self._upload(
            [self._student('MENSAH', 'ama', 'Girl', **{'Other names': 'Akosua', 'Date of birth': '15/03/2019'}),
             self._student('Mensah', 'Kofi', 'Boy'),
             self._student('Owusu', 'Yaw', 'Boy')],
            [self._guardian('Ama Akosua Mensah - B1-A', 'Akosua Mensah', 'Mother', '0244123456', 'Yes'),
             self._guardian('Kofi Mensah - B1-A', 'Akosua Mensah', 'Mother', 244123456),   # Excel dropped the 0
             self._guardian('Ama Akosua Mensah - B1-A', 'Yaw Mensah', 'Father', '0201234567',
                            **{'Other phone numbers': '0554321098', 'Occupation': 'Driver'}),
             self._guardian('Yaw Owusu - B1-A', 'Efua Owusu', 'Aunt', '0277654321', 'Yes'),
             self._guardian('Yaw Owusu - B1-A', 'Kwame Owusu', 'Guarantor', '0261112222')],
        )
        self.assertEqual(preview.context['valid_count'], 3)
        self.assertEqual(preview.context['error_count'], 0)
        self.assertEqual(preview.context['guardian_count'], 4)
        self.client.post(reverse('students:bulk_import_confirm'), HTTP_HX_REQUEST='true')

        ama = Student.objects.get(first_name='Ama')
        kofi = Student.objects.get(first_name='Kofi')
        yaw = Student.objects.get(first_name='Yaw')
        self.assertEqual((ama.last_name, ama.middle_name, ama.gender), ('Mensah', 'Akosua', 'F'))
        self.assertEqual(ama.date_of_birth, date(2019, 3, 15))
        self.assertIsNone(kofi.date_of_birth)  # optional
        self.assertEqual(ama.admission_date, self.academic_year.start_date)  # not given: start of the year
        # One mother for both children; Kofi's only guardian is his primary
        mother = Guardian.objects.get(phone_number='0244123456')
        self.assertEqual(set(mother.wards.all()), {ama, kofi})
        self.assertEqual(ama.get_primary_guardian(), mother)
        self.assertEqual(kofi.get_primary_guardian(), mother)
        self.assertEqual(Guardian.objects.get(phone_number='0201234567').other_phones, '0554321098')
        self.assertIn(kofi, ama.siblings.all())
        # An aunt can be the primary; the guarantor is kept as a guardian too
        self.assertEqual(yaw.get_primary_guardian().full_name, 'Efua Owusu')
        self.assertEqual(StudentGuardian.objects.get(student=yaw, guardian__full_name='Kwame Owusu').relationship, 'guarantor')
        # Admission numbers given by the system: year/number for a school with none
        self.assertTrue(all(st.admission_number.endswith(('/0001', '/0002', '/0003')) for st in (ama, kofi, yaw)))
        self.assertEqual(Enrollment.objects.filter(student__in=[ama, kofi, yaw], class_assigned=self.test_class).count(), 3)

    def test_problems_are_said_plainly_and_the_first_guardian_is_primary(self):
        preview = self._upload(
            [self._student('Boateng', 'Esi'), self._student('Boateng', 'Esi'),
             self._student('Adjei', 'Kojo', 'Boy'), self._student('Asante', '', 'Boy', Class='B9')],
            [self._guardian('Kojo Adjei - B1-A', 'Abena Adjei', 'Mother', '0244000111'),
             self._guardian('Kojo Adjei - B1-A', 'Kwesi Adjei', 'Father', '0244000222'),
             self._guardian('Nobody - B1-A', 'X Y', 'Mother', '0244000333')],
        )
        problems = ' '.join(e for p in preview.context['all_errors'] for e in p['errors'])
        self.assertIn('same name and class', problems)
        self.assertIn('First name is empty', problems)
        self.assertIn('There is no class "B9"', problems)
        self.assertIn('There is no "Nobody - B1-A"', problems)
        kojo = preview.context['valid_rows'][0]
        self.assertEqual([g['primary'] for g in kojo['guardians']], [True, False])

    def test_admission_numbers_follow_the_schools_own_style(self):
        from students.import_reading import next_admission_numbers
        self.assertEqual(next_admission_numbers(2, existing=['ADM-0041', 'ADM-0040', 'OLD7']), ['ADM-0042', 'ADM-0043'])
        self.assertEqual(next_admission_numbers(1, existing=[], year=2026), ['2026/0001'])
        # Numbers with the class in them have no one style: year/number instead
        self.assertEqual(next_admission_numbers(1, existing=['ADM-KG1-004', 'ADM-B5-008', 'ADM-B2-001'], year=2026),
                         ['2026/0001'])

    def test_uploading_the_same_file_again_does_not_add_children_twice(self):
        rows = ([self._student('Mensah', 'Ama')], [self._guardian('Ama Mensah - B1-A', 'Akosua Mensah', 'Mother', '0244123456')])
        self._upload(*rows)
        self.client.post(reverse('students:bulk_import_confirm'), HTTP_HX_REQUEST='true')
        again = self._upload(*rows)
        self.assertEqual(again.context['valid_count'], 0)
        self.assertIn('already in B1-A', again.context['all_errors'][0]['errors'][0])
        self.assertEqual(Student.objects.filter(first_name='Ama').count(), 1)


class BulkImportIntegrationTests(BulkImportTestCase):
    """Integration tests for the complete bulk import workflow."""

    def test_full_import_workflow(self):
        """Test complete workflow: upload -> preview -> confirm."""
        # Step 1: Upload file
        data = self.get_valid_student_data()
        file = self.create_csv_file(data)
        response = self.client.post(reverse('students:bulk_import'), {'file': file})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['valid_count'], 2)

        # Step 2: Confirm import
        response = self.client.post(reverse('students:bulk_import_confirm'))

        self.assertEqual(response.status_code, 302)

        # Step 3: Verify data
        self.assertEqual(Student.objects.count(), 2)
        self.assertEqual(Guardian.objects.count(), 2)
        self.assertEqual(Enrollment.objects.count(), 2)

        # Verify relationships
        john = Student.objects.get(first_name='John')
        primary_guardian = john.get_primary_guardian()
        self.assertIsNotNone(primary_guardian)
        self.assertEqual(primary_guardian.full_name, 'James Doe')
        self.assertEqual(john.current_class.name, 'B1-A')

        enrollment = john.enrollments.first()
        self.assertEqual(enrollment.class_assigned, self.test_class)
        self.assertEqual(enrollment.academic_year, self.academic_year)

    def test_import_with_mixed_valid_invalid_rows(self):
        """Test import with some valid and some invalid rows."""
        data = {
            'first_name': ['John', '', 'Alice'],  # Second row invalid
            'last_name': ['Doe', 'Smith', 'Wonder'],
            'date_of_birth': ['2010-05-15', '2011-08-22', '2012-01-01'],
            'gender': ['M', 'F', 'F'],
            'guardian_name': ['James', 'Mary', 'Bob'],
            # Use phone numbers without leading zeros to avoid pandas type conversion issues
            'guardian_phone': ['233241234567', '233551234567', '233551234568'],
            'admission_number': ['STU-001', 'STU-002', 'STU-003'],
            'admission_date': ['2024-09-01', '2024-09-01', '2024-09-01'],
        }
        file = self.create_csv_file(data)
        response = self.client.post(reverse('students:bulk_import'), {'file': file})

        # 2 valid, 1 invalid
        self.assertEqual(response.context['valid_count'], 2)
        self.assertEqual(response.context['error_count'], 1)

        # Confirm import (only valid rows)
        self.client.post(reverse('students:bulk_import_confirm'))
        self.assertEqual(Student.objects.count(), 2)

    def test_import_without_current_academic_year(self):
        """Test import works without current academic year (no enrollments)."""
        # Remove current academic year
        self.academic_year.is_current = False
        self.academic_year.save()

        data = self.get_valid_student_data()
        file = self.create_csv_file(data)
        self.client.post(reverse('students:bulk_import'), {'file': file})
        self.client.post(reverse('students:bulk_import_confirm'))

        # Students created but no enrollments
        self.assertEqual(Student.objects.count(), 2)
        self.assertEqual(Enrollment.objects.count(), 0)


class BulkExportViewTests(BulkImportTestCase):
    """Tests for the bulk_export view."""

    @classmethod
    def setup_tenant(cls, tenant):
        """Force a Basic-only school - the default fixture is 'both', which
        would also legitimately show SHS columns and mask the Phone/Address
        gating bug these tests target."""
        super().setup_tenant(tenant)
        tenant.education_system = 'basic'

    # Its own shared school, as the others share one set up for both levels.
    @classmethod
    def get_test_schema_name(cls):
        return 'fast_test_basic'

    @classmethod
    def get_test_tenant_domain(cls):
        return 'basic.fast-test.com'

    def setUp(self):
        super().setUp()
        self.student = Student.objects.create(
            first_name='John',
            last_name='Doe',
            date_of_birth=date(2010, 5, 15),
            gender='M',
            admission_number='STU-2024-001',
            admission_date=date(2024, 9, 1),
            current_class=self.test_class,
            status=Student.Status.ACTIVE,
            phone='0241234567',
            address='123 Main St',
            blood_group='O+',
            health_conditions='Asthma',
            ghana_card_number='GHA-123456789-0',
            nhis_number='NHIS-9999',
            mother_tongue='Twi',
            other_languages='English, French',
        )
        self.guardian = Guardian.objects.create(
            full_name='James Doe', phone_number='233241234567'
        )
        self.student.add_guardian(self.guardian, Guardian.Relationship.FATHER, is_primary=True)

    def _read_export(self, response):
        content = b''.join(response.streaming_content)
        # dtype=str avoids pandas re-inferring numeric-looking text columns
        # (e.g. phone numbers) as ints and stripping leading zeros on read -
        # the exported cells are genuinely stored as text either way.
        return pd.read_excel(io.BytesIO(content), sheet_name=None, dtype=str)

    def test_bulk_export_returns_excel(self):
        response = self.client.get(reverse('students:bulk_export'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response['Content-Type'],
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )

    def test_bulk_export_requires_admin(self):
        User.objects.create_user(email='user@school.com', password='testpass123')
        self.client.login(email='user@school.com', password='testpass123')
        response = self.client.get(reverse('students:bulk_export'))
        self.assertEqual(response.status_code, 302)

    def test_bulk_export_requires_authentication(self):
        self.client.logout()
        response = self.client.get(reverse('students:bulk_export'))
        self.assertEqual(response.status_code, 302)

    def test_bulk_export_includes_student_data(self):
        response = self.client.get(reverse('students:bulk_export'))
        sheets = self._read_export(response)
        row = sheets['Students'].iloc[0]
        self.assertEqual(row['Admission Number'], 'STU-2024-001')
        self.assertEqual(row['First Name'], 'John')
        self.assertEqual(row['Guardian Name'], 'James Doe')
        self.assertEqual(row['Guardian Relationship'], 'Father')

    def test_bulk_export_includes_phone_and_address_for_basic_school(self):
        """Phone/Address are general student fields, not SHS-only, and should
        export regardless of school type (previously gated behind an SHS check)."""
        response = self.client.get(reverse('students:bulk_export'))
        df = self._read_export(response)['Students']
        self.assertIn('Phone', df.columns)
        self.assertIn('Address', df.columns)
        self.assertEqual(df.iloc[0]['Phone'], '0241234567')
        self.assertEqual(df.iloc[0]['Address'], '123 Main St')

    def test_bulk_export_includes_health_id_language_fields(self):
        response = self.client.get(reverse('students:bulk_export'))
        df = self._read_export(response)['Students']
        row = df.iloc[0]
        self.assertEqual(row['Blood Group'], 'O+')
        self.assertEqual(row['Health Conditions'], 'Asthma')
        self.assertEqual(row['Ghana Card Number'], 'GHA-123456789-0')
        self.assertEqual(row['NHIS Number'], 'NHIS-9999')
        self.assertEqual(row['Mother Tongue'], 'Twi')
        self.assertEqual(row['Other Languages'], 'English, French')

    def test_bulk_export_excludes_shs_columns_for_basic_school(self):
        response = self.client.get(reverse('students:bulk_export'))
        df = self._read_export(response)['Students']
        self.assertNotIn('House', df.columns)
        self.assertNotIn('Residence Type', df.columns)

    def test_bulk_export_filters_by_status(self):
        Student.objects.create(
            first_name='Grad', last_name='Uate',
            date_of_birth=date(2005, 1, 1), gender='F',
            admission_number='STU-2024-999',
            admission_date=date(2020, 9, 1),
            status=Student.Status.GRADUATED,
        )
        response = self.client.get(reverse('students:bulk_export'), {'status': 'active'})
        df = self._read_export(response)['Students']
        self.assertEqual(len(df), 1)
        self.assertEqual(df.iloc[0]['Admission Number'], 'STU-2024-001')

    def test_bulk_export_no_notice_sheet_when_under_limit(self):
        response = self.client.get(reverse('students:bulk_export'))
        sheets = self._read_export(response)
        self.assertNotIn('Notice', sheets)

    @patch('students.views.bulk_import.MAX_EXPORT_ROWS', 1)
    def test_bulk_export_notice_sheet_when_truncated(self):
        """Test a Notice sheet is added when results exceed the row cap - the
        only way to flag truncation on a file download, since there's no page
        left to show a Django message on by the time the file is served."""
        Student.objects.create(
            first_name='Second', last_name='Student',
            date_of_birth=date(2011, 1, 1), gender='F',
            admission_number='STU-2024-002',
            admission_date=date(2024, 9, 1),
            status=Student.Status.ACTIVE,
        )
        response = self.client.get(reverse('students:bulk_export'))
        sheets = self._read_export(response)
        self.assertIn('Notice', sheets)
        self.assertEqual(len(sheets['Students']), 1)

    def test_bulk_export_student_email_column_reflects_account(self):
        user = User.objects.create_user(
            email='john.doe@school.com', password='x', is_student=True
        )
        self.student.user = user
        self.student.save(update_fields=['user'])

        response = self.client.get(reverse('students:bulk_export'))
        df = self._read_export(response)['Students']
        self.assertEqual(df.iloc[0]['Student Email'], 'john.doe@school.com')

    def test_bulk_export_student_email_blank_without_account(self):
        response = self.client.get(reverse('students:bulk_export'))
        df = self._read_export(response)['Students']
        value = df.iloc[0]['Student Email']
        self.assertTrue(pd.isna(value) or value == '')


# =============================================================================
# PROMOTION TESTS (Static Bucket Model)
# =============================================================================

class PromotionTestCase(SchoolTestCase):
    """
    Base test case for promotion tests.

    Most promotion tests are about what promotion does, not when it's
    allowed, so they skip the "last-term report cards done" check;
    PromotionReadinessTests covers that check.
    """

    skip_readiness_check = True

    @classmethod
    def setup_tenant(cls, tenant):
        """Called when tenant is created."""
        tenant.name = 'Test School'
        tenant.short_name = 'TEST'

    def setUp(self):
        """Set up test data."""
        super().setUp()
        self.client = TenantClient(self.tenant)
        cache.clear()  # current year/term lookups are cached per school
        if self.skip_readiness_check:
            ready = patch('students.views.promotion._promotion_blockers', return_value=[])
            ready.start()
            self.addCleanup(ready.stop)

        # Create admin user
        self.admin_user = User.objects.create_user(
            email='admin@school.com',
            password='testpass123',
            is_school_admin=True
        )
        self.client.login(email='admin@school.com', password='testpass123')

        # Create programmes
        self.programme = Programme.objects.create(
            name='General Arts',
            code='ART'
        )

        # Create classes (both source and target must exist)
        self.class_b1 = Class.objects.create(
            level_type=Class.LevelType.BASIC,
            level_number=1,
            section='A',
            is_active=True
        )
        self.class_b2 = Class.objects.create(
            level_type=Class.LevelType.BASIC,
            level_number=2,
            section='A',
            is_active=True
        )
        self.class_shs3 = Class.objects.create(
            level_type=Class.LevelType.SHS,
            level_number=3,
            section='A',
            programme=self.programme,
            is_active=True
        )

        # Create a teacher for subject assignments
        self.teacher = Teacher.objects.create(
            first_name='Test',
            last_name='Teacher',
            email='teacher@school.com',
            phone_number='233201111111',
            date_of_birth=date(1985, 1, 1),
            gender='M',
        )

        # Create current academic year
        self.current_year = AcademicYear.objects.create(
            name='2024/2025',
            start_date=date(2024, 9, 1),
            end_date=date(2025, 7, 31),
            is_current=True
        )

        # Create next academic year
        self.next_year = AcademicYear.objects.create(
            name='2025/2026',
            start_date=date(2025, 9, 1),
            end_date=date(2026, 7, 31),
            is_current=False
        )

        # Create guardian
        self.guardian = Guardian.objects.create(
            full_name='Test Guardian',
            phone_number='233201234567'
        )

    def create_student_with_enrollment(self, first_name, admission_number, class_assigned):
        """Helper to create a student with an active enrollment."""
        student = Student.objects.create(
            first_name=first_name,
            last_name='Test',
            date_of_birth=date(2010, 1, 1),
            gender='M',
            admission_number=admission_number,
            admission_date=date(2024, 1, 1),
            current_class=class_assigned,
            status=Student.Status.ACTIVE
        )
        student.add_guardian(self.guardian, Guardian.Relationship.GUARDIAN, is_primary=True)
        enrollment = Enrollment.objects.create(
            student=student,
            academic_year=self.current_year,
            class_assigned=class_assigned,
            status=Enrollment.Status.ACTIVE
        )
        return student, enrollment


class PromotionViewTests(PromotionTestCase):
    """Tests for the promotion view."""

    def _find_option_label(self, class_options, class_obj):
        """Helper to find a class label in the flat class_options list."""
        target_url = reverse('students:promotion_detail', args=[class_obj.pk])
        for url, label in class_options:
            if url == target_url:
                return label
        return None

    def test_promotion_requires_authentication(self):
        """Test view requires authentication."""
        self.client.logout()
        response = self.client.get(reverse('students:promotion'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('login', response.url)

    def test_promotion_requires_admin(self):
        """Test view requires admin permission."""
        User.objects.create_user(
            email='user@school.com',
            password='testpass123'
        )
        self.client.login(email='user@school.com', password='testpass123')
        response = self.client.get(reverse('students:promotion'))
        self.assertEqual(response.status_code, 302)

    def test_promotion_no_current_year(self):
        """Test promotion page shows error when no current academic year."""
        self.current_year.is_current = False
        self.current_year.save()

        response = self.client.get(reverse('students:promotion'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('error', response.context)
        self.assertIn('No current academic year', response.context['error'])

    def test_promotion_shows_classes_with_counts(self):
        """Test promotion page shows classes with enrolled counts in options."""
        self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        self.create_student_with_enrollment('Jane', 'STU-002', self.class_b1)
        self.create_student_with_enrollment('Bob', 'STU-003', self.class_b2)

        response = self.client.get(reverse('students:promotion'))
        self.assertEqual(response.status_code, 200)

        class_options = response.context['class_options']
        b1_label = self._find_option_label(class_options, self.class_b1)
        b2_label = self._find_option_label(class_options, self.class_b2)

        self.assertIsNotNone(b1_label)
        self.assertIn('2 students', b1_label)
        self.assertIsNotNone(b2_label)
        self.assertIn('1 student', b2_label)

    def test_promotion_identifies_final_level(self):
        """Test promotion page identifies SHS3 as final level in label."""
        self.create_student_with_enrollment('Senior', 'STU-001', self.class_shs3)

        response = self.client.get(reverse('students:promotion'))
        self.assertEqual(response.status_code, 200)

        class_options = response.context['class_options']
        shs3_label = self._find_option_label(class_options, self.class_shs3)
        self.assertIsNotNone(shs3_label)
        self.assertIn('Final year', shs3_label)

    def test_promotion_shows_next_academic_year(self):
        """Test promotion page shows next academic year."""
        response = self.client.get(reverse('students:promotion'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['next_year'], self.next_year)
        self.assertEqual(response.context['current_year'], self.current_year)

    def test_promotion_detects_has_target(self):
        """Test promotion_detail detects when a natural target class exists."""
        self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

        response = self.client.get(
            reverse('students:promotion_detail', args=[self.class_b1.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['has_target'])
        self.assertEqual(response.context['natural_target_pk'], str(self.class_b2.pk))

    def test_promotion_no_target_when_missing(self):
        """Test promotion_detail shows no target when next-level class doesn't exist."""
        # Delete B2 so B1 has no target
        self.class_b2.delete()
        self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

        response = self.client.get(
            reverse('students:promotion_detail', args=[self.class_b1.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context['has_target'])

    def test_promotion_excludes_inactive_students_from_count(self):
        """Test promotion excludes students with non-active status from counts."""
        self.create_student_with_enrollment('Active', 'STU-001', self.class_b1)

        # Create inactive student with enrollment
        inactive_student = Student.objects.create(
            first_name='Inactive',
            last_name='Test',
            date_of_birth=date(2010, 1, 1),
            gender='M',
            admission_number='STU-002',
            admission_date=date(2024, 1, 1),
            current_class=self.class_b1,
            status=Student.Status.WITHDRAWN
        )
        inactive_student.add_guardian(self.guardian, Guardian.Relationship.GUARDIAN, is_primary=True)
        Enrollment.objects.create(
            student=inactive_student,
            academic_year=self.current_year,
            class_assigned=self.class_b1,
            status=Enrollment.Status.ACTIVE
        )

        response = self.client.get(reverse('students:promotion'))
        class_options = response.context['class_options']

        b1_label = self._find_option_label(class_options, self.class_b1)
        self.assertIn('1 student', b1_label)  # Only active student counted


class PromotionProcessViewTests(PromotionTestCase):
    """Tests for the class-level promotion_process view."""

    def test_promotion_process_get_not_allowed(self):
        """Test GET request is not allowed."""
        response = self.client.get(reverse('students:promotion_process'))
        self.assertEqual(response.status_code, 405)

    def test_promotion_process_requires_params(self):
        """Test POST without required params returns error."""
        response = self.client.post(reverse('students:promotion_process'), {})
        self.assertEqual(response.status_code, 302)

    def test_promote_students_to_target_class(self):
        """Test promoting students moves them to the target class (static bucket)."""
        student, enrollment = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student.pk}': 'promote',
        })
        self.assertEqual(response.status_code, 302)

        # Source class should be UNCHANGED
        self.class_b1.refresh_from_db()
        self.assertEqual(self.class_b1.level_number, 1)
        self.assertEqual(self.class_b1.name, 'B1-A')

        # Old enrollment should be PROMOTED
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.PROMOTED)

        # New enrollment created in the TARGET class (B2-A)
        new_enrollment = Enrollment.objects.get(
            student=student, academic_year=self.next_year
        )
        self.assertEqual(new_enrollment.class_assigned, self.class_b2)
        self.assertEqual(new_enrollment.status, Enrollment.Status.ACTIVE)

        # Student's current_class should be the target
        student.refresh_from_db()
        self.assertEqual(student.current_class, self.class_b2)

    def test_promote_fails_without_target_class(self):
        """Test promotion fails when no target_class_id is provided."""
        student, enrollment = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            f'action_{student.pk}': 'promote',
        })
        self.assertEqual(response.status_code, 302)

        # Enrollment should be unchanged
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)

        # Class should be unchanged
        self.class_b1.refresh_from_db()
        self.assertEqual(self.class_b1.level_number, 1)

    def test_promote_fails_with_wrong_level_target_class(self):
        """
        Test a target_class_id outside the source class's natural next level
        is rejected - e.g. a tampered request naming a same-level or
        unrelated class instead of one of the offered next-level options.
        """
        student, enrollment = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b1.pk),  # same level as source, not level+1
            f'action_{student.pk}': 'promote',
        })
        self.assertEqual(response.status_code, 302)

        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)
        student.refresh_from_db()
        self.assertEqual(student.current_class, self.class_b1)
        self.assertFalse(Enrollment.objects.filter(academic_year=self.next_year).exists())

    def test_promote_fails_with_inactive_target_class(self):
        """Test an inactive target_class_id is rejected."""
        student, enrollment = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        self.class_b2.is_active = False
        self.class_b2.save()

        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student.pk}': 'promote',
        })
        self.assertEqual(response.status_code, 302)

        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)
        student.refresh_from_db()
        self.assertEqual(student.current_class, self.class_b1)

    def test_promote_subject_enrollments_transferred(self):
        """Test that subject enrollments are deactivated in source and created in target."""
        # Create subjects for B1
        math = Subject.objects.create(name='Math', code='MATH', short_name='Math', is_core=True)
        eng = Subject.objects.create(name='English', code='ENG', short_name='Eng', is_core=True)
        cs_b1_math = ClassSubject.objects.create(class_assigned=self.class_b1, subject=math, teacher=self.teacher)
        cs_b1_eng = ClassSubject.objects.create(class_assigned=self.class_b1, subject=eng, teacher=self.teacher)

        # Create subjects for B2 (target)
        ClassSubject.objects.create(class_assigned=self.class_b2, subject=math, teacher=self.teacher)
        ClassSubject.objects.create(class_assigned=self.class_b2, subject=eng, teacher=self.teacher)

        student, enrollment = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

        # Enroll student in B1 subjects
        StudentSubjectEnrollment.objects.create(student=student, class_subject=cs_b1_math)
        StudentSubjectEnrollment.objects.create(student=student, class_subject=cs_b1_eng)

        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student.pk}': 'promote',
        })
        self.assertEqual(response.status_code, 302)

        # Old subject enrollments should be deactivated
        old_subj = StudentSubjectEnrollment.objects.filter(
            student=student, class_subject__class_assigned=self.class_b1
        )
        self.assertTrue(all(not s.is_active for s in old_subj))

        # New subject enrollments should exist in target class
        new_subj = StudentSubjectEnrollment.objects.filter(
            student=student, class_subject__class_assigned=self.class_b2, is_active=True
        )
        self.assertEqual(new_subj.count(), 2)

    def test_promote_already_processed_guard(self):
        """Test that double-processing is blocked."""
        student, enrollment = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

        # First promotion
        self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student.pk}': 'promote',
        })

        # Second attempt should be blocked
        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student.pk}': 'promote',
        })
        self.assertEqual(response.status_code, 302)

        # Should still only have one next-year enrollment
        next_enrollments = Enrollment.objects.filter(
            student=student, academic_year=self.next_year
        )
        self.assertEqual(next_enrollments.count(), 1)

    def test_repeat_student_moved_to_target(self):
        """Test repeater is moved to a target class at the same level."""
        # Create another B1 class for the repeater
        class_b1b = Class.objects.create(
            level_type=Class.LevelType.BASIC,
            level_number=1, section='B', is_active=True,
        )

        student1, enrollment1 = self.create_student_with_enrollment('Promote', 'STU-001', self.class_b1)
        student2, enrollment2 = self.create_student_with_enrollment('Repeat', 'STU-002', self.class_b1)

        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student1.pk}': 'promote',
            f'action_{student2.pk}': 'repeat',
            f'repeat_target_{student2.pk}': str(class_b1b.pk),
        })
        self.assertEqual(response.status_code, 302)

        # Repeater should be moved to B1-B
        student2.refresh_from_db()
        enrollment2.refresh_from_db()
        self.assertEqual(student2.current_class, class_b1b)
        self.assertEqual(enrollment2.status, Enrollment.Status.REPEATED)

        # New enrollment for repeater in B1-B
        new_enrollment = Enrollment.objects.get(
            student=student2, academic_year=self.next_year
        )
        self.assertEqual(new_enrollment.class_assigned, class_b1b)

    def test_repeat_student_in_same_class(self):
        """Test repeater can stay in the same class."""
        student, enrollment = self.create_student_with_enrollment('Repeat', 'STU-001', self.class_b1)

        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student.pk}': 'repeat',
            f'repeat_target_{student.pk}': str(self.class_b1.pk),
        })
        self.assertEqual(response.status_code, 302)

        student.refresh_from_db()
        enrollment.refresh_from_db()
        self.assertEqual(student.current_class, self.class_b1)
        self.assertEqual(enrollment.status, Enrollment.Status.REPEATED)

        new_enrollment = Enrollment.objects.get(
            student=student, academic_year=self.next_year
        )
        self.assertEqual(new_enrollment.class_assigned, self.class_b1)

    def test_graduate_student_from_final_class(self):
        """Test graduating students from a final-year class."""
        student, enrollment = self.create_student_with_enrollment('Senior', 'STU-003', self.class_shs3)

        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_shs3.pk),
            'next_year': str(self.next_year.pk),
            f'action_{student.pk}': 'graduate',
        })
        self.assertEqual(response.status_code, 302)

        student.refresh_from_db()
        enrollment.refresh_from_db()

        self.assertEqual(enrollment.status, Enrollment.Status.GRADUATED)
        self.assertEqual(student.status, Student.Status.GRADUATED)
        self.assertIsNone(student.current_class)

        # No new enrollment created for graduates
        self.assertFalse(
            Enrollment.objects.filter(
                student=student, academic_year=self.next_year
            ).exists()
        )

    def test_skip_student_unchanged(self):
        """Test skipping a student leaves enrollment unchanged."""
        student, enrollment = self.create_student_with_enrollment('Skip', 'STU-004', self.class_b1)

        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student.pk}': 'skip',
        })
        self.assertEqual(response.status_code, 302)

        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)

    def test_split_one_class_into_two_by_promoting_twice(self):
        """Basic 1 into Basic 2 Gold and Basic 2 Pink: skip half, then promote them."""
        gold = self.class_b2
        pink = Class.objects.create(level_type=Class.LevelType.BASIC, level_number=2, section='B', is_active=True)
        pupils = [self.create_student_with_enrollment(f'P{n}', f'STU-S{n}', self.class_b1)[0] for n in range(4)]
        url = reverse('students:promotion_process')
        base = {'class_id': str(self.class_b1.pk), 'next_year': str(self.next_year.pk)}

        self.client.post(url, {**base, 'target_class_id': str(gold.pk),
                               **{f'action_{p.pk}': 'promote' if i < 2 else 'skip' for i, p in enumerate(pupils)}})
        # Second pass: only the two skipped are still on the page
        self.client.post(url, {**base, 'target_class_id': str(pink.pk),
                               **{f'action_{p.pk}': 'promote' for p in pupils[2:]}})

        for p in pupils:
            p.refresh_from_db()
        self.assertEqual([p.current_class_id for p in pupils], [gold.pk, gold.pk, pink.pk, pink.pk])
        for p, klass in zip(pupils, (gold, gold, pink, pink)):
            self.assertTrue(Enrollment.objects.filter(
                student=p, academic_year=self.next_year, class_assigned=klass,
                status=Enrollment.Status.ACTIVE).exists())

    def test_split_one_class_into_two_in_one_go(self):
        """Each student promoted to their own class; anyone without one to the chosen class."""
        gold = self.class_b2
        pink = Class.objects.create(level_type=Class.LevelType.BASIC, level_number=2, section='B', is_active=True)
        b3 = Class.objects.create(level_type=Class.LevelType.BASIC, level_number=3, section='A', is_active=True)
        pupils = [self.create_student_with_enrollment(f'P{n}', f'STU-T{n}', self.class_b1)[0] for n in range(4)]

        page = self.client.get(reverse('students:promotion_detail', args=[self.class_b1.pk]))
        self.assertContains(page, 'Share out evenly')
        self.assertContains(page, f'name="promote_target_{pupils[0].pk}"')

        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk), 'next_year': str(self.next_year.pk),
            'target_class_id': str(gold.pk),
            **{f'action_{p.pk}': 'promote' for p in pupils},
            f'promote_target_{pupils[1].pk}': str(pink.pk),
            f'promote_target_{pupils[2].pk}': str(pink.pk),
            f'promote_target_{pupils[3].pk}': str(b3.pk),  # not the next level: refused
        }, HTTP_HX_REQUEST='true')
        self.assertContains(response, '3 promoted: 1 to')
        self.assertContains(response, 'Invalid class to promote to')
        for p in pupils:
            p.refresh_from_db()
        self.assertEqual([p.current_class_id for p in pupils], [gold.pk, pink.pk, pink.pk, self.class_b1.pk])
        self.assertTrue(Enrollment.objects.filter(student=pupils[1], academic_year=self.next_year,
                                                  class_assigned=pink).exists())

        # Undo puts every one of them back, whichever class they went to
        self.client.post(reverse('students:promotion_revert', args=[self.class_b1.pk]), HTTP_HX_REQUEST='true')
        for p in pupils:
            p.refresh_from_db()
        self.assertEqual({p.current_class_id for p in pupils}, {self.class_b1.pk})

    def test_no_split_controls_with_only_one_class_to_go_to(self):
        self.create_student_with_enrollment('Solo', 'STU-U1', self.class_b1)
        page = self.client.get(reverse('students:promotion_detail', args=[self.class_b1.pk]))
        self.assertNotContains(page, 'Share out evenly')
        self.assertNotContains(page, 'name="promote_target_')
        self.assertContains(page, 'Promote to')

    def test_class_name_snapshot_saved(self):
        """Test that enrollment class_name snapshot is saved."""
        student, enrollment = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student.pk}': 'promote',
        })
        self.assertEqual(response.status_code, 302)

        # New enrollment should have the target class name snapshot
        new_enrollment = Enrollment.objects.get(
            student=student, academic_year=self.next_year
        )
        self.assertEqual(new_enrollment.class_name, 'B2-A')


class PromotionRevertViewTests(PromotionTestCase):
    """Tests for undoing a class-level promotion via promotion_revert."""

    def test_revert_get_not_allowed(self):
        student, _ = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        response = self.client.get(
            reverse('students:promotion_revert', args=[self.class_b1.pk])
        )
        self.assertEqual(response.status_code, 405)

    def test_revert_with_nothing_to_revert(self):
        """Reverting a class that was never processed is a no-op warning."""
        student, enrollment = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

        response = self.client.post(
            reverse('students:promotion_revert', args=[self.class_b1.pk])
        )
        self.assertEqual(response.status_code, 302)

        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)

    def test_revert_promotion_restores_student(self):
        """Reverting a promote moves the student back and deletes the follow-on enrollment."""
        student, enrollment = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

        self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student.pk}': 'promote',
        })

        response = self.client.post(
            reverse('students:promotion_revert', args=[self.class_b1.pk])
        )
        self.assertEqual(response.status_code, 302)

        enrollment.refresh_from_db()
        student.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)
        self.assertEqual(student.current_class, self.class_b1)
        self.assertFalse(
            Enrollment.objects.filter(student=student, academic_year=self.next_year).exists()
        )

    def test_revert_promotion_restores_subject_enrollments(self):
        """Reverting swaps subject enrollments back to the source class."""
        math = Subject.objects.create(name='Math', code='MATH', short_name='Math', is_core=True)
        cs_b1_math = ClassSubject.objects.create(class_assigned=self.class_b1, subject=math, teacher=self.teacher)
        ClassSubject.objects.create(class_assigned=self.class_b2, subject=math, teacher=self.teacher)

        student, enrollment = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        StudentSubjectEnrollment.objects.create(student=student, class_subject=cs_b1_math)

        self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student.pk}': 'promote',
        })

        self.client.post(
            reverse('students:promotion_revert', args=[self.class_b1.pk])
        )

        self.assertTrue(
            StudentSubjectEnrollment.objects.get(
                student=student, class_subject__class_assigned=self.class_b1
            ).is_active
        )
        self.assertFalse(
            StudentSubjectEnrollment.objects.filter(
                student=student, class_subject__class_assigned=self.class_b2, is_active=True
            ).exists()
        )

    def test_revert_repeat_restores_student(self):
        """Reverting a repeat moves the student back to the original class."""
        class_b1b = Class.objects.create(
            level_type=Class.LevelType.BASIC,
            level_number=1, section='B', is_active=True,
        )
        student, enrollment = self.create_student_with_enrollment('Repeat', 'STU-002', self.class_b1)

        self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student.pk}': 'repeat',
            f'repeat_target_{student.pk}': str(class_b1b.pk),
        })

        response = self.client.post(
            reverse('students:promotion_revert', args=[self.class_b1.pk])
        )
        self.assertEqual(response.status_code, 302)

        student.refresh_from_db()
        enrollment.refresh_from_db()
        self.assertEqual(student.current_class, self.class_b1)
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)
        self.assertFalse(
            Enrollment.objects.filter(student=student, academic_year=self.next_year).exists()
        )

    def test_revert_graduation_restores_student(self):
        """Reverting a graduate restores ACTIVE status and the final-year class."""
        student, enrollment = self.create_student_with_enrollment('Senior', 'STU-003', self.class_shs3)

        self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_shs3.pk),
            'next_year': str(self.next_year.pk),
            f'action_{student.pk}': 'graduate',
        })

        response = self.client.post(
            reverse('students:promotion_revert', args=[self.class_shs3.pk])
        )
        self.assertEqual(response.status_code, 302)

        student.refresh_from_db()
        enrollment.refresh_from_db()
        self.assertEqual(student.status, Student.Status.ACTIVE)
        self.assertEqual(student.current_class, self.class_shs3)
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)

    def test_revert_skips_student_promoted_again(self):
        """A student who was promoted a second time after the first run isn't touched."""
        student, enrollment = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

        self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student.pk}': 'promote',
        })

        # Simulate the student having moved on again since the promotion.
        follow_on = Enrollment.objects.get(student=student, academic_year=self.next_year)
        follow_on.status = Enrollment.Status.WITHDRAWN
        follow_on.save(update_fields=['status'])

        response = self.client.post(
            reverse('students:promotion_revert', args=[self.class_b1.pk])
        )
        self.assertEqual(response.status_code, 302)

        # Original enrollment stays PROMOTED and the follow-on is untouched.
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.PROMOTED)
        follow_on.refresh_from_db()
        self.assertEqual(follow_on.status, Enrollment.Status.WITHDRAWN)


class PromotionIntegrationTests(PromotionTestCase):
    """Integration tests for the complete promotion workflow (static bucket model)."""

    def test_full_class_promotion_workflow(self):
        """Test complete workflow: view -> promote -> verify students in target class."""
        student1, _ = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        student2, _ = self.create_student_with_enrollment('Jane', 'STU-002', self.class_b1)

        # Step 1: View promotion page
        response = self.client.get(reverse('students:promotion'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('class_options', response.context)

        # Step 2: Process promotion with target_class_id
        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student1.pk}': 'promote',
            f'action_{student2.pk}': 'promote',
        })
        self.assertEqual(response.status_code, 302)

        # Step 3: Verify results
        old_enrollments = Enrollment.objects.filter(
            academic_year=self.current_year,
            status=Enrollment.Status.PROMOTED
        )
        self.assertEqual(old_enrollments.count(), 2)

        new_enrollments = Enrollment.objects.filter(
            academic_year=self.next_year,
            status=Enrollment.Status.ACTIVE
        )
        self.assertEqual(new_enrollments.count(), 2)

        # Source class is UNCHANGED
        self.class_b1.refresh_from_db()
        self.assertEqual(self.class_b1.level_number, 1)
        self.assertEqual(self.class_b1.name, 'B1-A')

        # Students are now in B2-A
        student1.refresh_from_db()
        student2.refresh_from_db()
        self.assertEqual(student1.current_class, self.class_b2)
        self.assertEqual(student2.current_class, self.class_b2)

    def test_enrollment_history_tracking(self):
        """Test that promotion creates proper enrollment history with separate classes."""
        student, original_enrollment = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

        self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student.pk}': 'promote',
        })

        enrollments = student.enrollments.order_by('academic_year__start_date')
        self.assertEqual(enrollments.count(), 2)

        first = enrollments[0]
        self.assertEqual(first.academic_year, self.current_year)
        self.assertEqual(first.status, Enrollment.Status.PROMOTED)
        self.assertEqual(first.class_assigned, self.class_b1)
        self.assertEqual(first.class_name, 'B1-A')

        second = enrollments[1]
        self.assertEqual(second.academic_year, self.next_year)
        # New enrollment points to the TARGET class
        self.assertEqual(second.class_assigned, self.class_b2)
        self.assertEqual(second.class_name, 'B2-A')
        self.assertEqual(second.status, Enrollment.Status.ACTIVE)
        self.assertEqual(second.promoted_from, first)

    def test_mixed_actions_in_same_class(self):
        """Test different actions for students in the same class."""
        # Create another B1 class for repeaters
        class_b1b = Class.objects.create(
            level_type=Class.LevelType.BASIC,
            level_number=1, section='B', is_active=True,
        )

        student1, _ = self.create_student_with_enrollment('Promote', 'STU-001', self.class_b1)
        student2, _ = self.create_student_with_enrollment('Repeat', 'STU-002', self.class_b1)
        student3, _ = self.create_student_with_enrollment('Skip', 'STU-003', self.class_b1)

        self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student1.pk}': 'promote',
            f'action_{student2.pk}': 'repeat',
            f'repeat_target_{student2.pk}': str(class_b1b.pk),
            f'action_{student3.pk}': 'skip',
        })

        # Student1: moved to B2-A (target class)
        student1.refresh_from_db()
        self.assertEqual(student1.current_class, self.class_b2)

        # Source class unchanged
        self.class_b1.refresh_from_db()
        self.assertEqual(self.class_b1.name, 'B1-A')

        # Student2: moved to B1-B (repeated)
        student2.refresh_from_db()
        self.assertEqual(student2.current_class, class_b1b)

        # Student3: no new enrollment
        self.assertFalse(
            Enrollment.objects.filter(student=student3, academic_year=self.next_year).exists()
        )


class StudentAdditionalFieldsTests(PromotionTestCase):
    """Tests for student health/ID/language fields, guardian religion, and sibling linking."""

    def test_create_student_saves_additional_fields(self):
        response = self.client.post(reverse('students:student_create'), {
            'first_name': 'Ama',
            'last_name': 'Mensah',
            'date_of_birth': '2012-05-01',
            'gender': 'F',
            'admission_number': 'STU-100',
            'admission_date': '2024-01-01',
            'status': Student.Status.ACTIVE,
            'blood_group': 'O+',
            'health_conditions': 'Asthma',
            'ghana_card_number': 'GHA-123456789-0',
            'nhis_number': 'NHIS-9999',
            'mother_tongue': 'Twi',
            'other_languages': 'English, French',
        })
        self.assertEqual(response.status_code, 302)

        student = Student.objects.get(admission_number='STU-100')
        self.assertEqual(student.blood_group, 'O+')
        self.assertEqual(student.health_conditions, 'Asthma')
        self.assertEqual(student.ghana_card_number, 'GHA-123456789-0')
        self.assertEqual(student.nhis_number, 'NHIS-9999')
        self.assertEqual(student.mother_tongue, 'Twi')
        self.assertEqual(student.other_languages, 'English, French')

    def test_edit_guardian_saves_religion(self):
        response = self.client.post(reverse('students:guardian_edit', args=[self.guardian.pk]), {
            'full_name': self.guardian.full_name,
            'phone_number': self.guardian.phone_number,
            'occupation': 'Trader',
            'religion': 'Christian',
        })
        self.assertEqual(response.status_code, 302)

        self.guardian.refresh_from_db()
        self.assertEqual(self.guardian.religion, 'Christian')

    def test_add_sibling_links_both_ways(self):
        """Linking a sibling is symmetrical - it shows up on both students."""
        student1, _ = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        student2, _ = self.create_student_with_enrollment('Jane', 'STU-002', self.class_b1)

        response = self.client.post(
            reverse('students:student_add_sibling', args=[student1.pk]),
            {'sibling_id': str(student2.pk)}
        )
        self.assertEqual(response.status_code, 302)

        self.assertIn(student2, student1.siblings.all())
        self.assertIn(student1, student2.siblings.all())

    def test_remove_sibling_unlinks_both_ways(self):
        student1, _ = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        student2, _ = self.create_student_with_enrollment('Jane', 'STU-002', self.class_b1)
        student1.siblings.add(student2)

        response = self.client.post(
            reverse('students:student_remove_sibling', args=[student1.pk, student2.pk])
        )
        self.assertEqual(response.status_code, 302)

        self.assertNotIn(student2, student1.siblings.all())
        self.assertNotIn(student1, student2.siblings.all())

    def test_cannot_link_self_as_sibling(self):
        student1, _ = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

        response = self.client.post(
            reverse('students:student_add_sibling', args=[student1.pk]),
            {'sibling_id': str(student1.pk)}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(student1.siblings.count(), 0)

    def test_sibling_search_excludes_self_and_existing(self):
        student1, _ = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        student2, _ = self.create_student_with_enrollment('Jane', 'STU-002', self.class_b1)
        student3, _ = self.create_student_with_enrollment('Jack', 'STU-003', self.class_b1)
        student1.siblings.add(student2)

        response = self.client.get(reverse('students:sibling_search'), {
            'sibling_q': 'STU-00', 'exclude': str(student1.pk)
        })
        self.assertEqual(response.status_code, 200)
        results = list(response.context['students'])
        # A genuine, unlinked match is found - guards against the search
        # silently always returning empty (e.g. reading the wrong GET param).
        self.assertIn(student3, results)
        self.assertNotIn(student1, results)
        self.assertNotIn(student2, results)

    def test_sibling_search_uses_its_own_query_param(self):
        """The search box shares a <form> with the unrelated guardian search
        box - htmx serializes the whole enclosing form on every request, so
        if both were named 'q', Django's QueryDict.get('q') would silently
        return whichever field rendered later in the DOM instead of what was
        typed here. Guard against that regression by asserting a plain 'q'
        param (mimicking the other field's name) is ignored.
        """
        student1, _ = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        student2, _ = self.create_student_with_enrollment('Jane', 'STU-002', self.class_b1)

        response = self.client.get(reverse('students:sibling_search'), {
            'q': 'STU-002', 'sibling_q': '', 'exclude': str(student1.pk)
        })
        self.assertEqual(list(response.context['students']), [])

        response = self.client.get(reverse('students:sibling_search'), {
            'q': '', 'sibling_q': 'STU-002', 'exclude': str(student1.pk)
        })
        self.assertIn(student2, list(response.context['students']))


class AccountHandoverViewTests(SchoolTestCase):
    """Student and guardian account flows always end in a hand-over the admin can use."""

    def setUp(self):
        super().setUp()
        self.client = TenantClient(self.tenant)
        User.objects.create_user(email='admin@school.com', password='adminpass123', is_school_admin=True)
        self.client.login(email='admin@school.com', password='adminpass123')

        self.guardian = Guardian.objects.create(
            full_name='Yaw Owusu', phone_number='0201234567', email='yaw@example.com',
        )
        self.student = Student.objects.create(
            first_name='Esi', last_name='Owusu', date_of_birth=date(2010, 1, 1), gender='F',
            admission_number='STU-2024-100', admission_date=date(2024, 1, 1),
        )
        self.student.add_guardian(self.guardian, Guardian.Relationship.FATHER, is_primary=True)

    # --- Students ---------------------------------------------------------

    def test_student_create_account_shows_password_and_whatsapps_guardian(self):
        from django.core import mail

        response = self.client.post(
            reverse('students:student_create_account', args=[self.student.pk]),
            {'email': 'esi@school.com'},
        )

        handover = response.context['handover']
        self.student.refresh_from_db()
        self.assertTrue(self.student.user.check_password(handover.temp_password))
        # Student has no phone of their own, so WhatsApp goes to the primary guardian.
        self.assertTrue(handover.whatsapp_url.startswith('https://wa.me/233201234567'))
        self.assertEqual(len(mail.outbox), 0)

    def test_student_reset_password(self):
        user = User.objects.create_user(email='esi@school.com', password='original-pass-1', is_student=True)
        self.student.user = user
        self.student.save(update_fields=['user'])
        url = reverse('students:student_reset_password', args=[self.student.pk])

        self.assertTemplateUsed(self.client.get(url), 'accounts/partials/reset_password_confirm.html')
        response = self.client.post(url)

        user.refresh_from_db()
        self.assertTrue(user.check_password(response.context['handover'].temp_password))
        self.assertTrue(user.must_change_password)

    # --- Guardians ----------------------------------------------------------

    def test_guardian_invite_shows_link_and_optionally_emails(self):
        from django.core import mail

        from accounts.testing import sending_account_emails
        from students.models import GuardianInvitation

        with sending_account_emails(self):
            response = self.client.post(
                reverse('students:guardian_send_invitation', args=[self.guardian.pk]),
                {'email': 'yaw@example.com', 'send_email': 'on'},
            )

        token = GuardianInvitation.objects.get(guardian=self.guardian).token
        self.assertIn(token, response.context['handover'].link)
        self.assertEqual(response.context['email_status'], 'queued')
        self.assertIn(token, mail.outbox[0].body)

    def test_guardian_share_invitation(self):
        from students.models import GuardianInvitation

        invitation = GuardianInvitation.create_for_guardian(self.guardian, 'yaw@example.com')

        response = self.client.get(
            reverse('students:guardian_share_invitation', args=[self.guardian.pk]),
        )

        self.assertIn(invitation.token, response.context['handover'].link)

    def test_guardian_reset_password(self):
        user = User.objects.create_user(email='yaw@example.com', password='original-pass-1', is_parent=True)
        self.guardian.user = user
        self.guardian.save(update_fields=['user'])

        response = self.client.post(
            reverse('students:guardian_reset_password', args=[self.guardian.pk]),
        )

        user.refresh_from_db()
        self.assertTrue(user.check_password(response.context['handover'].temp_password))
        self.assertTrue(user.must_change_password)


class PromotionReadinessTests(PromotionTestCase):
    """A class can't be promoted until its last-term report cards are done, unless overridden."""

    skip_readiness_check = False

    def setUp(self):
        super().setUp()
        from core.models import Term

        self.term1 = Term.objects.create(
            academic_year=self.current_year, name='First Term', term_number=1,
            start_date=date(2024, 9, 1), end_date=date(2024, 12, 15),
        )
        self.term3 = Term.objects.create(
            academic_year=self.current_year, name='Third Term', term_number=3,
            start_date=date(2025, 4, 20), end_date=date(2025, 7, 31),
        )
        self.student, self.enrollment = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

    def _make_current(self, term):
        from core.models import Term

        Term.objects.update(is_current=False)
        Term.objects.filter(pk=term.pk).update(is_current=True)
        cache.clear()

    def _promote(self, **extra):
        return self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{self.student.pk}': 'promote',
            **extra,
        }, HTTP_HX_REQUEST='true')

    def _was_promoted(self):
        self.enrollment.refresh_from_db()
        return self.enrollment.status == Enrollment.Status.PROMOTED

    def test_blocked_before_the_last_term(self):
        self._make_current(self.term1)

        response = self._promote()

        self.assertContains(response, 'still First Term')
        self.assertFalse(self._was_promoted())

    def test_missing_last_term_reports_only_remind(self):
        """Report cards can still be made after promotion, so missing ones
        are a reminder on the page, not a block."""
        from gradebook.models import TermReport

        self._make_current(self.term3)
        response = self.client.get(reverse('students:promotion_detail', args=[self.class_b1.pk]))
        self.assertContains(response, 'no Third Term report card yet')
        self.assertNotContains(response, 'name="promote_anyway"')

        TermReport.objects.create(student=self.student, term=self.term3)
        response = self.client.get(reverse('students:promotion_detail', args=[self.class_b1.pk]))
        self.assertNotContains(response, 'report card yet')

        TermReport.objects.filter(student=self.student).delete()
        self._promote()
        self.assertTrue(self._was_promoted())

    def test_suspended_student_does_not_hold_up_the_class(self):
        """Report cards are only made for active students, so a suspended one
        can't be required to have one - but is still promoted with the class."""
        from gradebook.models import TermReport

        self._make_current(self.term3)
        TermReport.objects.create(student=self.student, term=self.term3)
        suspended, suspended_enrollment = self.create_student_with_enrollment('Kojo', 'STU-002', self.class_b1)
        Student.objects.filter(pk=suspended.pk).update(status=Student.Status.SUSPENDED)

        self._promote(**{f'action_{suspended.pk}': 'promote'})

        self.assertTrue(self._was_promoted())
        suspended_enrollment.refresh_from_db()
        self.assertEqual(suspended_enrollment.status, Enrollment.Status.PROMOTED)

    def test_blocked_without_a_current_term(self):
        self.assertContains(self._promote(), 'No current term is set')
        self.assertFalse(self._was_promoted())

    def test_promote_anyway_overrides(self):
        self._make_current(self.term1)

        self._promote(promote_anyway='1')

        self.assertTrue(self._was_promoted())

    def test_detail_page_explains_and_offers_override(self):
        self._make_current(self.term1)

        response = self.client.get(reverse('students:promotion_detail', args=[self.class_b1.pk]))

        self.assertContains(response, "It's too early to promote")
        self.assertContains(response, 'name="promote_anyway"')


class LeavingOnPromotionTests(PromotionTestCase):
    """Students who left the school can be recorded as such while promoting."""

    def setUp(self):
        super().setUp()
        self.ama, self.ama_record = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        self.kofi, self.kofi_record = self.create_student_with_enrollment('Kofi', 'STU-002', self.class_b1)
        Enrollment.objects.update(entry_date=self.current_year.start_date)

    def _post(self, **data):
        return self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk), 'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{self.ama.pk}': 'promote', **data,
        }, HTTP_HX_REQUEST='true')

    def test_page_offers_every_choice(self):
        response = self.client.get(reverse('students:promotion_detail', args=[self.class_b1.pk]))
        for label in ('Promote', 'Repeat', 'Skip', 'Moved to another school', 'Withdrawn by parents', 'Stopped coming'):
            self.assertContains(response, label)

    def test_transferred_student_is_closed_off_with_date_and_note(self):
        response = self._post(**{
            f'action_{self.kofi.pk}': 'transferred_out',
            f'leave_date_{self.kofi.pk}': '2025-03-14',
            f'leave_note_{self.kofi.pk}': 'Left without telling the school',
        })

        self.assertContains(response, '1 promoted')
        self.assertContains(response, '1 recorded as left the school')
        self.kofi.refresh_from_db()
        self.kofi_record.refresh_from_db()
        self.assertEqual(self.kofi.status, Student.Status.TRANSFERRED)
        self.assertEqual(self.kofi_record.exit_type, Enrollment.ExitType.TRANSFERRED_OUT)
        self.assertEqual(self.kofi_record.exit_date, date(2025, 3, 15))  # first day gone
        self.assertEqual(self.kofi_record.exit_reason, 'Left without telling the school')
        self.assertFalse(Enrollment.objects.filter(student=self.kofi, academic_year=self.next_year).exists())
        # Nobody left waiting: the class is done.
        self.assertContains(
            self.client.get(reverse('students:promotion_detail', args=[self.class_b1.pk])),
            'already been processed',
        )

    def test_stopped_coming_without_a_date_leaves_today(self):
        from django.utils import timezone

        self._post(**{f'action_{self.kofi.pk}': 'dropped_out'})

        self.kofi.refresh_from_db()
        self.kofi_record.refresh_from_db()
        self.assertEqual(self.kofi.status, Student.Status.WITHDRAWN)
        self.assertEqual(self.kofi_record.exit_type, Enrollment.ExitType.DROPPED_OUT)
        self.assertEqual(self.kofi_record.exit_date, timezone.localdate())

    def test_bad_last_day_leaves_student_in_place(self):
        response = self._post(**{
            f'action_{self.kofi.pk}': 'withdrawn', f'leave_date_{self.kofi.pk}': '2099-01-01',
        })

        self.assertContains(response, 'in the future')
        self.kofi.refresh_from_db()
        self.assertEqual(self.kofi.status, Student.Status.ACTIVE)
        self.assertIsNone(Enrollment.objects.get(pk=self.kofi_record.pk).exit_date)

    def test_leaver_can_come_back(self):
        from students import enrollment as records

        self._post(**{f'action_{self.kofi.pk}': 'withdrawn', f'leave_date_{self.kofi.pk}': '2025-03-14'})
        self.kofi.refresh_from_db()
        old_status = self.kofi.status
        self.kofi.status = Student.Status.ACTIVE
        self.kofi.save()
        records.status_changed(self.kofi, old_status)

        self.assertTrue(records.open_records(self.kofi).exists())


class PromotionReviewFixTests(PromotionTestCase):
    """Undo keeps dropped subjects off; failures are shown, not a green box;
    SHS classes move up within their programme."""

    def _subjects(self, class_obj, *names):
        from academics.models import Subject

        made = []
        for name in names:
            subject, _ = Subject.objects.get_or_create(
                code=name[:4].upper(), defaults={'name': name, 'short_name': name[:4]},
            )
            made.append(ClassSubject.objects.create(class_assigned=class_obj, subject=subject, teacher=self.teacher))
        return made

    def _process(self, **data):
        return self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk), 'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk), **data,
        }, HTTP_HX_REQUEST='true')

    def _undo(self, class_obj=None):
        return self.client.post(
            reverse('students:promotion_revert', args=[(class_obj or self.class_b1).pk]), HTTP_HX_REQUEST='true',
        )

    def _active(self, student, class_subject):
        return StudentSubjectEnrollment.objects.get(student=student, class_subject=class_subject).is_active

    def test_undo_keeps_a_dropped_subject_off(self):
        maths, french = self._subjects(self.class_b1, 'Maths', 'French')
        self._subjects(self.class_b2, 'Maths')
        student, _ = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        StudentSubjectEnrollment.objects.create(student=student, class_subject=maths)
        StudentSubjectEnrollment.objects.create(student=student, class_subject=french, is_active=False)  # dropped

        self._process(**{f'action_{student.pk}': 'promote'})
        self.assertFalse(self._active(student, maths))
        self._undo()

        self.assertTrue(self._active(student, maths))
        self.assertFalse(self._active(student, french))

    def test_undo_of_a_same_class_repeat_keeps_a_dropped_subject_off(self):
        maths, french = self._subjects(self.class_b1, 'Maths', 'French')
        student, _ = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        StudentSubjectEnrollment.objects.create(student=student, class_subject=maths)
        StudentSubjectEnrollment.objects.create(student=student, class_subject=french, is_active=False)

        self._process(**{f'action_{student.pk}': 'repeat', f'repeat_target_{student.pk}': str(self.class_b1.pk)})
        self._undo()

        self.assertTrue(self._active(student, maths))
        self.assertFalse(self._active(student, french))

    def test_electives_carry_into_the_new_class(self):
        from academics.models import Subject

        maths, physics, french = self._subjects(self.class_b1, 'Maths', 'Physics', 'French')
        ClassSubject.objects.filter(pk__in=[physics.pk, french.pk]).update(auto_enroll=False)
        b2_maths, b2_physics = self._subjects(self.class_b2, 'Maths', 'Physics')
        ClassSubject.objects.filter(pk=b2_physics.pk).update(auto_enroll=False)
        b2_chemistry = ClassSubject.objects.create(
            class_assigned=self.class_b2, subject=Subject.objects.create(name='Chemistry', short_name='Chem'),
            teacher=self.teacher, auto_enroll=False,
        )
        student, _ = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        for cs in (maths, physics, french):
            StudentSubjectEnrollment.objects.create(student=student, class_subject=cs)

        response = self._process(**{f'action_{student.pk}': 'promote'})

        self.assertTrue(self._active(student, b2_maths))
        self.assertTrue(self._active(student, b2_physics))  # elective carried
        self.assertFalse(StudentSubjectEnrollment.objects.filter(student=student, class_subject=b2_chemistry).exists())
        self.assertContains(response, 'Ama Test: French')  # not taught in B2: choose a replacement

    def test_problems_are_shown_as_a_warning_listing_each_student(self):
        ok, _ = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        bad, _ = self.create_student_with_enrollment('Kofi', 'STU-002', self.class_b1)

        response = self._process(**{
            f'action_{ok.pk}': 'promote',
            f'action_{bad.pk}': 'withdrawn', f'leave_date_{bad.pk}': '2099-01-01',
        })

        self.assertContains(response, 'alert-warning')
        self.assertNotContains(response, 'alert-success')
        self.assertContains(response, '1 student not processed')
        self.assertContains(response, 'Kofi Test')
        self.assertContains(response, '1 promoted')

    def test_all_fine_is_still_green(self):
        student, _ = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        response = self._process(**{f'action_{student.pk}': 'promote'})
        self.assertContains(response, 'alert-success')

    def test_shs_class_moves_up_only_within_its_programme(self):
        science = Programme.objects.create(name='General Science', code='SCI')
        arts_2 = Class.objects.create(level_type='shs', level_number=2, section='A', programme=self.programme, is_active=True)
        science_2 = Class.objects.create(level_type='shs', level_number=2, section='A', programme=science, is_active=True)
        arts_1 = Class.objects.create(level_type='shs', level_number=1, section='A', programme=self.programme, is_active=True)
        science_1b = Class.objects.create(level_type='shs', level_number=1, section='B', programme=science, is_active=True)
        student, _ = self.create_student_with_enrollment('Ama', 'STU-001', arts_1)

        response = self.client.get(reverse('students:promotion_detail', args=[arts_1.pk]))
        self.assertContains(response, f'value="{arts_2.pk}"')
        self.assertNotContains(response, f'value="{science_2.pk}"')
        self.assertNotContains(response, f'value="{science_1b.pk}"')  # not offered to repeat in either

        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(arts_1.pk), 'next_year': str(self.next_year.pk),
            'target_class_id': str(science_2.pk), f'action_{student.pk}': 'promote',
        }, HTTP_HX_REQUEST='true')
        self.assertContains(response, 'Invalid target class')
        student.refresh_from_db()
        self.assertEqual(student.current_class, arts_1)

        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(arts_1.pk), 'next_year': str(self.next_year.pk),
            'target_class_id': str(arts_2.pk), f'action_{student.pk}': 'repeat',
            f'repeat_target_{student.pk}': str(science_1b.pk),
        }, HTTP_HX_REQUEST='true')
        self.assertContains(response, 'Invalid repeat target class')


class StudentLeavingTests(PromotionTestCase):
    """Record leaving and Re-admit on the student page."""

    def setUp(self):
        super().setUp()
        self.student, self.record = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        Enrollment.objects.update(entry_date=self.current_year.start_date)

    def _leave(self, **data):
        return self.client.post(reverse('students:student_leave', args=[self.student.pk]), data, HTTP_HX_REQUEST='true')

    def test_record_leaving_with_date_and_note(self):
        response = self._leave(exit_type='transferred_out', last_day='2025-02-28', note='Moved to Kumasi')

        self.assertEqual(response.status_code, 204)
        self.student.refresh_from_db()
        self.record.refresh_from_db()
        self.assertEqual(self.student.status, Student.Status.TRANSFERRED)
        self.assertEqual(
            (self.record.exit_type, self.record.exit_date, self.record.exit_reason),
            (Enrollment.ExitType.TRANSFERRED_OUT, date(2025, 3, 1), 'Moved to Kumasi'),
        )

    def test_bad_date_is_explained_and_nothing_changes(self):
        response = self._leave(exit_type='withdrawn', last_day='2024-01-01')

        self.assertContains(response, 'before they joined the class')
        self.student.refresh_from_db()
        self.assertEqual(self.student.status, Student.Status.ACTIVE)

    def test_menu_offers_leaving_then_readmit(self):
        detail = reverse('students:student_detail', args=[self.student.pk])
        self.assertContains(self.client.get(detail), 'Record leaving')

        self._leave(exit_type='dropped_out')
        response = self.client.get(detail)
        self.assertContains(response, 'Re-admit')
        self.assertNotContains(response, 'Record leaving')

    def test_readmit_into_a_class(self):
        from students import enrollment as records

        self._leave(exit_type='withdrawn', last_day='2025-02-28')
        response = self.client.post(
            reverse('students:student_readmit', args=[self.student.pk]), {'class_id': self.class_b1.pk},
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 204)
        self.student.refresh_from_db()
        self.assertEqual((self.student.status, self.student.current_class), (Student.Status.ACTIVE, self.class_b1))
        self.assertTrue(records.open_records(self.student).exists())

    def test_edit_form_offers_only_active_or_suspended(self):
        from students.forms import StudentForm

        values = [value for value, _ in StudentForm(instance=self.student).fields['status'].choices]
        self.assertEqual(values, ['active', 'suspended'])

        self._leave(exit_type='withdrawn')
        self.student.refresh_from_db()
        self.assertTrue(StudentForm(instance=self.student).fields['status'].disabled)


class PreDeployReviewTests(PromotionTestCase):
    """Problems found reviewing everything before deploying."""

    def _run_check(self, *args):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        call_command('check_enrollments', '--schema', self.tenant.schema_name, *args, stdout=out)
        return out.getvalue()

    def test_new_student_starts_on_their_admission_date(self):
        student = Student.objects.create(
            first_name='Esi', last_name='New', date_of_birth=date(2015, 1, 1), gender='F',
            admission_number='NEW-001', admission_date=date(2024, 10, 7),
            current_class=self.class_b1, status=Student.Status.ACTIVE,
        )
        record, created = Enrollment.sync_with_current_class(student)

        self.assertTrue(created)
        self.assertEqual(record.entry_date, date(2024, 10, 7))  # not the day they were typed in

    def test_leaving_after_promotion_keeps_why(self):
        from students import enrollment as records

        from datetime import timedelta

        from django.utils import timezone

        student, record = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        upcoming = records.move_up(record, self.class_b2, self.next_year)
        # Next year hasn't started yet: they're leaving over the holidays.
        Enrollment.objects.filter(pk=upcoming.pk).update(entry_date=timezone.localdate() + timedelta(days=30))
        Student.objects.filter(pk=student.pk).update(current_class=self.class_b2)
        student.refresh_from_db()

        records.record_leaving(student, Enrollment.ExitType.TRANSFERRED_OUT, note='Moved to Accra')

        self.assertFalse(Enrollment.objects.filter(student=student, academic_year=self.next_year).exists())
        record.refresh_from_db()
        self.assertIn('Left before starting B2-A: Transferred out - Moved to Accra', record.remarks)
        student.refresh_from_db()
        self.assertEqual(student.status, Student.Status.TRANSFERRED)

    def test_check_finds_and_reopens_a_wrongly_closed_record(self):
        student, record = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        Enrollment.objects.filter(pk=record.pk).update(
            status=Enrollment.Status.WITHDRAWN, exit_type=Enrollment.ExitType.WITHDRAWN, exit_date=date(2025, 3, 1),
        )

        self.assertIn('Ama Test: in B1-A', self._run_check())
        self.assertIn('Fixed 1 record(s)', self._run_check('--fix'))
        record.refresh_from_db()
        self.assertIsNone(record.exit_type)

    def test_graduates_still_get_their_last_report_cards(self):
        from core.models import Term

        term = Term.objects.create(
            academic_year=self.current_year, name='Third Term', term_number=3,
            start_date=date(2025, 4, 20), end_date=date(2025, 7, 31), is_current=True,
        )
        cache.clear()
        student, _ = self.create_student_with_enrollment('Ama', 'STU-001', self.class_shs3)
        Enrollment.objects.update(entry_date=self.current_year.start_date)
        self.client.post(reverse('students:promotion_process'), {
            'class_id': self.class_shs3.pk, 'next_year': self.next_year.pk, f'action_{student.pk}': 'graduate',
        }, HTTP_HX_REQUEST='true')
        student.refresh_from_db()
        self.assertEqual(student.status, Student.Status.GRADUATED)

        response = self.client.get(reverse('gradebook:report_distribution', args=[self.class_shs3.pk]))

        self.assertContains(response, 'Ama Test')
        self.assertTrue(term)


class PromotionSafetyTests(PromotionTestCase):
    """Promotion never moves students the admin didn't see, and handles input safely."""

    def _post(self, data):
        return self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            **data,
        }, HTTP_HX_REQUEST='true')

    def test_students_not_on_the_form_stay_put(self):
        seen, seen_enrollment = self.create_student_with_enrollment('Seen', 'STU-001', self.class_b1)
        unseen, unseen_enrollment = self.create_student_with_enrollment('Unseen', 'STU-002', self.class_b1)

        response = self._post({f'action_{seen.pk}': 'promote'})

        seen_enrollment.refresh_from_db()
        unseen_enrollment.refresh_from_db()
        unseen.refresh_from_db()
        self.assertEqual(seen_enrollment.status, Enrollment.Status.PROMOTED)
        self.assertEqual(unseen_enrollment.status, Enrollment.Status.ACTIVE)
        self.assertEqual(unseen.current_class, self.class_b1)
        self.assertContains(response, '1 not on your list left in place')

    def test_next_year_must_come_after_the_current_year(self):
        student, enrollment = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk),
            'next_year': str(self.current_year.pk),
            'target_class_id': str(self.class_b2.pk),
            f'action_{student.pk}': 'promote',
        }, HTTP_HX_REQUEST='true')

        self.assertContains(response, "doesn&#x27;t come after")
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)

    def test_result_escapes_names(self):
        Class.objects.filter(pk=self.class_b2.pk).update(name='B2 <i>x</i>')  # save() rebuilds names
        student, _ = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)

        response = self._post({f'action_{student.pk}': 'promote'})

        self.assertContains(response, 'B2 &lt;i&gt;x&lt;/i&gt;')
        self.assertNotContains(response, '<i>x</i>')

    def test_repeating_in_the_same_class_keeps_electives(self):
        subject = Subject.objects.create(name='French', short_name='FRE', code='FRE')
        elective = ClassSubject.objects.create(
            class_assigned=self.class_b1, subject=subject, teacher=self.teacher, auto_enroll=False,
        )
        student, _ = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        StudentSubjectEnrollment.objects.create(student=student, class_subject=elective, is_active=True)

        self._post({
            f'action_{student.pk}': 'repeat',
            f'repeat_target_{student.pk}': str(self.class_b1.pk),
        })

        self.assertTrue(StudentSubjectEnrollment.objects.get(student=student, class_subject=elective).is_active)


class StudentDeleteTests(PromotionTestCase):
    """Only mistaken entries can be deleted, and their login goes with them."""

    def _delete(self, student):
        return self.client.post(reverse('students:student_delete', args=[student.pk]), HTTP_HX_REQUEST='true')

    def test_deleting_removes_a_student_only_login(self):
        student, _ = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        student.user = User.objects.create_user(email='john@school.com', password='x', is_student=True)
        student.save(update_fields=['user'])

        self._delete(student)

        self.assertFalse(Student.objects.filter(pk=student.pk).exists())
        self.assertFalse(User.objects.filter(email='john@school.com').exists())

    def test_login_with_another_role_keeps_that_role(self):
        student, _ = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        user = User.objects.create_user(email='parent@school.com', password='x', is_student=True, is_parent=True)
        student.user = user
        student.save(update_fields=['user'])

        self._delete(student)

        user.refresh_from_db()
        self.assertFalse(user.is_student)
        self.assertTrue(user.is_parent)

    def test_class_history_blocks_deletion(self):
        student, enrollment = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        enrollment.status = Enrollment.Status.PROMOTED
        enrollment.save(update_fields=['status'])

        response = self._delete(student)

        self.assertContains(response, "can't be deleted")
        self.assertContains(response, 'class history')
        self.assertTrue(Student.objects.filter(pk=student.pk).exists())

    def test_scholarship_blocks_deletion(self):
        from finance.models import Scholarship, StudentScholarship

        student, _ = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        scholarship = Scholarship.objects.create(
            name='Bursary', discount_type=Scholarship.DISCOUNT_TYPE_CHOICES[0][0], discount_value=10,
        )
        StudentScholarship.objects.create(student=student, scholarship=scholarship, academic_year=self.current_year)

        response = self._delete(student)

        self.assertContains(response, '1 scholarship')
        self.assertTrue(Student.objects.filter(pk=student.pk).exists())

    def test_confirmation_shows_names_as_written(self):
        student, _ = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        student.last_name = "O'Neil"
        student.save(update_fields=['last_name'])

        response = self.client.get(reverse('students:student_delete', args=[student.pk]), HTTP_HX_REQUEST='true')

        self.assertContains(response, 'Delete Ama O&#x27;Neil?')
        self.assertNotContains(response, '\\u0027')

    def test_refusal_lists_every_reason_and_offers_record_leaving(self):
        from academics.models import AttendanceRecord, AttendanceSession
        from finance.models import Scholarship, StudentScholarship

        student, _ = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        scholarship = Scholarship.objects.create(
            name='Bursary', discount_type=Scholarship.DISCOUNT_TYPE_CHOICES[0][0], discount_value=10,
        )
        StudentScholarship.objects.create(student=student, scholarship=scholarship, academic_year=self.current_year)
        for day in (date(2025, 1, 6), date(2025, 1, 7)):
            session = AttendanceSession.objects.create(class_assigned=self.class_b1, date=day)
            AttendanceRecord.objects.create(session=session, student=student, status='P')

        response = self.client.get(reverse('students:student_delete', args=[student.pk]), HTTP_HX_REQUEST='true')

        self.assertContains(response, '2 days on attendance registers')
        self.assertContains(response, '1 scholarship')
        self.assertContains(response, 'Did they leave the school?')
        self.assertContains(response, reverse('students:student_leave', args=[student.pk]))

    def test_refusal_for_a_student_who_left_says_nothing_more_to_do(self):
        from finance.models import Scholarship, StudentScholarship

        student, _ = self.create_student_with_enrollment('John', 'STU-001', self.class_b1)
        scholarship = Scholarship.objects.create(
            name='Bursary', discount_type=Scholarship.DISCOUNT_TYPE_CHOICES[0][0], discount_value=10,
        )
        StudentScholarship.objects.create(student=student, scholarship=scholarship, academic_year=self.current_year)
        student.status = Student.Status.TRANSFERRED
        student.save(update_fields=['status'])

        response = self.client.get(reverse('students:student_delete', args=[student.pk]), HTTP_HX_REQUEST='true')

        self.assertContains(response, 'has already left the school')
        self.assertNotContains(response, reverse('students:student_leave', args=[student.pk]))


class PromotionStageTests(PromotionTestCase):
    """Students move between stages (KG -> Basic); only true leavers graduate."""

    def _cls(self, level_type, number, section='A'):
        return Class.objects.create(level_type=level_type, level_number=number, section=section, is_active=True)

    def _post(self, source, target, student):
        return self.client.post(reverse('students:promotion_process'), {
            'class_id': str(source.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(target.pk) if target else '',
            f'action_{student.pk}': 'promote',
        }, HTTP_HX_REQUEST='true')

    def test_kg2_is_promoted_to_basic_1(self):
        kg2 = self._cls(Class.LevelType.KG, 2)
        student, enrollment = self.create_student_with_enrollment('Ama', 'STU-001', kg2)

        detail = self.client.get(reverse('students:promotion_detail', args=[kg2.pk]))
        self.assertEqual(detail.context['natural_target_pk'], str(self.class_b1.pk))
        self.assertFalse(detail.context['is_final'])

        self._post(kg2, self.class_b1, student)

        student.refresh_from_db()
        enrollment.refresh_from_db()
        self.assertEqual(student.status, Student.Status.ACTIVE)
        self.assertEqual(student.current_class, self.class_b1)
        self.assertEqual(enrollment.status, Enrollment.Status.PROMOTED)

    def test_each_stage_feeds_the_next(self):
        from students.views.promotion import _next_level

        school = {('creche', 2), ('nursery', 1), ('nursery', 2), ('kg', 1), ('kg', 2), ('basic', 1)}

        def next_of(level_type, number):
            return _next_level(Class(level_type=level_type, level_number=number), school)

        self.assertEqual(next_of('creche', 2), ('nursery', 1))
        self.assertEqual(next_of('nursery', 1), ('nursery', 2))
        self.assertEqual(next_of('nursery', 2), ('kg', 1))
        self.assertEqual(next_of('kg', 2), ('basic', 1))
        self.assertEqual(next_of('basic', 1), ('basic', 2))

    def test_early_years_skip_classes_the_school_does_not_have(self):
        """One creche class, then KG: Creche 1 moves up to KG 1."""
        from students.views.promotion import _next_level

        def next_of(level_type, number, school):
            return _next_level(Class(level_type=level_type, level_number=number), school)

        creche_then_kg = {('creche', 1), ('kg', 1), ('kg', 2), ('basic', 1)}
        self.assertEqual(next_of('creche', 1, creche_then_kg), ('kg', 1))
        self.assertEqual(next_of('nursery', 2, {('nursery', 2), ('basic', 1)}), ('basic', 1))
        # Basic keeps strict steps, even with a class missing
        self.assertEqual(next_of('basic', 2, {('basic', 2), ('basic', 4)}), ('basic', 3))

        creche1 = self._cls(Class.LevelType.CRECHE, 1)
        kg1 = self._cls(Class.LevelType.KG, 1)
        detail = self.client.get(reverse('students:promotion_detail', args=[creche1.pk]))
        self.assertEqual(detail.context['natural_target_pk'], str(kg1.pk))

    def test_kg2_graduates_in_a_kindergarten_only_school(self):
        from students.views.promotion import _is_final_level

        kg2 = self._cls(Class.LevelType.KG, 2)
        Class.objects.filter(level_type=Class.LevelType.BASIC).update(is_active=False)

        self.assertTrue(_is_final_level(kg2))

    def test_basic_6_graduates_only_without_jhs(self):
        from students.views.promotion import _is_final_level

        b6 = self._cls(Class.LevelType.BASIC, 6)
        self.assertTrue(_is_final_level(b6))

        self._cls(Class.LevelType.BASIC, 7)
        self.assertFalse(_is_final_level(b6))

    def test_basic_9_and_shs_3_still_graduate(self):
        from students.views.promotion import _is_final_level

        self.assertTrue(_is_final_level(self._cls(Class.LevelType.BASIC, 9)))
        self.assertTrue(_is_final_level(self.class_shs3))

    def test_target_from_another_stage_is_rejected(self):
        kg2 = self._cls(Class.LevelType.KG, 2)
        student, enrollment = self.create_student_with_enrollment('Ama', 'STU-001', kg2)

        response = self._post(kg2, self.class_b2, student)

        self.assertContains(response, 'Invalid target class')
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)


class PromotionProgressLabelTests(PromotionTestCase):
    """The class picker shows promoted classes as done, not as empty."""

    def _labels(self):
        response = self.client.get(reverse('students:promotion'))
        return {label.split(' (')[0]: label for _, label in response.context['class_options']}

    def test_labels_follow_progress(self):
        first, first_enrollment = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        second, _ = self.create_student_with_enrollment('Kofi', 'STU-002', self.class_b1)
        self.assertEqual(self._labels()['B1-A'], 'B1-A (2 students)')

        first_enrollment.status = Enrollment.Status.PROMOTED
        first_enrollment.save(update_fields=['status'])
        self.assertEqual(self._labels()['B1-A'], 'B1-A (1 left, 1 done)')

        Enrollment.objects.filter(student=second).update(status=Enrollment.Status.PROMOTED)
        self.assertEqual(self._labels()['B1-A'], 'B1-A (all 2 done ✓)')

        self.assertEqual(self._labels()['B2-A'], 'B2-A (no students) - Empty')


class FormatAgeTests(TestCase):
    """Ages read naturally at every stage, from newborns to SHS."""

    def test_ages(self):
        from students.models import format_age

        today = date(2026, 12, 6)
        cases = [
            (date(2026, 12, 4), 'under a week'),
            (date(2026, 11, 20), '2 weeks'),
            (date(2026, 11, 6), '1 month'),
            (date(2026, 4, 10), '7 months'),
            (date(2026, 4, 6), '8 months'),
            (date(2025, 12, 6), '1 year'),
            (date(2025, 10, 1), '1 year 2 months'),
            (date(2021, 1, 15), '5 years 10 months'),
            (date(2020, 6, 1), '6 years'),
            (date(2012, 12, 7), '13 years'),
            (date(2012, 12, 6), '14 years'),
        ]
        for born, expected in cases:
            with self.subTest(born=born):
                self.assertEqual(format_age(born, today), expected)

    def test_month_ends_and_leap_days(self):
        from students.models import format_age

        self.assertEqual(format_age(date(2024, 1, 31), date(2024, 2, 29)), '4 weeks')
        self.assertEqual(format_age(date(2024, 1, 31), date(2024, 3, 1)), '1 month')
        self.assertEqual(format_age(date(2024, 2, 29), date(2025, 2, 28)), '11 months')
        self.assertEqual(format_age(date(2024, 2, 29), date(2025, 3, 1)), '1 year')

    def test_missing_or_future_birth_date(self):
        from students.models import format_age

        self.assertEqual(format_age(None, date(2026, 12, 6)), '—')
        self.assertEqual(format_age(date(2027, 1, 1), date(2026, 12, 6)), '—')

    def test_whole_year_age_unchanged(self):
        student = Student(date_of_birth=date(date.today().year - 10, 1, 1))  # 1 Jan has always passed
        self.assertEqual(student.age, 10)


class PromotionIntegrityTests(PromotionTestCase):
    """Promotion works from records that always match the class a student is in."""

    def _post(self, data, source=None):
        source = source or self.class_b1
        return self.client.post(reverse('students:promotion_process'), {
            'class_id': str(source.pk),
            'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk),
            **data,
        }, HTTP_HX_REQUEST='true')

    def _detail(self, cls):
        return self.client.get(reverse('students:promotion_detail', args=[cls.pk]), HTTP_HX_REQUEST='true')

    def test_change_of_class_moves_the_record_for_the_year(self):
        b1_b = Class.objects.create(level_type=Class.LevelType.BASIC, level_number=1, section='B', is_active=True)
        student, enrollment = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)

        # On class pages a change of class is: remove from B1-A, add to B1-B.
        self.client.post(reverse('academics:class_student_remove', args=[self.class_b1.pk, student.pk]),
                         HTTP_HX_REQUEST='true')
        self.client.post(reverse('academics:class_student_enroll', args=[b1_b.pk]),
                         {'students': [student.pk]}, HTTP_HX_REQUEST='true')

        enrollment.refresh_from_db()
        self.assertEqual(enrollment.class_assigned, b1_b)
        self.assertEqual(enrollment.academic_year, self.current_year)
        self.assertEqual(Enrollment.objects.filter(student=student).count(), 1)
        self.assertContains(self._detail(b1_b), 'Ama')
        self.assertNotContains(self._detail(self.class_b1), 'Ama')

    def test_form_teacher_change_of_class_moves_the_record_too(self):
        b1_b = Class.objects.create(level_type=Class.LevelType.BASIC, level_number=1, section='B', is_active=True)
        self.teacher.user = User.objects.create_user(email='form@school.com', password='testpass123', is_teacher=True)
        self.teacher.save(update_fields=['user'])
        Class.objects.filter(pk__in=[self.class_b1.pk, b1_b.pk]).update(class_teacher=self.teacher)
        student, enrollment = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        teacher = TenantClient(self.tenant)
        teacher.login(email='form@school.com', password='testpass123')

        # A class teacher can't take a student out of a class; that's the office's
        refused = teacher.post(reverse('core:remove_student', args=[self.class_b1.pk, student.pk]), HTTP_HX_REQUEST='true')
        self.assertEqual(refused.status_code, 403)
        student.refresh_from_db()
        self.assertEqual(student.current_class, self.class_b1)

        self.client.post(reverse('academics:class_student_remove', args=[self.class_b1.pk, student.pk]), HTTP_HX_REQUEST='true')
        teacher.post(reverse('core:enroll_student', args=[b1_b.pk]), {'student_id': student.pk}, HTTP_HX_REQUEST='true')

        student.refresh_from_db()
        enrollment.refresh_from_db()
        self.assertEqual(student.current_class, b1_b)
        self.assertEqual(enrollment.class_assigned, b1_b)

    def test_student_taken_out_of_a_class_leaves_its_register(self):
        """Put in the wrong class and taken out: off that class's lists, on the right one's."""
        from students.rosters import class_counts, students_in_class

        student, _ = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        other, _ = self.create_student_with_enrollment('Kofi', 'STU-002', self.class_b1)
        self.assertIn(student, students_in_class(self.class_b1))

        self.client.post(reverse('academics:class_student_remove', args=[self.class_b1.pk, student.pk]),
                         HTTP_HX_REQUEST='true')
        self.assertEqual(list(students_in_class(self.class_b1)), [other])
        self.assertEqual(class_counts([self.class_b1]).get(self.class_b1.pk), 1)
        register = self.client.get(reverse('academics:class_attendance_take', args=[self.class_b1.pk]))
        self.assertContains(register, 'Kofi')
        self.assertNotContains(register, 'Ama')

        # The office can find them again on the Students page
        no_class = self.client.get(reverse('students:index'), {'class': 'none'})
        self.assertEqual([s.pk for s in no_class.context['students']], [student.pk])

        b1_b = Class.objects.create(level_type=Class.LevelType.BASIC, level_number=1, section='B', is_active=True)
        student.current_class = b1_b
        student.save()
        Enrollment.sync_with_current_class(student)
        self.assertIn(student, students_in_class(b1_b))

    def test_student_removed_from_class_is_flagged_and_left_in_place(self):
        student, enrollment = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        other, _ = self.create_student_with_enrollment('Kofi', 'STU-002', self.class_b1)

        self.client.post(reverse('academics:class_student_remove', args=[self.class_b1.pk, student.pk]),
                         HTTP_HX_REQUEST='true')

        self.assertContains(self._detail(self.class_b1), '1 student needs a class')
        response = self._post({f'action_{student.pk}': 'promote', f'action_{other.pk}': 'promote'})
        self.assertContains(response, '1 with no class left in place')
        enrollment.refresh_from_db()
        student.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)
        self.assertIsNone(student.current_class)

    def test_unknown_action_moves_nobody(self):
        student, enrollment = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)

        response = self._post({f'action_{student.pk}': 'demote'})

        self.assertContains(response, 'unknown action')
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)

    def test_suspended_students_move_up_but_cannot_graduate(self):
        student, enrollment = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        Student.objects.filter(pk=student.pk).update(status=Student.Status.SUSPENDED)

        self._post({f'action_{student.pk}': 'promote'})

        student.refresh_from_db()
        self.assertEqual(student.current_class, self.class_b2)
        self.assertEqual(student.status, Student.Status.SUSPENDED)

        leaver, leaver_enrollment = self.create_student_with_enrollment('Kofi', 'STU-002', self.class_shs3)
        Student.objects.filter(pk=leaver.pk).update(status=Student.Status.SUSPENDED)
        response = self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_shs3.pk), 'next_year': str(self.next_year.pk),
            f'action_{leaver.pk}': 'graduate',
        }, HTTP_HX_REQUEST='true')
        self.assertContains(response, 'lift the suspension')
        leaver_enrollment.refresh_from_db()
        self.assertEqual(leaver_enrollment.status, Enrollment.Status.ACTIVE)

    def test_existing_next_year_record_gives_a_clear_message(self):
        student, enrollment = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        Enrollment.objects.create(student=student, academic_year=self.next_year, class_assigned=self.class_b2)

        response = self._post({f'action_{student.pk}': 'promote'})

        self.assertContains(response, f'already has a class for {self.next_year}')
        self.assertNotContains(response, 'duplicate key')
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)

    def test_undo_refuses_students_already_billed_for_next_year(self):
        from decimal import Decimal

        from core.models import Term
        from finance.models import Invoice

        student, enrollment = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        self._post({f'action_{student.pk}': 'promote'})
        term = Term.objects.create(academic_year=self.next_year, name='First Term', term_number=1,
                                   start_date=date(2025, 9, 1), end_date=date(2025, 12, 15))
        Invoice.objects.create(student=student, academic_year=self.next_year, term=term,
                               due_date=date(2025, 10, 1), total_amount=Decimal('100'))

        response = self.client.post(reverse('students:promotion_revert', args=[self.class_b1.pk]),
                                    HTTP_HX_REQUEST='true')

        self.assertIn('already billed', json.loads(response['HX-Trigger'])['showToast']['message'])
        student.refresh_from_db()
        self.assertEqual(student.current_class, self.class_b2)


class YearSwitchTests(PromotionTestCase):
    """A later year can't become current while students are still waiting in this one."""

    def _set_current(self, year):
        return self.client.post(reverse('core:academic_year_set_current', args=[year.pk]), HTTP_HX_REQUEST='true')

    def test_refused_while_students_wait_then_allowed(self):
        student, _ = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)

        response = self._set_current(self.next_year)

        message = json.loads(response['HX-Trigger'])['showToast']['message']
        self.assertIn('1 student waiting', message)
        self.assertIn('B1-A: 1', message)
        self.next_year.refresh_from_db()
        self.assertFalse(self.next_year.is_current)

        self.client.post(reverse('students:promotion_process'), {
            'class_id': str(self.class_b1.pk), 'next_year': str(self.next_year.pk),
            'target_class_id': str(self.class_b2.pk), f'action_{student.pk}': 'promote',
        }, HTTP_HX_REQUEST='true')
        self._set_current(self.next_year)
        self.next_year.refresh_from_db()
        self.assertTrue(self.next_year.is_current)

    def test_withdrawn_students_do_not_hold_the_year(self):
        student, _ = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        Student.objects.filter(pk=student.pk).update(status=Student.Status.WITHDRAWN)

        self._set_current(self.next_year)

        self.next_year.refresh_from_db()
        self.assertTrue(self.next_year.is_current)

    def test_switching_back_is_allowed(self):
        AcademicYear.objects.filter(pk=self.next_year.pk).update(is_current=True)
        AcademicYear.objects.filter(pk=self.current_year.pk).update(is_current=False)
        Enrollment.objects.create(
            student=self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)[0],
            academic_year=self.next_year, class_assigned=self.class_b1,
        )

        self._set_current(self.current_year)

        self.current_year.refresh_from_db()
        self.assertTrue(self.current_year.is_current)

    def test_year_form_refuses_too(self):
        from django.core.exceptions import ValidationError

        self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        self.next_year.is_current = True

        with self.assertRaises(ValidationError) as caught:
            self.next_year.save()
        self.assertIn('is_current', caught.exception.message_dict)


class PromotionMovedStudentsTests(PromotionTestCase):
    """Students recorded in a class but since moved to another are told apart
    from those with no class, and their records can follow them."""

    def setUp(self):
        super().setUp()
        self.class_b1_b = Class.objects.create(
            level_type=Class.LevelType.BASIC, level_number=1, section='B', is_active=True,
        )
        self.moved, self.moved_enrollment = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        self.dropped, _ = self.create_student_with_enrollment('Kojo', 'STU-002', self.class_b1)
        # Moved before records followed changes of class.
        Student.objects.filter(pk=self.moved.pk).update(current_class=self.class_b1_b)
        Student.objects.filter(pk=self.dropped.pk).update(current_class=None)

    def test_warnings_tell_moved_and_classless_apart(self):
        response = self.client.get(reverse('students:promotion_detail', args=[self.class_b1.pk]))

        self.assertContains(response, '1 student moved to another class')
        self.assertContains(response, '(now in B1-B)')
        self.assertContains(response, '1 student needs a class')
        self.assertContains(response, reverse('students:promotion_follow_moves', args=[self.class_b1.pk]))

    def test_move_records_puts_them_in_their_class(self):
        response = self.client.post(
            reverse('students:promotion_follow_moves', args=[self.class_b1.pk]), HTTP_HX_REQUEST='true',
        )

        self.assertIn('Moved 1 record', response['HX-Trigger'])
        self.moved_enrollment.refresh_from_db()
        self.assertEqual(self.moved_enrollment.class_assigned, self.class_b1_b)
        self.assertNotContains(response, 'moved to another class')
        self.assertContains(response, '1 student needs a class')


class AdmittedDuringPromotionTests(PromotionTestCase):
    """A student placed in a class whose promotion has started joins next year,
    so they aren't promoted again or left holding up the year switch."""

    def _admit(self, class_obj, admission_number='NEW-001'):
        student = Student.objects.create(
            first_name='New', last_name='Pupil', date_of_birth=date(2015, 1, 1), gender='F',
            admission_number=admission_number, admission_date=date(2025, 8, 1),
            current_class=class_obj, status=Student.Status.ACTIVE,
        )
        enrollment, created = Enrollment.sync_with_current_class(student)
        self.assertTrue(created)
        return student, enrollment

    def _promote_b1(self):
        student, _ = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        self.client.post(reverse('students:promotion_process'), {
            'class_id': self.class_b1.pk, 'next_year': self.next_year.pk,
            'target_class_id': self.class_b2.pk, f'action_{student.pk}': 'promote',
        }, HTTP_HX_REQUEST='true')
        return student

    def test_before_promotion_joins_this_year(self):
        _, enrollment = self._admit(self.class_b2)
        self.assertEqual(enrollment.academic_year, self.current_year)

    def test_class_promoted_into_joins_next_year(self):
        self._promote_b1()
        # B2-A itself hasn't been promoted yet: its own B2 students are still waiting.
        self.create_student_with_enrollment('Kofi', 'STU-002', self.class_b2)

        student, enrollment = self._admit(self.class_b2)

        self.assertEqual(enrollment.academic_year, self.next_year)
        Class.objects.create(level_type=Class.LevelType.BASIC, level_number=3, section='A', is_active=True)
        response = self.client.get(reverse('students:promotion_detail', args=[self.class_b2.pk]))
        self.assertContains(response, 'Kofi')
        self.assertNotContains(response, 'New Pupil')
        from students.models import unfinished_enrollments
        self.assertEqual(
            list(unfinished_enrollments(self.current_year).values_list('student__first_name', flat=True)),
            ['Kofi'],
        )

    def test_class_promoted_out_of_joins_next_year(self):
        self._promote_b1()  # nothing promoted into B1-A, but its own group has moved on

        _, enrollment = self._admit(self.class_b1)

        self.assertEqual(enrollment.academic_year, self.next_year)
        self.assertFalse(Enrollment.objects.filter(
            academic_year=self.current_year, status=Enrollment.Status.ACTIVE,
        ).exists())

    def test_not_on_this_terms_gradebook_roster(self):
        from core.models import Term
        from gradebook.term_scope import TermScope

        self._promote_b1()
        kofi, _ = self.create_student_with_enrollment('Kofi', 'STU-002', self.class_b2)
        newcomer, _ = self._admit(self.class_b2)
        term = Term.objects.create(
            academic_year=self.current_year, term_number=3, name='Term 3',
            start_date=date(2025, 4, 20), end_date=date(2025, 7, 31), is_current=True,
        )

        roster = set(TermScope(term=term, current=term).students(self.class_b2))

        self.assertIn(kofi, roster)
        self.assertNotIn(newcomer, roster)


class DatedEnrollmentTests(PromotionTestCase):
    """Release A of dated class records: every write fills entry/exit dates
    and types, kept in step with the old ``status`` column."""

    def _process(self, class_obj, student, action, **extra):
        data = {'class_id': class_obj.pk, 'next_year': self.next_year.pk, f'action_{student.pk}': action}
        data.update(extra)
        return self.client.post(reverse('students:promotion_process'), data, HTTP_HX_REQUEST='true')

    def _edit_status(self, student, status):
        """Leave (Record leaving) or come back (Re-admit) through the student page."""
        student.refresh_from_db()
        if status == Student.Status.ACTIVE:
            response = self.client.post(
                reverse('students:student_readmit', args=[student.pk]),
                {'class_id': student.current_class_id}, HTTP_HX_REQUEST='true',
            )
        else:
            exit_type = {Student.Status.WITHDRAWN: 'withdrawn', Student.Status.TRANSFERRED: 'transferred_out'}[status]
            response = self.client.post(
                reverse('students:student_leave', args=[student.pk]), {'exit_type': exit_type}, HTTP_HX_REQUEST='true',
            )
        self.assertEqual(response.status_code, 204, response.content[:300])

    def test_old_style_writes_fill_the_dated_fields(self):
        _, enrollment = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        self.assertEqual(enrollment.entry_type, Enrollment.EntryType.NEW_ADMISSION)
        self.assertIsNotNone(enrollment.entry_date)
        self.assertIsNone(enrollment.exit_type)

        enrollment = Enrollment.objects.get(pk=enrollment.pk)
        enrollment.status = Enrollment.Status.GRADUATED
        enrollment.save(update_fields=['status', 'updated_at'])

        enrollment.refresh_from_db()
        self.assertEqual(enrollment.exit_type, Enrollment.ExitType.GRADUATED)
        self.assertEqual(enrollment.exit_date, date(2025, 8, 1))

    def test_promotion_dates_meet_on_next_years_first_day(self):
        student, enrollment = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        self._process(self.class_b1, student, 'promote', target_class_id=self.class_b2.pk)

        enrollment.refresh_from_db()
        follow_on = Enrollment.objects.get(promoted_from=enrollment)
        self.assertEqual(enrollment.exit_type, Enrollment.ExitType.PROMOTED)
        self.assertEqual(enrollment.status, Enrollment.Status.PROMOTED)
        self.assertEqual(enrollment.exit_date, self.next_year.start_date)
        self.assertEqual(follow_on.entry_date, self.next_year.start_date)
        self.assertEqual(follow_on.entry_type, Enrollment.EntryType.PROMOTED)
        self.assertEqual(follow_on.created_by, self.admin_user)
        self.assertIsNone(follow_on.exit_type)

    def test_repeat_and_graduate_record_their_exits(self):
        repeater, repeat_record = self.create_student_with_enrollment('Kofi', 'STU-002', self.class_b1)
        self._process(self.class_b1, repeater, 'repeat',
                      **{'target_class_id': self.class_b2.pk, f'repeat_target_{repeater.pk}': self.class_b1.pk})
        graduate, grad_record = self.create_student_with_enrollment('Esi', 'STU-003', self.class_shs3)
        self._process(self.class_shs3, graduate, 'graduate')

        repeat_record.refresh_from_db()
        grad_record.refresh_from_db()
        self.assertEqual(repeat_record.exit_type, Enrollment.ExitType.REPEATED)
        self.assertEqual(
            Enrollment.objects.get(promoted_from=repeat_record).entry_type, Enrollment.EntryType.REPEATED,
        )
        self.assertEqual(grad_record.exit_type, Enrollment.ExitType.GRADUATED)
        self.assertEqual(grad_record.exit_date, date(2025, 8, 1))

    def test_undo_reopens_the_record(self):
        student, enrollment = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        self._process(self.class_b1, student, 'promote', target_class_id=self.class_b2.pk)
        self.client.post(reverse('students:promotion_revert', args=[self.class_b1.pk]), HTTP_HX_REQUEST='true')

        enrollment.refresh_from_db()
        self.assertIsNone(enrollment.exit_type)
        self.assertIsNone(enrollment.exit_date)
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)

    def test_withdrawing_closes_the_record_and_coming_back_reopens_it(self):
        from django.utils import timezone

        student, enrollment = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)

        self._edit_status(student, Student.Status.WITHDRAWN)
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.exit_type, Enrollment.ExitType.WITHDRAWN)
        self.assertEqual(enrollment.status, Enrollment.Status.WITHDRAWN)
        self.assertEqual(enrollment.exit_date, timezone.localdate())
        self.assertEqual(enrollment.closed_by, self.admin_user)

        self._edit_status(student, Student.Status.ACTIVE)
        enrollment.refresh_from_db()
        self.assertIsNone(enrollment.exit_type)
        self.assertEqual(enrollment.status, Enrollment.Status.ACTIVE)

    def test_readmitted_in_a_later_year_gets_a_new_record(self):
        student, first = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        self._edit_status(student, Student.Status.WITHDRAWN)
        # The school moves on to next year (nobody left waiting in this one).
        self.next_year.is_current = True
        self.next_year.save()
        cache.clear()

        self._edit_status(student, Student.Status.ACTIVE)

        first.refresh_from_db()
        self.assertEqual(first.exit_type, Enrollment.ExitType.WITHDRAWN)
        new = Enrollment.objects.get(student=student, academic_year=self.next_year)
        self.assertEqual(new.entry_type, Enrollment.EntryType.READMITTED)
        self.assertIsNone(new.exit_type)

    def test_admission_after_promotion_starts_on_next_years_first_day(self):
        student, _ = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        self._process(self.class_b1, student, 'promote', target_class_id=self.class_b2.pk)
        newcomer = Student.objects.create(
            first_name='New', last_name='Pupil', date_of_birth=date(2015, 1, 1), gender='F',
            admission_number='NEW-001', admission_date=date(2025, 8, 1),
            current_class=self.class_b2, status=Student.Status.ACTIVE,
        )

        enrollment, _ = Enrollment.sync_with_current_class(newcomer)

        self.assertEqual(enrollment.entry_date, self.next_year.start_date)
        self.assertEqual(enrollment.entry_type, Enrollment.EntryType.NEW_ADMISSION)

    def test_backfill_migration(self):
        from importlib import import_module

        from django.apps import apps

        backfill = import_module('students.migrations.0028_backfill_enrollment_dates').backfill
        promoted, promoted_record = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        follow_on = Enrollment.objects.create(
            student=promoted, academic_year=self.next_year, class_assigned=self.class_b2,
            promoted_from=promoted_record,
        )
        Enrollment.objects.filter(pk=promoted_record.pk).update(status=Enrollment.Status.PROMOTED)
        left, left_record = self.create_student_with_enrollment('Kofi', 'STU-002', self.class_b1)
        Student.objects.filter(pk=left.pk).update(status=Student.Status.WITHDRAWN)
        staying, staying_record = self.create_student_with_enrollment('Esi', 'STU-003', self.class_b1)
        # As they were before this release: no dated fields.
        Enrollment.objects.update(entry_date=None, entry_type=None, exit_date=None, exit_type=None)

        backfill(apps, None)

        promoted_record.refresh_from_db()
        follow_on.refresh_from_db()
        left_record.refresh_from_db()
        staying_record.refresh_from_db()
        self.assertEqual(promoted_record.entry_date, date(2024, 9, 1))  # admitted before the year
        self.assertEqual(promoted_record.exit_type, Enrollment.ExitType.PROMOTED)
        self.assertEqual(promoted_record.exit_date, self.next_year.start_date)
        self.assertEqual(follow_on.entry_type, Enrollment.EntryType.PROMOTED)
        self.assertEqual(follow_on.entry_date, self.next_year.start_date)
        self.assertEqual(left_record.exit_type, Enrollment.ExitType.WITHDRAWN)
        self.assertEqual(left_record.status, Enrollment.Status.WITHDRAWN)
        self.assertIn('estimated', left_record.remarks)
        self.assertIsNone(staying_record.exit_type)
        self.assertEqual(staying_record.entry_type, Enrollment.EntryType.NEW_ADMISSION)

    def test_pre_constraint_check_lists_overlaps(self):
        from io import StringIO

        from django.core.management import call_command

        student, _ = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        # Never promoted out of this year, yet given a record next year: two open records.
        Enrollment.objects.create(student=student, academic_year=self.next_year, class_assigned=self.class_b2)

        out = StringIO()
        call_command('check_enrollments', '--schema', self.tenant.schema_name, '--pre-constraint', stdout=out)

        self.assertIn('Would block the dated-records constraint', out.getvalue())
        self.assertIn('Ama Test: 2 open records', out.getvalue())


class DatedRosterTests(PromotionTestCase):
    """Attendance and billing use who was in a class on the day (or during
    the term), so promoting before the year switch doesn't mix the years."""

    IN_TERM_3 = date(2025, 5, 14)  # a Wednesday in this year's last term

    def setUp(self):
        super().setUp()
        from core.models import Term

        self.term3 = Term.objects.create(
            academic_year=self.current_year, name='Third Term', term_number=3,
            start_date=date(2025, 4, 20), end_date=date(2025, 7, 31), is_current=True,
        )
        cache.clear()
        self.ama, _ = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        self.kofi, _ = self.create_student_with_enrollment('Kofi', 'STU-002', self.class_b2)
        # In class since the year began (records made without a date start
        # "today", which for these past test years is the year's last day).
        Enrollment.objects.update(entry_date=self.current_year.start_date)
        self.client.post(reverse('students:promotion_process'), {
            'class_id': self.class_b1.pk, 'next_year': self.next_year.pk,
            'target_class_id': self.class_b2.pk, f'action_{self.ama.pk}': 'promote',
        }, HTTP_HX_REQUEST='true')
        self.ama.refresh_from_db()
        self.assertEqual(self.ama.current_class, self.class_b2)  # moved on already

    def roster(self, class_obj, on):
        from students.rosters import students_in_class
        return set(students_in_class(class_obj, on).values_list('first_name', flat=True))

    def test_promoted_student_stays_in_old_class_until_next_year(self):
        self.assertEqual(self.roster(self.class_b1, self.IN_TERM_3), {'Ama'})
        self.assertEqual(self.roster(self.class_b2, self.IN_TERM_3), {'Kofi'})
        self.assertIn('Ama', self.roster(self.class_b2, self.next_year.start_date))
        self.assertNotIn('Ama', self.roster(self.class_b1, self.next_year.start_date))

    def test_newcomer_for_next_year_starts_then(self):
        newcomer = Student.objects.create(
            first_name='Esi', last_name='New', date_of_birth=date(2015, 1, 1), gender='F',
            admission_number='NEW-001', admission_date=date(2025, 8, 1),
            current_class=self.class_b2, status=Student.Status.ACTIVE,
        )
        Enrollment.sync_with_current_class(newcomer)

        self.assertNotIn('Esi', self.roster(self.class_b2, self.IN_TERM_3))
        self.assertIn('Esi', self.roster(self.class_b2, self.next_year.start_date))

    def test_student_who_left_drops_off_from_that_day(self):
        from students import enrollment as records

        records.leave_school(self.kofi, Enrollment.ExitType.WITHDRAWN, on=date(2025, 6, 1))

        self.assertIn('Kofi', self.roster(self.class_b2, self.IN_TERM_3))
        self.assertNotIn('Kofi', self.roster(self.class_b2, date(2025, 6, 10)))

    def test_students_without_records_still_listed(self):
        Student.objects.create(
            first_name='Yaw', last_name='Old', date_of_birth=date(2012, 1, 1), gender='M',
            admission_number='OLD-001', admission_date=date(2020, 1, 1),
            current_class=self.class_b1, status=Student.Status.ACTIVE,
        )
        self.assertIn('Yaw', self.roster(self.class_b1, self.IN_TERM_3))

    def test_attendance_sheet_lists_the_class_of_that_day(self):
        response = self.client.get(
            reverse('academics:class_attendance_take', args=[self.class_b1.pk]),
            {'date': self.IN_TERM_3.isoformat()}, HTTP_HX_REQUEST='true',
        )
        self.assertContains(response, 'Ama')

        response = self.client.get(
            reverse('academics:class_attendance_take', args=[self.class_b2.pk]),
            {'date': self.IN_TERM_3.isoformat()}, HTTP_HX_REQUEST='true',
        )
        self.assertContains(response, 'Kofi')
        self.assertNotContains(response, 'Ama Test')

    def test_billed_with_the_class_of_that_term(self):
        from decimal import Decimal

        from finance.models import FeeStructure
        from finance.views import create_student_invoice

        for class_obj, amount in ((self.class_b1, '500.00'), (self.class_b2, '900.00')):
            FeeStructure.objects.create(
                category='TUITION', academic_year=self.current_year, term=self.term3,
                class_assigned=class_obj, amount=Decimal(amount),
            )

        invoice = create_student_invoice(
            student=self.ama, academic_year=self.current_year, term=self.term3,
            due_date=date(2025, 6, 1), created_by=self.admin_user,
        )

        self.assertEqual(invoice.total_amount, Decimal('500.00'))


class CheckEnrollmentsCommandTests(PromotionTestCase):
    """The data check finds every kind of mismatch and fixes only the clear ones."""

    def _run(self, *args):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        call_command('check_enrollments', '--schema', self.tenant.schema_name, *args, stdout=out)
        return out.getvalue()

    def test_reports_then_fixes(self):
        b1_b = Class.objects.create(level_type=Class.LevelType.BASIC, level_number=1, section='B', is_active=True)
        moved, moved_record = self.create_student_with_enrollment('Moved', 'STU-001', self.class_b1)
        Student.objects.filter(pk=moved.pk).update(current_class=b1_b)  # the old class-page bug
        removed, _ = self.create_student_with_enrollment('Removed', 'STU-002', self.class_b1)
        Student.objects.filter(pk=removed.pk).update(current_class=None)
        missing, _ = self.create_student_with_enrollment('Missing', 'STU-003', self.class_b1)
        Enrollment.objects.filter(student=missing).delete()

        report = self._run()
        self.assertIn('Moved Test: record says B1-A, in B1-B', report)
        self.assertIn('Missing Test: in B1-A', report)
        self.assertIn('Removed Test: last in B1-A', report)
        moved_record.refresh_from_db()
        self.assertEqual(moved_record.class_assigned, self.class_b1)  # read-only without --fix

        self.assertIn('Fixed 2 record(s)', self._run('--fix'))
        moved_record.refresh_from_db()
        self.assertEqual(moved_record.class_assigned, b1_b)
        self.assertTrue(Enrollment.objects.filter(student=missing, academic_year=self.current_year).exists())
        self.assertIn('Removed Test', self._run())


class CurrentTermBelongsToCurrentYearTests(PromotionTestCase):
    """The current term is always in the current year, so nothing works across two years at once."""

    def setUp(self):
        super().setUp()
        from core.models import Term

        self.old_term3 = Term.objects.create(
            academic_year=self.current_year, name='Third Term', term_number=3,
            start_date=date(2025, 4, 20), end_date=date(2025, 7, 31), is_current=True,
        )
        self.new_term1 = Term.objects.create(
            academic_year=self.next_year, name='First Term', term_number=1,
            start_date=date(2025, 9, 1), end_date=date(2025, 12, 15),
        )

    def _toast(self, response):
        return json.loads(response['HX-Trigger'])['showToast']['message']

    def test_term_of_another_year_cannot_be_made_current(self):
        response = self.client.post(reverse('core:term_set_current', args=[self.new_term1.pk]), HTTP_HX_REQUEST='true')

        self.assertIn('switch the academic year first', self._toast(response))
        self.new_term1.refresh_from_db()
        self.old_term3.refresh_from_db()
        self.assertFalse(self.new_term1.is_current)
        self.assertTrue(self.old_term3.is_current)

    def test_switching_year_brings_the_term_along(self):
        from core.models import Term

        response = self.client.post(reverse('core:academic_year_set_current', args=[self.next_year.pk]),
                                    HTTP_HX_REQUEST='true')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Term.objects.get(is_current=True), self.new_term1)

    def test_year_without_terms_cannot_be_switched_to(self):
        self.new_term1.delete()

        response = self.client.post(reverse('core:academic_year_set_current', args=[self.next_year.pk]),
                                    HTTP_HX_REQUEST='true')

        self.assertIn('Add the terms for', self._toast(response))
        self.next_year.refresh_from_db()
        self.assertFalse(self.next_year.is_current)

    def test_new_year_ticked_current_explains_instead_of_failing(self):
        response = self.client.post(reverse('core:academic_year_create'), {
            'name': '2026/2027', 'start_date': '2026-09-01', 'end_date': '2027-07-31', 'is_current': 'on',
        }, HTTP_HX_REQUEST='true')

        self.assertEqual(response.status_code, 422)
        self.assertContains(response, 'without', status_code=422)
        self.assertFalse(AcademicYear.objects.filter(name='2026/2027').exists())

    def test_term_left_in_another_year_can_still_be_saved(self):
        """Older data may have the current term outside the current year:
        locking its grades (or any save) must not start failing."""
        from core.models import Term

        AcademicYear.objects.filter(pk=self.current_year.pk).update(is_current=False)
        AcademicYear.objects.filter(pk=self.next_year.pk).update(is_current=True)
        cache.clear()

        self.old_term3.lock_grades(self.admin_user)

        self.assertTrue(Term.objects.get(pk=self.old_term3.pk).grades_locked)

    def test_switching_back_to_a_finished_year_lands_on_its_last_term(self):
        """Going back to an earlier year (to promote students left there)
        makes its last term current, where promotion happens."""
        from core.models import Term

        Term.objects.create(
            academic_year=self.current_year, name='First Term', term_number=1,
            start_date=date(2024, 9, 1), end_date=date(2024, 12, 15),
        )
        self.client.post(reverse('core:academic_year_set_current', args=[self.next_year.pk]), HTTP_HX_REQUEST='true')
        self.assertEqual(Term.objects.get(is_current=True), self.new_term1)

        self.client.post(reverse('core:academic_year_set_current', args=[self.current_year.pk]), HTTP_HX_REQUEST='true')

        self.assertEqual(Term.objects.get(is_current=True), self.old_term3)


class AdmissionDateStartTests(PromotionTestCase):
    """
    A student's class record starts on their admission date, and the class
    list only shows records that have started. A school gave two new Creche
    pupils admission dates in 2027 and 2029 by mistake: they were saved but
    missing from the class page, and correcting the date didn't help.
    """

    TODAY = date(2024, 12, 16)

    def setUp(self):
        super().setUp()
        today = patch('django.utils.timezone.localdate', return_value=self.TODAY)
        today.start()
        self.addCleanup(today.stop)

    def _form(self, admitted, **extra):
        data = {
            'first_name': 'Esi', 'last_name': 'Owusu', 'date_of_birth': '2022-03-01',
            'gender': 'F', 'admission_number': 'NEW-100', 'admission_date': admitted,
            'current_class': self.class_b1.pk, 'status': Student.Status.ACTIVE,
        }
        data.update(extra)
        return data

    def _create(self, admitted):
        response = self.client.post(reverse('students:student_create'), self._form(admitted))
        return response, Student.objects.filter(admission_number='NEW-100').first()

    def _messages(self, response):
        """Messages this request added (not ones left from an earlier page)."""
        return [str(m) for m in response.wsgi_request._messages._queued_messages]

    def _on_class_list(self, student):
        from students.rosters import students_in_class
        return students_in_class(self.class_b1).filter(pk=student.pk).exists()

    def test_admission_date_after_last_school_year_is_refused(self):
        # The last year set up (2025/2026) ends 31 Jul 2026
        response, student = self._create('2029-01-05')
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(student)
        self.assertContains(response, 'Check the year')
        response, student = self._create('2026-07-31')
        self.assertIsNotNone(student)

    def test_no_limit_without_a_current_year(self):
        AcademicYear.objects.update(is_current=False)
        cache.clear()
        _, student = self._create('2029-01-05')
        self.assertIsNotNone(student)

    def test_later_admission_date_warns_and_is_listed_as_starting_later(self):
        response, student = self._create('2025-01-06')
        self.assertIsNotNone(student)
        self.assertIn(
            f"Esi starts in {self.class_b1.name} on 6 Jan 2025, and isn't on its class list until then.",
            self._messages(response),
        )
        self.assertFalse(self._on_class_list(student))

        page = self.client.get(reverse('academics:class_register', args=[self.class_b1.pk]))
        self.assertEqual([r.student for r in page.context['starting_later']], [student])
        self.assertContains(page, 'Starting later (1)')
        self.assertContains(page, 'From 6 Jan 2025')
        self.assertNotContains(page, '· 2024/2025')  # this year: no year named

    def test_admitted_today_no_warning_and_not_starting_later(self):
        response, student = self._create('2024-12-16')
        self.assertTrue(self._on_class_list(student))
        self.assertFalse(any('class list until' in m for m in self._messages(response)))
        page = self.client.get(reverse('academics:class_register', args=[self.class_b1.pk]))
        self.assertEqual(page.context['starting_later'], [])
        self.assertNotContains(page, 'Starting later')

    def test_correcting_the_admission_date_puts_them_on_the_class_list(self):
        _, student = self._create('2025-06-02')
        self.assertFalse(self._on_class_list(student))

        response = self.client.post(
            reverse('students:student_edit', args=[student.pk]), self._form('2024-12-02'),
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Enrollment.objects.get(student=student).entry_date, date(2024, 12, 2))
        self.assertTrue(self._on_class_list(student))
        self.assertFalse(any('class list until' in m for m in self._messages(response)))

    def test_correction_never_starts_after_a_day_already_marked(self):
        from academics.models import AttendanceRecord, AttendanceSession
        _, student = self._create('2024-12-02')
        session = AttendanceSession.objects.create(
            class_assigned=self.class_b1, date=date(2024, 12, 3),
            session_type=AttendanceSession.SessionType.DAILY,
        )
        AttendanceRecord.objects.create(session=session, student=student, status='P')

        self.client.post(reverse('students:student_edit', args=[student.pk]), self._form('2025-01-10'))

        self.assertEqual(Enrollment.objects.get(student=student).entry_date, date(2024, 12, 3))
        self.assertTrue(self._on_class_list(student))

    def test_record_of_a_student_who_has_moved_on_is_left_alone(self):
        from students.enrollment import follow_admission_date
        student, record = self.create_student_with_enrollment('Kojo', 'OLD-001', self.class_b1)
        Enrollment.objects.filter(pk=record.pk).update(entry_date=date(2024, 9, 2), entry_type='new_admission')
        Enrollment.objects.create(
            student=student, academic_year=self.next_year, class_assigned=self.class_b2,
            entry_date=self.next_year.start_date, entry_type='promoted', status=Enrollment.Status.ACTIVE,
        )
        student.admission_date = date(2024, 11, 1)
        student.save()

        self.assertIsNone(follow_admission_date(student))
        self.assertEqual(Enrollment.objects.get(pk=record.pk).entry_date, date(2024, 9, 2))

    def test_place_in_next_years_class_names_the_year(self):
        student, _ = self.create_student_with_enrollment('Kojo', 'OLD-002', self.class_b2)
        Enrollment.objects.filter(student=student).update(
            academic_year=self.next_year, class_assigned=self.class_b1,
            entry_date=self.next_year.start_date, entry_type='new_admission',
        )
        student.current_class = self.class_b1
        student.save()
        page = self.client.get(reverse('academics:class_register', args=[self.class_b1.pk]))
        self.assertContains(page, 'From 1 Sep 2025 · 2025/2026')


class DuplicateStudentWarningTests(PromotionTestCase):
    """
    Adding a student who may already be in the school asks first: the same
    child added twice shows twice on every class list.
    """

    def setUp(self):
        super().setUp()
        self.existing, _ = self.create_student_with_enrollment('Ama', 'STU-001', self.class_b1)
        self.existing.date_of_birth = date(2020, 3, 1)
        self.existing.save()

    def _post(self, first='Ama', last='Test', born='2020-03-01', klass=None, **extra):
        data = {
            'first_name': first, 'last_name': last, 'date_of_birth': born, 'gender': 'F',
            'admission_number': 'NEW-200', 'admission_date': '2024-12-02',
            'current_class': (klass or self.class_b1).pk, 'status': Student.Status.ACTIVE,
        }
        data.update(extra)
        return self.client.post(reverse('students:student_create'), data)

    def _created(self):
        return Student.objects.filter(admission_number='NEW-200').exists()

    def test_same_name_and_birth_date_asks_first(self):
        response = self._post(first='  ama ', last='TEST', klass=self.class_b2)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self._created())
        self.assertContains(response, 'This may be a student who is already in the school')
        self.assertContains(response, reverse('students:student_detail', args=[self.existing.pk]))
        self.assertContains(response, 'STU-001')

    def test_save_anyway_adds_them(self):
        response = self._post(confirm_duplicate='1')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(self._created())

    def test_different_child_with_the_same_name_is_not_flagged(self):
        response = self._post(born='2019-07-15')  # same name and class, another birth date
        self.assertEqual(response.status_code, 302)
        self.assertTrue(self._created())

    def test_a_student_who_left_is_flagged(self):
        Student.objects.filter(pk=self.existing.pk).update(status=Student.Status.WITHDRAWN)
        response = self._post(klass=self.class_b2)
        self.assertFalse(self._created())
        self.assertContains(response, 'Withdrawn')

    def test_without_a_birth_date_same_name_in_the_class_is_flagged(self):
        from students.views.students import likely_duplicates
        self.assertEqual(list(likely_duplicates('Ama', 'Test', None, self.class_b1)), [self.existing])
        self.assertEqual(list(likely_duplicates('Ama', 'Test', None, self.class_b2)), [])
        self.assertEqual(list(likely_duplicates('Ama', 'Test', None, None)), [])
        self.assertEqual(list(likely_duplicates('', 'Test', date(2020, 3, 1), self.class_b1)), [])


class BulkImportChecksTests(StudentFormImportTests):
    """
    Imports check what Add Student checks: an admission date after the last
    school year set up is refused, a later start is pointed out, and a child
    who may already be in the school (or twice in the file) is pointed out.
    """

    def setUp(self):
        super().setUp()
        from unittest import mock

        # "Today" is inside the 2024/2025 school year the fixture sets up
        patcher = mock.patch('django.utils.timezone.localdate', return_value=date(2024, 10, 1))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.b2 = Class.objects.create(
            level_type=Class.LevelType.BASIC, level_number=2, section='A', name='B2-A', is_active=True,
        )

    def _existing(self, first, last, born, class_obj=None, status=Student.Status.ACTIVE):
        return Student.objects.create(
            first_name=first, last_name=last, date_of_birth=born, gender='F', admission_number=f'OLD-{first}',
            admission_date=date(2023, 9, 1), current_class=class_obj, status=status,
        )

    def _warnings(self, preview):
        return ' '.join(m for w in preview.context['warnings'] for m in w['messages'])

    def test_admission_date_after_the_last_school_year_is_refused(self):
        preview = self._upload([self._student('Mensah', 'Ama', **{'Date joined the school': '06/01/2029'})], [])

        self.assertEqual(preview.context['valid_count'], 0)
        self.assertIn('after the last school year set up ends (31 Jul 2025)', str(preview.context['all_errors']))

    def test_a_later_start_is_pointed_out(self):
        preview = self._upload([self._student('Mensah', 'Ama', **{'Date joined the school': '06/01/2025'})], [])

        self.assertEqual(preview.context['valid_count'], 1)
        self.assertIn('Starts on 6 Jan 2025: not on the B1-A class list until then', self._warnings(preview))
        self.assertContains(preview, 'Check before adding (these will be added)')

    def test_a_child_already_in_the_school_is_pointed_out(self):
        self._existing('Ama', 'Mensah', date(2019, 3, 15), self.b2)
        self._existing('Kofi', 'Owusu', date(2018, 1, 1), status=Student.Status.WITHDRAWN)

        preview = self._upload([
            self._student('MENSAH', 'ama', **{'Date of birth': '15/03/2019'}),
            self._student('Owusu', 'Kofi', 'Boy', **{'Date of birth': '01/01/2018'}),
            self._student('Mensah', 'Ama', **{'Other names': 'Esi', 'Date of birth': '20/05/2020', 'Class': 'B2-A'}),  # another Ama
        ], [])

        self.assertEqual(preview.context['valid_count'], 3)  # a warning, not a refusal
        warnings = self._warnings(preview)
        self.assertIn('May already be in the school: Ama Mensah (B2-A, born 15 Mar 2019, OLD-Ama)', warnings)
        self.assertIn('Kofi Owusu (born 1 Jan 2018, OLD-Kofi, withdrawn)', warnings)
        self.assertEqual(len(preview.context['warnings']), 2)

    def test_the_same_child_twice_in_the_file_is_pointed_out(self):
        preview = self._upload([
            self._student('Mensah', 'Ama', **{'Date of birth': '15/03/2019'}),
            self._student('Mensah', 'Ama', **{'Date of birth': '15/03/2019', 'Class': 'B2-A'}),
        ], [])

        self.assertIn('May be the same child as Students row 2', self._warnings(preview))

    def test_spreadsheet_import_checks_the_same(self):
        self._existing('John', 'Doe', date(2010, 5, 15), self.test_class)
        data = self.get_valid_student_data()
        data['admission_date'] = ['2024-09-01', '2029-01-06']

        preview = self.client.post(reverse('students:bulk_import'), {'file': self.create_csv_file(data)})

        self.assertEqual(preview.context['valid_count'], 1)
        self.assertIn('after the last school year set up ends', str(preview.context['all_errors']))
        self.assertIn('May already be in the school: John Doe (B1-A, born 15 May 2010, OLD-John)', self._warnings(preview))
