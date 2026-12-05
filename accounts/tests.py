from django.test import TestCase
from django.contrib.auth import get_user_model
from django_tenants.test.cases import TenantTestCase

User = get_user_model()


class UserManagerTests(TestCase):
    """Tests for the custom UserManager (public schema)."""

    def test_create_user(self):
        """Test creating a regular user with email."""
        user = User.objects.create_user(
            email='test@example.com',
            password='testpass123'
        )
        self.assertEqual(user.email, 'test@example.com')
        self.assertTrue(user.check_password('testpass123'))
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertTrue(user.is_active)

    def test_create_user_without_email_raises_error(self):
        """Test that creating a user without email raises ValueError."""
        with self.assertRaises(ValueError):
            User.objects.create_user(email='', password='testpass123')

    def test_create_user_normalizes_email(self):
        """Test that email is normalized (lowercase domain)."""
        user = User.objects.create_user(
            email='test@EXAMPLE.COM',
            password='testpass123'
        )
        self.assertEqual(user.email, 'test@example.com')

    def test_create_superuser(self):
        """Test creating a superuser."""
        user = User.objects.create_superuser(
            email='admin@example.com',
            password='adminpass123'
        )
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)
        self.assertTrue(user.is_active)

    def test_create_superuser_without_is_staff_raises_error(self):
        """Test that superuser must have is_staff=True."""
        with self.assertRaises(ValueError):
            User.objects.create_superuser(
                email='admin@example.com',
                password='adminpass123',
                is_staff=False
            )

    def test_create_superuser_without_is_superuser_raises_error(self):
        """Test that superuser must have is_superuser=True."""
        with self.assertRaises(ValueError):
            User.objects.create_superuser(
                email='admin@example.com',
                password='adminpass123',
                is_superuser=False
            )


class TenantUserManagerTests(TenantTestCase):
    """Tests for the custom UserManager (tenant schema)."""

    def test_create_school_admin(self):
        """Test creating a school admin."""
        user = User.objects.create_school_admin(
            email='principal@school.com',
            password='schoolpass123'
        )
        self.assertTrue(user.is_school_admin)
        self.assertTrue(user.is_staff)  # School admins have staff access
        self.assertFalse(user.is_teacher)
        self.assertFalse(user.is_student)
        self.assertFalse(user.is_parent)

    def test_create_teacher(self):
        """Test creating a teacher."""
        user = User.objects.create_teacher(
            email='teacher@school.com',
            password='teacherpass123'
        )
        self.assertTrue(user.is_teacher)
        self.assertFalse(user.is_school_admin)
        self.assertFalse(user.is_student)
        self.assertFalse(user.is_parent)

    def test_create_student(self):
        """Test creating a student."""
        user = User.objects.create_student(
            email='student@school.com',
            password='studentpass123'
        )
        self.assertTrue(user.is_student)
        self.assertFalse(user.is_school_admin)
        self.assertFalse(user.is_teacher)
        self.assertFalse(user.is_parent)

    def test_create_parent(self):
        """Test creating a parent."""
        user = User.objects.create_parent(
            email='parent@example.com',
            password='parentpass123'
        )
        self.assertTrue(user.is_parent)
        self.assertFalse(user.is_school_admin)
        self.assertFalse(user.is_teacher)
        self.assertFalse(user.is_student)


class UserModelTests(TestCase):
    """Tests for the User model (public schema)."""

    def test_user_str_returns_email(self):
        """Test that user string representation is email."""
        user = User.objects.create_user(
            email='test@example.com',
            password='testpass123'
        )
        self.assertEqual(str(user), 'test@example.com')

    def test_role_label_platform_admin(self):
        """Test role_label for superuser in public schema."""
        user = User.objects.create_superuser(
            email='admin@example.com',
            password='adminpass123'
        )
        self.assertEqual(user.role_label, 'Platform Admin')

    def test_role_label_platform_user(self):
        """Test role_label for user with no specific role in public schema."""
        user = User.objects.create_user(
            email='user@example.com',
            password='userpass123'
        )
        self.assertEqual(user.role_label, 'Platform User')

    def test_username_field_is_email(self):
        """Test that USERNAME_FIELD is email."""
        self.assertEqual(User.USERNAME_FIELD, 'email')

    def test_username_is_none(self):
        """Test that username field is removed."""
        user = User.objects.create_user(
            email='test@example.com',
            password='testpass123'
        )
        self.assertFalse(hasattr(user, 'username') and user.username)


class TenantUserModelTests(TenantTestCase):
    """Tests for the User model (tenant schema)."""

    def test_role_label_school_admin(self):
        """Test role_label for school admin."""
        user = User.objects.create_school_admin(
            email='principal@school.com',
            password='principalpass123'
        )
        self.assertEqual(user.role_label, 'School Admin')

    def test_role_label_teacher(self):
        """Test role_label for teacher."""
        user = User.objects.create_teacher(
            email='teacher@school.com',
            password='teacherpass123'
        )
        self.assertEqual(user.role_label, 'Teacher')

    def test_role_label_student(self):
        """Test role_label for student."""
        user = User.objects.create_student(
            email='student@school.com',
            password='studentpass123'
        )
        self.assertEqual(user.role_label, 'Student')

    def test_role_label_parent(self):
        """Test role_label for parent."""
        user = User.objects.create_parent(
            email='parent@example.com',
            password='parentpass123'
        )
        self.assertEqual(user.role_label, 'Parent')


class TempPasswordTests(TestCase):
    """Temporary passwords must be easy to read aloud and hard to guess."""

    def test_uses_only_unambiguous_characters(self):
        from accounts.constants import TEMP_PASSWORD_ALPHABET, TEMP_PASSWORD_LENGTH
        from accounts.services import generate_temp_password

        for _ in range(50):
            password = generate_temp_password()
            self.assertEqual(len(password), TEMP_PASSWORD_LENGTH)
            self.assertTrue(set(password) <= set(TEMP_PASSWORD_ALPHABET))
        for confusable in '0o1liI':
            self.assertNotIn(confusable, TEMP_PASSWORD_ALPHABET)

    def test_passwords_differ(self):
        from accounts.services import generate_temp_password

        self.assertEqual(len({generate_temp_password() for _ in range(20)}), 20)


class WhatsAppShareUrlTests(TestCase):

    def test_local_number_opens_chat_directly(self):
        from accounts.services import whatsapp_share_url

        url = whatsapp_share_url('Hi there', '024 123 4567')
        self.assertEqual(url, 'https://wa.me/233241234567?text=Hi%20there')

    def test_missing_or_unrecognised_number_lets_admin_pick_contact(self):
        from accounts.services import whatsapp_share_url

        self.assertEqual(whatsapp_share_url('Hi', ''), 'https://wa.me/?text=Hi')
        self.assertEqual(whatsapp_share_url('Hi', 'not a number'), 'https://wa.me/?text=Hi')

    def test_message_is_url_encoded(self):
        from accounts.services import whatsapp_share_url

        url = whatsapp_share_url('Link: https://x.test/a?b=1&c=2\nBye', None)
        self.assertNotIn('\n', url)
        self.assertIn('%26c%3D2%0ABye', url)


class HandoverTests(TenantTestCase):

    def _request(self):
        from django.test import RequestFactory
        return RequestFactory().get('/', HTTP_HOST=self.get_test_tenant_domain())

    def test_password_handover_message_has_everything_needed_to_sign_in(self):
        from accounts.services import password_handover

        user = User.objects.create_teacher(email='kofi@school.com', password='x')
        handover = password_handover(
            self._request(), user, 'abc234defg', name='Kofi Boateng', phone='0241234567',
        )

        self.assertFalse(handover.is_invitation)
        self.assertIn('kofi@school.com', handover.message)
        self.assertIn('abc234defg', handover.message)
        self.assertIn(handover.link, handover.message)
        self.assertTrue(handover.link.endswith('/login/'))
        self.assertTrue(handover.whatsapp_url.startswith('https://wa.me/233241234567?text='))

    def test_password_qr_code_never_contains_the_password(self):
        from unittest.mock import patch

        from accounts.services import password_handover

        user = User.objects.create_teacher(email='kofi@school.com', password='x')
        handover = password_handover(self._request(), user, 'abc234defg', name='Kofi', phone='')

        with patch('accounts.services.generate_qr_code_base64', return_value='data:x') as qr:
            self.assertEqual(handover.qr_code, 'data:x')
        qr.assert_called_once()
        self.assertEqual(qr.call_args.args[0], handover.link)
        self.assertNotIn('abc234defg', qr.call_args.args[0])

    def test_send_handover_email_reports_server_failure(self):
        from smtplib import SMTPException
        from unittest.mock import patch

        from accounts.services import password_handover, send_handover_email

        user = User.objects.create_teacher(email='kofi@school.com', password='x')
        handover = password_handover(self._request(), user, 'abc234defg', name='Kofi', phone='')

        with patch('accounts.services.send_mail', side_effect=SMTPException('boom')):
            self.assertFalse(send_handover_email(handover, user.email))


class SetTemporaryPasswordTests(TenantTestCase):

    def test_replaces_password_and_forces_change(self):
        from accounts.services import set_temporary_password

        user = User.objects.create_teacher(email='kofi@school.com', password='old-password-1')
        password = set_temporary_password(user)

        user.refresh_from_db()
        self.assertTrue(user.check_password(password))
        self.assertFalse(user.check_password('old-password-1'))
        self.assertTrue(user.must_change_password)


class EmailCaseTests(TenantTestCase):
    """Emails are stored lowercase and matched case-insensitively."""

    def test_mixed_case_email_is_stored_lowercase_and_can_sign_in(self):
        from django_tenants.test.client import TenantClient

        user = User.objects.create_user(email='Kwame.Asante@School.com', password='pass-12345')

        self.assertEqual(user.email, 'kwame.asante@school.com')
        client = TenantClient(self.tenant)
        self.assertTrue(client.login(email='KWAME.asante@school.com', password='pass-12345'))

    def test_emails_differing_only_in_case_cannot_coexist(self):
        from django.db import IntegrityError, transaction

        User.objects.create_user(email='ama@school.com', password='x')
        other = User.objects.create_user(email='ama2@school.com', password='x')

        with self.assertRaises(IntegrityError), transaction.atomic():
            # Bypass save() normalisation to prove the database enforces it.
            User.objects.filter(pk=other.pk).update(email='AMA@school.com')

    def test_get_by_natural_key_ignores_case(self):
        user = User.objects.create_user(email='esi@school.com', password='x')
        self.assertEqual(User.objects.get_by_natural_key('ESI@School.com'), user)


class PhoneNormalizationTests(TestCase):

    def test_accepts_common_ghana_formats(self):
        from accounts.phone import normalize_login_phone

        for raw in ('0241234567', '024 123 4567', '024-123-4567', '233241234567',
                    '+233241234567', '+233 24 123 4567', '241234567'):
            self.assertEqual(normalize_login_phone(raw), '+233241234567', raw)

    def test_rejects_non_numbers(self):
        from accounts.phone import normalize_login_phone

        for raw in ('', None, 'STU-2024-001', '+abc', '12345', 'kofi@school.com'):
            self.assertIsNone(normalize_login_phone(raw), raw)

    def test_local_display(self):
        from accounts.phone import format_local_phone

        self.assertEqual(format_local_phone('+233241234567'), '024 123 4567')
        self.assertEqual(format_local_phone('+447700900123'), '+447700900123')


class SignInIdentifierTests(TenantTestCase):
    """People can sign in with email, phone number, or admission number."""

    def setUp(self):
        from datetime import date

        from students.models import Student
        from teachers.models import Teacher

        self.teacher_user = User.objects.create_user(email='ama@school.com', password='pass-12345', is_teacher=True)
        Teacher.objects.create(
            first_name='Ama', last_name='Mensah', date_of_birth=date(1990, 6, 15), gender='F',
            staff_id='TCH-100', phone_number='0241234567', user=self.teacher_user,
        )
        self.student_user = User.objects.create_user(email='esi@school.com', password='pass-67890', is_student=True)
        self.student = Student.objects.create(
            first_name='Esi', last_name='Owusu', date_of_birth=date(2010, 1, 1), gender='F',
            admission_number='STU-2024-100', admission_date=date(2024, 1, 1), user=self.student_user,
        )

    def _authenticate(self, identifier, password):
        from accounts.backends import IdentifierBackend
        return IdentifierBackend().authenticate(None, username=identifier, password=password)

    def test_email_any_case(self):
        self.assertEqual(self._authenticate('AMA@school.com', 'pass-12345'), self.teacher_user)

    def test_phone_in_any_common_format(self):
        for identifier in ('0241234567', '024 123 4567', '+233241234567', '233241234567'):
            self.assertEqual(self._authenticate(identifier, 'pass-12345'), self.teacher_user, identifier)

    def test_student_admission_number_any_case(self):
        self.assertEqual(self._authenticate('stu-2024-100', 'pass-67890'), self.student_user)

    def test_wrong_password_and_unknown_identifier_fail(self):
        self.assertIsNone(self._authenticate('0241234567', 'wrong'))
        self.assertIsNone(self._authenticate('0559999999', 'pass-12345'))

    def test_inactive_user_cannot_sign_in(self):
        User.objects.filter(pk=self.teacher_user.pk).update(is_active=False)
        self.assertIsNone(self._authenticate('0241234567', 'pass-12345'))

    def test_identifier_matching_two_accounts_signs_in_neither(self):
        # An all-digit admission number that is also another user's phone.
        self.student.admission_number = '0241234567'
        self.student.save(update_fields=['admission_number'])

        self.assertIsNone(self._authenticate('0241234567', 'pass-12345'))
        self.assertIsNone(self._authenticate('0241234567', 'pass-67890'))

    def test_login_page_accepts_phone_number(self):
        from django.urls import reverse
        from django_tenants.test.client import TenantClient

        client = TenantClient(self.tenant)
        response = client.post(reverse('accounts:login'), {'username': '024 123 4567', 'password': 'pass-12345'})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(str(client.session['_auth_user_id']), str(self.teacher_user.pk))

    def test_login_page_rejects_bad_password_with_helpful_message(self):
        from django.urls import reverse
        from django_tenants.test.client import TenantClient

        response = TenantClient(self.tenant).post(
            reverse('accounts:login'), {'username': '0241234567', 'password': 'nope'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'That login or password is incorrect')


class LoginPhoneSyncTests(TenantTestCase):
    """User.phone follows the teacher/guardian profile phone number."""

    def setUp(self):
        from datetime import date

        from teachers.models import Teacher

        self.user = User.objects.create_user(email='ama@school.com', password='x', is_teacher=True)
        self.teacher = Teacher.objects.create(
            first_name='Ama', last_name='Mensah', date_of_birth=date(1990, 6, 15), gender='F',
            staff_id='TCH-200', phone_number='024 123 4567', user=self.user,
        )

    def _phone(self, user):
        user.refresh_from_db()
        return user.phone

    def test_linking_profile_sets_login_phone(self):
        self.assertEqual(self._phone(self.user), '+233241234567')

    def test_editing_profile_phone_updates_login_phone(self):
        self.teacher.phone_number = '0501112222'
        self.teacher.save()
        self.assertEqual(self._phone(self.user), '+233501112222')

        self.teacher.phone_number = ''
        self.teacher.save()
        self.assertIsNone(self._phone(self.user))

    def test_number_already_used_by_another_account_is_not_taken_over(self):
        from students.models import Guardian

        parent = User.objects.create_user(email='yaw@example.com', password='x', is_parent=True)
        with self.assertLogs('accounts.signals', level='WARNING'):
            Guardian.objects.create(full_name='Yaw Owusu', phone_number='0241234567', user=parent)

        self.assertIsNone(self._phone(parent))
        self.assertEqual(self._phone(self.user), '+233241234567')

    def test_password_handover_mentions_phone_login(self):
        from django.test import RequestFactory

        from accounts.services import password_handover

        self.user.refresh_from_db()
        request = RequestFactory().get('/', HTTP_HOST=self.get_test_tenant_domain())
        handover = password_handover(request, self.user, 'abc234defg', name='Ama', phone='')

        self.assertIn('or your phone number 024 123 4567', handover.message)


class LoginIdentifierMigrationTests(TenantTestCase):
    """The data migrations that lowercase emails and backfill phones."""

    def _schema_editor(self):
        from types import SimpleNamespace

        from django.db import connection
        return SimpleNamespace(connection=connection)

    def _migration(self, name):
        from importlib import import_module
        return import_module(f'accounts.migrations.{name}')

    def test_lowercase_emails(self):
        from django.apps import apps

        user = User.objects.create_user(email='kofi@school.com', password='x')
        User.objects.filter(pk=user.pk).update(email='Kofi@School.com')

        self._migration('0003_lowercase_user_emails').lowercase_emails(apps, self._schema_editor())

        user.refresh_from_db()
        self.assertEqual(user.email, 'kofi@school.com')

    def test_backfill_sets_unique_phones_and_skips_shared_ones(self):
        from datetime import date

        from django.apps import apps

        from students.models import Guardian
        from teachers.models import Teacher

        def teacher(staff_id, phone, email):
            user = User.objects.create_user(email=email, password='x', is_teacher=True)
            Teacher.objects.create(
                first_name='T', last_name=staff_id, date_of_birth=date(1990, 1, 1), gender='F',
                staff_id=staff_id, phone_number=phone, user=user,
            )
            return user

        solo = teacher('TCH-1', '0241234567', 'solo@school.com')
        twin_a = teacher('TCH-2', '0559998888', 'a@school.com')
        twin_b = teacher('TCH-3', '055 999 8888', 'b@school.com')
        parent = User.objects.create_user(email='p@example.com', password='x', is_parent=True)
        Guardian.objects.create(full_name='P', phone_number='0201112222', user=parent)
        # Simulate accounts that existed before the sync signal.
        User.objects.update(phone=None)

        with self.assertLogs('accounts.migrations.0005_backfill_user_phone', level='WARNING'):
            self._migration('0005_backfill_user_phone').backfill_user_phone(apps, self._schema_editor())

        phones = dict(User.objects.values_list('email', 'phone'))
        self.assertEqual(phones[solo.email], '+233241234567')
        self.assertEqual(phones[parent.email], '+233201112222')
        self.assertIsNone(phones[twin_a.email])
        self.assertIsNone(phones[twin_b.email])
