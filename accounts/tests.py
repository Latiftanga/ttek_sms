from django.test import TestCase
from django.urls import reverse
from django.contrib.auth import get_user_model
from core.testing import SchoolTestCase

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


class TenantUserManagerTests(SchoolTestCase):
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


class TenantUserModelTests(SchoolTestCase):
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


class HandoverTests(SchoolTestCase):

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


class SetTemporaryPasswordTests(SchoolTestCase):

    def test_replaces_password_and_forces_change(self):
        from accounts.services import set_temporary_password

        user = User.objects.create_teacher(email='kofi@school.com', password='old-password-1')
        password = set_temporary_password(user)

        user.refresh_from_db()
        self.assertTrue(user.check_password(password))
        self.assertFalse(user.check_password('old-password-1'))
        self.assertTrue(user.must_change_password)


class EmailCaseTests(SchoolTestCase):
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


class SignInIdentifierTests(SchoolTestCase):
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


class LoginPhoneSyncTests(SchoolTestCase):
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


class LoginIdentifierMigrationTests(SchoolTestCase):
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


class AccountEmailTaskTests(SchoolTestCase):
    """Account emails are logged, sent in the background, and retried sensibly."""

    def _queue(self, **kwargs):
        from accounts.services import queue_account_email

        defaults = {'recipient': 'kofi@school.com', 'subject': 'Hi', 'body': 'Hello Kofi'}
        defaults.update(kwargs)
        with self.captureOnCommitCallbacks() as callbacks:
            record = queue_account_email(**defaults)
        return record, callbacks

    def _run(self, record, body='Hello Kofi'):
        from django.db import connection

        from accounts.tasks import send_account_email
        return send_account_email.apply(args=(connection.schema_name, record.pk, body))

    def test_queues_only_after_commit(self):
        from unittest.mock import patch

        with patch('accounts.services.send_account_email.delay') as delay:
            record, callbacks = self._queue()
            delay.assert_not_called()
            for callback in callbacks:
                callback()
        delay.assert_called_once()
        self.assertEqual(record.status, 'pending')

    def test_successful_send_marks_record_sent(self):
        from django.core import mail

        record, _ = self._queue()
        self._run(record)

        record.refresh_from_db()
        self.assertEqual(record.status, 'sent')
        self.assertEqual(mail.outbox[0].to, ['kofi@school.com'])

    def test_temporary_failure_is_retried_then_succeeds(self):
        from smtplib import SMTPServerDisconnected
        from unittest.mock import patch

        record, _ = self._queue()
        with patch('django.core.mail.EmailMultiAlternatives.send',
                   side_effect=[SMTPServerDisconnected('bye'), 1]) as send:
            self._run(record)

        self.assertEqual(send.call_count, 2)
        record.refresh_from_db()
        self.assertEqual(record.status, 'sent')

    def test_permanent_failure_is_not_retried(self):
        from smtplib import SMTPAuthenticationError
        from unittest.mock import patch

        record, _ = self._queue()
        with patch('django.core.mail.EmailMultiAlternatives.send',
                   side_effect=SMTPAuthenticationError(535, b'bad creds')) as send:
            self._run(record)

        self.assertEqual(send.call_count, 1)
        record.refresh_from_db()
        self.assertEqual(record.status, 'failed')
        self.assertIn('username or password', record.error_message)

    def test_gives_up_after_max_retries_with_readable_reason(self):
        from unittest.mock import patch

        from accounts.tasks import MAX_RETRIES

        record, _ = self._queue()
        with patch('django.core.mail.EmailMultiAlternatives.send',
                   side_effect=ConnectionRefusedError()) as send:
            self._run(record)

        self.assertEqual(send.call_count, MAX_RETRIES + 1)
        record.refresh_from_db()
        self.assertEqual(record.status, 'failed')
        self.assertEqual(record.error_message, 'Could not connect to the mail server.')

    def test_already_sent_email_is_not_sent_again(self):
        from django.core import mail

        record, _ = self._queue()
        record.mark_sent()
        self._run(record)

        self.assertEqual(len(mail.outbox), 0)

    def test_broker_outage_marks_email_failed_instead_of_erroring(self):
        from unittest.mock import patch

        with patch('accounts.services.send_account_email.delay', side_effect=ConnectionError()), \
                self.assertLogs('accounts.services', level='ERROR'):
            record, callbacks = self._queue()
            for callback in callbacks:
                callback()

        record.refresh_from_db()
        self.assertEqual(record.status, 'failed')
        self.assertIn('background worker', record.error_message)

    def test_password_is_never_stored_in_the_log(self):
        from django.test import RequestFactory

        from accounts.services import password_handover, queue_handover_email

        user = User.objects.create_teacher(email='kofi@school.com', password='x')
        request = RequestFactory().get('/', HTTP_HOST=self.get_test_tenant_domain())
        handover = password_handover(request, user, 'abc234defg', name='Kofi', phone='')

        with self.captureOnCommitCallbacks():
            record = queue_handover_email(handover, user.email)

        self.assertNotIn('abc234defg', record.message)
        self.assertIn('Temporary password: [hidden]', record.message)

    def test_latest_account_email_and_stuck_detection(self):
        from datetime import timedelta

        from django.utils import timezone

        from accounts.services import latest_account_email
        from communications.models import EmailMessage

        old, _ = self._queue(recipient='Kofi@School.com')
        EmailMessage.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(hours=1))
        new, _ = self._queue()

        self.assertEqual(latest_account_email('kofi@school.com', None), new)
        self.assertIsNone(latest_account_email(None, ''))
        old.refresh_from_db()
        self.assertTrue(old.is_stuck)
        self.assertFalse(new.is_stuck)


class SenderDomainMismatchTests(TestCase):

    def test_detects_mismatch_including_display_names(self):
        from core.email_backend import sender_domain_mismatch

        self.assertEqual(
            sender_domain_mismatch('me@gmail.com', 'School <info@school.edu.gh>'),
            ('school.edu.gh', 'gmail.com'),
        )
        self.assertIsNone(sender_domain_mismatch('info@school.edu.gh', 'INFO@School.edu.gh'))
        self.assertIsNone(sender_domain_mismatch('apikey', 'info@school.edu.gh'))

    def test_system_check_warns_about_platform_mismatch(self):
        from django.test import override_settings

        from accounts.checks import check_platform_email_sender

        with override_settings(
            DEFAULT_EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend',
            EMAIL_HOST_USER='me@gmail.com', DEFAULT_FROM_EMAIL='TTEK <noreply@ttek.com>',
        ):
            warnings = check_platform_email_sender(None)
        self.assertEqual([w.id for w in warnings], ['accounts.W001'])

        with override_settings(DEFAULT_EMAIL_BACKEND='django.core.mail.backends.console.EmailBackend'):
            self.assertEqual(check_platform_email_sender(None), [])


class SchoolEmailSenderWarningTests(SchoolTestCase):

    def test_school_settings_warns_about_mismatched_sender(self):
        from core.models import SchoolSettings

        settings = SchoolSettings.load()
        settings.email_enabled = True
        settings.email_backend = 'smtp'
        settings.email_host_user = 'head@gmail.com'
        settings.email_from_address = 'info@school.edu.gh'
        self.assertIn('spam', settings.email_sender_mismatch)

        settings.email_from_address = 'head@gmail.com'
        self.assertEqual(settings.email_sender_mismatch, '')


def _set_school_sms(enabled):
    """Turn this school's SMS on or off, clearing cached settings and rate limits."""
    from django.core.cache import cache

    from core.models import SchoolSettings

    cache.clear()
    school_settings = SchoolSettings.load()
    school_settings.sms_enabled = enabled
    school_settings.save()
    cache.clear()


class PhoneResetCodeTests(SchoolTestCase):
    """Reset codes work once, expire, and stop working after too many guesses."""

    def setUp(self):
        from accounts.models import PhoneResetCode

        self.Code = PhoneResetCode
        self.user = User.objects.create_user(email='ama@school.com', password='x', phone='0241234567')

    def test_correct_code_works_only_once(self):
        record, code = self.Code.issue(self.user)

        self.assertEqual(len(code), 6)
        self.assertNotIn(code, record.code_hash)
        self.assertTrue(record.verify(code))
        self.assertFalse(record.verify(code))

    def test_wrong_guesses_lock_the_code(self):
        record, code = self.Code.issue(self.user)
        wrong = '000000' if code != '000000' else '111111'

        for _ in range(self.Code.MAX_ATTEMPTS):
            self.assertFalse(record.verify(wrong))
        self.assertFalse(record.verify(code))

    def test_expired_code_fails(self):
        from datetime import timedelta

        from django.utils import timezone

        record, code = self.Code.issue(self.user)
        record.expires_at = timezone.now() - timedelta(seconds=1)
        record.save()

        self.assertFalse(record.verify(code))

    def test_new_code_retires_the_old_one(self):
        old, old_code = self.Code.issue(self.user)
        self.Code.issue(self.user)

        old.refresh_from_db()
        self.assertFalse(old.verify(old_code))

    def test_codes_per_hour_are_capped(self):
        for _ in range(self.Code.MAX_PER_HOUR):
            self.assertTrue(self.Code.can_issue(self.user))
            self.Code.issue(self.user)
        self.assertFalse(self.Code.can_issue(self.user))


class PhoneResetViewTests(SchoolTestCase):
    """People without email can reset their password with a texted code."""

    CODE = '123456'

    def setUp(self):
        from django_tenants.test.client import TenantClient

        _set_school_sms(True)
        self.client = TenantClient(self.tenant)
        self.user = User.objects.create_user(
            email='ama@school.com', password='old-pass-123', phone='0241234567',
            is_teacher=True, must_change_password=True,
        )

    def _request_code(self, phone='024 123 4567'):
        from unittest.mock import patch

        from django.urls import reverse

        with patch('accounts.models.secrets.randbelow', return_value=int(self.CODE)), \
                patch('accounts.services.send_communication_task.delay') as delay, \
                self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse('accounts:phone_reset'), {'phone': phone})
        return response, delay

    def _verify(self, code, password='Fresh-Pass-2026'):
        from django.urls import reverse

        return self.client.post(reverse('accounts:phone_reset_verify'), {
            'code': code, 'new_password1': password, 'new_password2': password,
        })

    def test_texts_a_code_without_storing_it(self):
        from django.urls import reverse

        from communications.models import SMSMessage

        response, delay = self._request_code()

        self.assertRedirects(response, reverse('accounts:phone_reset_verify'), fetch_redirect_response=False)
        self.assertIn(self.CODE, delay.call_args.args[2])
        record = SMSMessage.objects.get(message_type=SMSMessage.MessageType.ACCOUNT)
        self.assertEqual(record.recipient_phone, '+233241234567')
        self.assertNotIn(self.CODE, record.message)

    def test_code_resets_password(self):
        from django.urls import reverse

        self._request_code()
        response = self._verify(self.CODE)

        self.assertRedirects(response, reverse('accounts:password_reset_complete'), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('Fresh-Pass-2026'))
        self.assertFalse(self.user.must_change_password)
        self.assertNotIn('phone_reset_phone', self.client.session)

    def test_wrong_code_is_rejected(self):
        self._request_code()
        response = self._verify('999999')

        self.assertContains(response, 'That code is wrong or has expired')
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('old-pass-123'))

    def test_weak_password_does_not_use_up_the_code(self):
        self._request_code()
        response = self._verify(self.CODE, password='123')
        self.assertEqual(response.status_code, 200)

        response = self._verify(self.CODE)
        self.assertEqual(response.status_code, 302)

    def test_unknown_number_looks_the_same_but_sends_nothing(self):
        from communications.models import SMSMessage

        response, delay = self._request_code(phone='0209999999')

        self.assertEqual(response.status_code, 302)
        delay.assert_not_called()
        self.assertFalse(SMSMessage.objects.exists())

    def test_school_admins_cannot_reset_by_sms(self):
        from accounts.models import PhoneResetCode

        self.user.is_school_admin = True
        self.user.save()
        self._request_code()

        self.assertFalse(PhoneResetCode.objects.exists())
        self.assertEqual(self._verify(self.CODE).status_code, 200)

    def test_not_offered_when_school_sms_is_off(self):
        from django.urls import reverse

        from accounts.models import PhoneResetCode

        _set_school_sms(False)
        self.assertNotContains(self.client.get(reverse('accounts:password_reset')), 'Get a code by SMS')
        response, _ = self._request_code()

        self.assertContains(response, "isn't available at this school")
        self.assertFalse(PhoneResetCode.objects.exists())

    def test_requests_are_rate_limited_per_ip(self):
        from accounts.views import PHONE_RESET_REQUESTS_PER_HOUR

        for _ in range(PHONE_RESET_REQUESTS_PER_HOUR):
            self._request_code(phone='0209999999')
        response, _ = self._request_code()

        self.assertContains(response, 'Too many attempts')

    def test_verify_without_a_request_goes_back(self):
        from django.urls import reverse

        response = self.client.get(reverse('accounts:phone_reset_verify'))
        self.assertRedirects(response, reverse('accounts:phone_reset'), fetch_redirect_response=False)


class HandoverSmsTests(SchoolTestCase):
    """Admins can text an invite link or login details, without the log keeping the password."""

    def setUp(self):
        from datetime import date

        from django_tenants.test.client import TenantClient

        from teachers.models import Teacher

        _set_school_sms(True)
        self.client = TenantClient(self.tenant)
        User.objects.create_user(email='admin@school.com', password='adminpass123', is_school_admin=True)
        self.client.login(email='admin@school.com', password='adminpass123')
        self.teacher = Teacher.objects.create(
            first_name='Ama', last_name='Mensah', date_of_birth=date(1990, 6, 15),
            gender='F', staff_id='TCH-300', email='ama@school.com', phone_number='0241234567',
        )

    def _url(self, name):
        from django.urls import reverse
        return reverse(f'teachers:{name}', args=[self.teacher.pk])

    def test_option_shown_only_when_school_sms_is_on(self):
        self.assertContains(self.client.get(self._url('create_account')), 'Also text the login details to 024 123 4567')

        _set_school_sms(False)
        self.assertNotContains(self.client.get(self._url('create_account')), 'Also text')

    def test_texting_login_details_hides_the_password_in_the_log(self):
        from unittest.mock import patch

        from django.urls import reverse

        from communications.models import SMSMessage

        with patch('accounts.services.send_communication_task.delay') as delay, \
                self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._url('create_account'), {'email': 'ama@school.com', 'send_sms': 'on'})

        password = response.context['handover'].temp_password
        self.assertEqual(response.context['sms_status'], 'queued')
        self.assertIn(password, delay.call_args.args[2])
        self.assertLessEqual(len(delay.call_args.args[2]), 306, 'should fit in two SMS parts')
        record = SMSMessage.objects.get()
        self.assertNotIn(password, record.message)

        detail = self.client.get(reverse('teachers:teacher_detail', args=[self.teacher.pk]))
        self.assertContains(detail, 'Text to +233241234567 is being sent')

    def test_texting_an_invite_sends_the_link(self):
        from unittest.mock import patch

        with patch('accounts.services.send_communication_task.delay') as delay, \
                self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._url('send_invitation'), {'email': 'ama@school.com', 'send_sms': 'on'})

        self.assertIn(response.context['handover'].link, delay.call_args.args[2])

    def test_sms_ignored_when_school_sms_is_off(self):
        from communications.models import SMSMessage

        _set_school_sms(False)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._url('create_account'), {'email': 'ama@school.com', 'send_sms': 'on'})

        self.assertIsNone(response.context['sms_status'])
        self.assertFalse(SMSMessage.objects.exists())


class OptionalEmailTests(SchoolTestCase):
    """Students can have accounts without an email and sign in with their admission number."""

    def _student(self, admission_number, user=None):
        from datetime import date

        from students.models import Student

        return Student.objects.create(
            first_name='Esi', last_name='Owusu', date_of_birth=date(2010, 1, 1), gender='F',
            admission_number=admission_number, admission_date=date(2024, 1, 1), user=user,
        )

    def test_many_students_without_email(self):
        first = User.objects.create_user(email=None, password='x', is_student=True)
        second = User.objects.create_user(email='  ', password='x', is_student=True)

        self.assertIsNone(first.email)
        self.assertIsNone(second.email)

    def test_other_accounts_need_an_email_or_phone(self):
        with self.assertRaises(ValueError):
            User.objects.create_user(email='', password='x', is_teacher=True)
        with self.assertRaises(ValueError):
            User.objects.create_user(email='', password='x', is_parent=True, phone='12')

        parent = User.objects.create_user(email='', password='x', is_parent=True, phone='0241234567')
        self.assertEqual(parent.login_id, '024 123 4567')

    def test_login_id_falls_back_to_admission_number_then_phone(self):
        student_user = User.objects.create_user(email=None, password='x', is_student=True)
        self._student('STU-2024-200', user=student_user)
        phone_user = User.objects.create_user(email=None, password='x', is_student=True, phone='0241234567')

        self.assertEqual(User.objects.get(pk=student_user.pk).login_id, 'STU-2024-200')
        self.assertEqual(str(User.objects.get(pk=student_user.pk)), 'STU-2024-200')
        self.assertEqual(phone_user.login_id, '024 123 4567')

    def test_student_without_email_signs_in_with_admission_number(self):
        from accounts.backends import IdentifierBackend

        user = User.objects.create_user(email=None, password='pass-12345', is_student=True)
        self._student('STU-2024-201', user=user)

        self.assertEqual(
            IdentifierBackend().authenticate(None, username='stu-2024-201', password='pass-12345'), user,
        )

    def test_admin_creates_student_account_without_email(self):
        from django.urls import reverse
        from django_tenants.test.client import TenantClient

        User.objects.create_user(email='admin@school.com', password='adminpass123', is_school_admin=True)
        client = TenantClient(self.tenant)
        client.login(email='admin@school.com', password='adminpass123')
        student = self._student('STU-2024-202')

        response = client.post(reverse('students:student_create_account', args=[student.pk]), {'email': ''})

        student.refresh_from_db()
        self.assertIsNotNone(student.user)
        self.assertIsNone(student.user.email)
        self.assertEqual(response.context['handover'].login_id, 'STU-2024-202')

        bad = client.post(reverse('students:student_create_account', args=[self._student('STU-2024-203').pk]),
                          {'email': 'not-an-email'})
        self.assertContains(bad, 'Enter a valid email address')


class UsersAccessTests(SchoolTestCase):
    """The Users & Access page shows who can sign in and hands out access in bulk."""

    def setUp(self):
        from datetime import date

        from django_tenants.test.client import TenantClient

        from academics.models import Class
        from students.models import Guardian, Student
        from teachers.models import Teacher

        self.client = TenantClient(self.tenant)
        self.admin = User.objects.create_user(email='admin@school.com', password='adminpass123', is_school_admin=True)
        self.client.login(email='admin@school.com', password='adminpass123')

        self.form1 = Class.objects.create(level_type=Class.LevelType.BASIC, level_number=1, section='A')
        self.form2 = Class.objects.create(level_type=Class.LevelType.BASIC, level_number=2, section='A')

        def student(n, cls, user=None):
            return Student.objects.create(
                first_name=f'Kwame{n}', last_name='Boateng', date_of_birth=date(2010, 1, 1), gender='M',
                admission_number=f'STU-{n}', admission_date=date(2024, 1, 1), current_class=cls, user=user,
            )

        self.no_account = student(1, self.form1)
        self.never = student(2, self.form1, User.objects.create_user(
            email=None, password='x', is_student=True, must_change_password=True,
        ))
        active_user = User.objects.create_user(email=None, password='x', is_student=True)
        User.objects.filter(pk=active_user.pk).update(last_login='2026-01-01T00:00Z')
        self.active = student(3, self.form1, active_user)
        self.other_class = student(4, self.form2)

        self.teacher = Teacher.objects.create(
            first_name='Ama', last_name='Mensah', date_of_birth=date(1990, 6, 15), gender='F',
            staff_id='TCH-500', phone_number='0241234567',
        )
        self.guardian = Guardian.objects.create(full_name='Yaw Asante', phone_number='0201112222')

    def _people(self, kind, **filters):
        from accounts.access import KINDS, people
        return people(KINDS[kind], **filters)

    def test_status_of_each_student(self):
        statuses = {s.admission_number: s.access_status for s in self._people('students')}

        self.assertEqual(statuses, {'STU-1': 'none', 'STU-2': 'never', 'STU-3': 'active', 'STU-4': 'none'})

    def test_invited_and_deactivated_teachers(self):
        from teachers.models import TeacherInvitation

        TeacherInvitation.create_for_teacher(teacher=self.teacher, email='ama@school.com', created_by=self.admin)
        self.assertEqual(self._people('teachers').get().access_status, 'invited')

        self.teacher.user = User.objects.create_user(email='ama@school.com', password='x', is_active=False)
        self.teacher.save()
        self.assertEqual(self._people('teachers').get().access_status, 'deactivated')

    def test_filters_and_counts(self):
        from accounts.access import KINDS, status_counts

        self.assertEqual([s.admission_number for s in self._people('students', class_id=self.form1.pk, status='none')], ['STU-1'])
        counts = status_counts(KINDS['students'], class_id=self.form1.pk)
        self.assertEqual((counts['none'], counts['never'], counts['active']), (1, 1, 1))

    def test_page_renders_each_kind(self):
        from django.urls import reverse

        for kind in ('students', 'teachers', 'guardians'):
            response = self.client.get(reverse('accounts:users_access'), {'kind': kind})
            self.assertEqual(response.status_code, 200, kind)
        # Teachers first; students are taken a class at a time
        self.assertEqual(self.client.get(reverse('accounts:users_access')).context['kind'].key, 'teachers')
        self.assertNotContains(self.client.get(reverse('accounts:users_access'), {'kind': 'students'}), 'Kwame1 Boateng')
        in_class = self.client.get(reverse('accounts:users_access'), {'kind': 'students', 'class': self.form1.pk})
        self.assertContains(in_class, 'Kwame1 Boateng')
        self.assertContains(in_class, 'Give login')
        self.assertEqual(self.client.get(reverse('accounts:users_access'), {'kind': 'nope'}).status_code, 404)

    def test_only_admins_can_use_it(self):
        from django.urls import reverse
        from django_tenants.test.client import TenantClient

        User.objects.create_user(email='t@school.com', password='pass-12345', is_teacher=True)
        client = TenantClient(self.tenant)
        client.login(email='t@school.com', password='pass-12345')

        self.assertEqual(client.get(reverse('accounts:users_access')).status_code, 302)
        response = client.post(reverse('accounts:users_access_slips', args=['students']), {'ids': [self.no_account.pk]})
        self.assertEqual(response.status_code, 302)
        self.no_account.refresh_from_db()
        self.assertIsNone(self.no_account.user)

    def test_slips_create_missing_accounts_and_reset_existing(self):
        from django.urls import reverse

        response = self.client.post(
            reverse('accounts:users_access_slips', args=['students']),
            {'ids': [self.no_account.pk, self.never.pk]},
        )

        self.assertEqual(response['Cache-Control'], 'no-store')
        slips = response.context['batch'].slips
        self.assertEqual(len(slips), 2)
        self.assertEqual((response.context['batch'].created, response.context['batch'].reset), (1, 1))
        for slip in slips:
            self.assertContains(response, slip.handover.temp_password)

        self.no_account.refresh_from_db()
        self.never.refresh_from_db()
        by_login = {s.handover.login_id: s.handover.temp_password for s in slips}
        for student in (self.no_account, self.never):
            self.assertTrue(student.user.check_password(by_login[student.admission_number]))
            self.assertTrue(student.user.must_change_password)
        self.assertIsNone(self.no_account.user.email)
        self.assertEqual(response.context['login_qr'][:22], 'data:image/png;base64,')

    def test_slips_never_replace_a_password_the_person_chose(self):
        from django.urls import reverse

        from accounts.access import OWN_PASSWORD_REASON

        own = User.objects.get(pk=self.active.user_id)
        own.set_password('my-own-choice-1')
        own.save()

        response = self.client.post(reverse('accounts:users_access_slips', args=['students']), {'ids': [self.active.pk]})

        self.assertEqual(response.context['batch'].slips, [])
        self.assertEqual(response.context['batch'].skipped, [(self.active.full_name, OWN_PASSWORD_REASON)])
        self.assertContains(response, 'Reset password on their page')
        own.refresh_from_db()
        self.assertTrue(own.check_password('my-own-choice-1'))

    def test_slips_for_teachers_and_guardians_without_email_use_their_phone(self):
        from django.urls import reverse

        from accounts.backends import IdentifierBackend

        for kind, person in (('teachers', self.teacher), ('guardians', self.guardian)):
            response = self.client.post(reverse('accounts:users_access_slips', args=[kind]), {'ids': [person.pk]})
            slip = response.context['batch'].slips[0]

            person.refresh_from_db()
            self.assertIsNone(person.user.email)
            self.assertEqual(slip.handover.login_id, person.user.login_id)
            self.assertEqual(
                IdentifierBackend().authenticate(None, username=person.phone_number, password=slip.handover.temp_password),
                person.user,
            )
        self.assertTrue(self.teacher.user.is_teacher)
        self.assertTrue(self.guardian.user.is_parent)

    def test_slips_skip_clashes_and_own_account(self):
        from django.urls import reverse

        User.objects.create_user(email='someone@x.com', password='x', phone='0241234567')
        self.teacher.email = 'taken@x.com'
        self.teacher.save()
        User.objects.create_user(email='taken@x.com', password='x')

        me = self.teacher.__class__.objects.create(
            first_name='Head', last_name='Admin', date_of_birth='1980-01-01', gender='M',
            staff_id='TCH-501', user=self.admin,
        )
        response = self.client.post(
            reverse('accounts:users_access_slips', args=['teachers']), {'ids': [self.teacher.pk, me.pk]},
        )

        batch = response.context['batch']
        self.assertEqual(batch.slips, [])
        reasons = dict(batch.skipped)
        self.assertIn('taken@x.com', reasons['Ama Mensah'])
        self.assertEqual(reasons['Head Admin'], "that's your own account")
        self.assertTrue(self.admin.check_password('adminpass123'))

    def test_deactivate_and_activate_selected(self):
        import json

        from django.urls import reverse

        url = reverse('accounts:users_access_set_active', args=['students'])
        response = self.client.post(url, {'ids': [self.never.pk, self.active.pk, self.no_account.pk], 'action': 'deactivate'})

        self.assertEqual(json.loads(response['HX-Trigger'])['showToast']['message'], '2 accounts deactivated.')
        self.assertFalse(User.objects.get(pk=self.never.user_id).is_active)

        self.client.post(url, {'ids': [self.never.pk], 'action': 'activate'})
        self.assertTrue(User.objects.get(pk=self.never.user_id).is_active)

    def test_malformed_ids_are_ignored(self):
        from django.urls import reverse

        response = self.client.post(
            reverse('accounts:users_access_slips', args=['students']), {'ids': ['not-a-uuid', self.no_account.pk]},
        )
        self.assertEqual(len(response.context['batch'].slips), 1)

    def test_cannot_deactivate_yourself(self):
        from django.urls import reverse

        from teachers.models import Teacher

        me = Teacher.objects.create(
            first_name='Head', last_name='Admin', date_of_birth='1980-01-01', gender='M',
            staff_id='TCH-502', user=self.admin,
        )
        self.client.post(reverse('accounts:users_access_set_active', args=['teachers']), {'ids': [me.pk], 'action': 'deactivate'})

        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)


class SchoolIsolationTests(SchoolTestCase):
    """
    Complete isolation between schools: a school's users can't sign in at
    another school, and its sessions, cached data and login lockouts never
    carry over. Uses a second real school alongside the test school.
    """

    OTHER_DOMAIN = 'other.test.com'

    @classmethod
    def setUpClass(cls):
        from django.conf import settings
        from django.db import connection

        from schools.models import Domain, School

        super().setUpClass()
        connection.set_schema_to_public()  # schools can only be created from the public schema
        cls.other = School(schema_name='test_other', name='Other School', short_name='Other')
        cls.other.save(verbosity=0)
        cls.other_domain = Domain.objects.create(tenant=cls.other, domain=cls.OTHER_DOMAIN, is_primary=True)
        settings.ALLOWED_HOSTS += [cls.OTHER_DOMAIN]
        connection.set_tenant(cls.tenant)

    @classmethod
    def tearDownClass(cls):
        from django.conf import settings
        from django.db import connection

        connection.set_schema_to_public()
        cls.other_domain.delete()
        cls.other.delete(force_drop=True)
        settings.ALLOWED_HOSTS.remove(cls.OTHER_DOMAIN)
        super().tearDownClass()

    def setUp(self):
        from django.core.cache import cache
        from django.db import connection
        from django_tenants.test.client import TenantClient

        # A request to the other school leaves the test connection on its
        # schema; start every test back at this school.
        connection.set_tenant(self.tenant)
        cache.clear()
        self.here = TenantClient(self.tenant)
        self.there = TenantClient(self.other)
        self.user = User.objects.create_user(email='ama@school.com', password='pass-here-123', is_teacher=True)

    def _in_other_school(self):
        from django_tenants.utils import schema_context
        return schema_context(self.other.schema_name)

    def _sign_in(self, client, username, password):
        from django.db import connection
        from django.urls import reverse

        client.post(reverse('accounts:login'), {'username': username, 'password': password})
        signed_in = '_auth_user_id' in client.session
        connection.set_tenant(self.tenant)
        return signed_in

    def test_users_cannot_sign_in_at_another_school(self):
        self.assertFalse(self._sign_in(self.there, 'ama@school.com', 'pass-here-123'))
        self.assertTrue(self._sign_in(self.here, 'ama@school.com', 'pass-here-123'))

    def test_same_login_at_two_schools_is_two_separate_accounts(self):
        from datetime import date

        from students.models import Student

        def student(user):
            return Student.objects.create(
                first_name='Esi', last_name='Owusu', date_of_birth=date(2010, 1, 1), gender='F',
                admission_number='STU-1', admission_date=date(2024, 1, 1), user=user,
            )

        student(User.objects.create_user(email=None, password='student-here-1', is_student=True))
        with self._in_other_school():
            User.objects.create_user(email='ama@school.com', password='pass-there-123', is_teacher=True)
            student(User.objects.create_user(email=None, password='student-there-1', is_student=True))

        self.assertFalse(self._sign_in(self.there, 'ama@school.com', 'pass-here-123'))
        self.assertFalse(self._sign_in(self.there, 'STU-1', 'student-here-1'))
        self.assertTrue(self._sign_in(self.there, 'STU-1', 'student-there-1'))

    def test_session_from_one_school_is_signed_out_at_another(self):
        from django.conf import settings
        from django.urls import reverse

        self.assertTrue(self._sign_in(self.here, 'ama@school.com', 'pass-here-123'))
        stolen = self.here.cookies[settings.SESSION_COOKIE_NAME].value

        self.there.cookies[settings.SESSION_COOKIE_NAME] = stolen
        response = self.there.get(reverse('core:index'))

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('accounts:login'), response['Location'])

    def test_sessions_are_bound_to_the_school_they_signed_in_at(self):
        from django.urls import reverse

        from accounts.isolation import SESSION_SCHOOL_KEY

        self.assertTrue(self._sign_in(self.here, 'ama@school.com', 'pass-here-123'))
        self.assertEqual(self.here.session[SESSION_SCHOOL_KEY], self.tenant.schema_name)

        # Simulate a session that somehow reached a different school (the
        # guard that matters once schools share tables).
        session = self.here.session
        session[SESSION_SCHOOL_KEY] = self.other.schema_name
        session.save()
        with self.assertLogs('accounts.middleware', level='WARNING'):
            response = self.here.get(reverse('core:index'))

        self.assertEqual(response.status_code, 302)
        self.assertNotIn('_auth_user_id', self.here.session)

    def test_cached_data_is_per_school(self):
        from django.core.cache import cache

        cache.set('isolation-check', 'here')
        with self._in_other_school():
            self.assertIsNone(cache.get('isolation-check'))
            cache.set('isolation-check', 'there')
        self.assertEqual(cache.get('isolation-check'), 'here')

    def test_lockouts_at_one_school_do_not_affect_another(self):
        from django.conf import settings

        with self._in_other_school():
            User.objects.create_user(email='ama@school.com', password='pass-there-123', is_teacher=True)

        for _ in range(settings.AXES_FAILURE_LIMIT):
            self._sign_in(self.here, 'ama@school.com', 'wrong-password')
        self.assertFalse(self._sign_in(self.here, 'ama@school.com', 'pass-here-123'), 'should be locked out here')

        self.assertTrue(self._sign_in(self.there, 'ama@school.com', 'pass-there-123'))


class SignInLockoutTests(SchoolTestCase):
    """
    Too many wrong passwords lock that sign-in name on that device only -
    never everyone at the school - and an admin, or a new password, unlocks it.
    """

    SCHOOL_WIFI = '41.66.1.10'

    def setUp(self):
        from django.core.cache import cache
        from django_tenants.test.client import TenantClient

        cache.clear()
        self.client = TenantClient(self.tenant)
        self.ama = User.objects.create_user(
            email='ama@school.com', password='ama-pass-123', is_teacher=True, phone='0241234567',
        )
        self.kofi = User.objects.create_user(email='kofi@school.com', password='kofi-pass-123', is_teacher=True)

    def _sign_in(self, username, password, ip=SCHOOL_WIFI):
        from django_tenants.test.client import TenantClient

        client = TenantClient(self.tenant)
        client.post(
            reverse('accounts:login'), {'username': username, 'password': password},
            HTTP_CF_CONNECTING_IP=ip,
        )
        return '_auth_user_id' in client.session

    def _lock(self, username, ip=SCHOOL_WIFI):
        from django.conf import settings
        for _ in range(settings.AXES_FAILURE_LIMIT):
            self._sign_in(username, 'wrong-password', ip)

    def test_one_persons_mistakes_dont_lock_out_colleagues(self):
        self._lock('ama@school.com')

        self.assertTrue(self._sign_in('kofi@school.com', 'kofi-pass-123'))

    def test_the_person_is_locked_on_that_device_only(self):
        self._lock('ama@school.com')

        self.assertFalse(self._sign_in('ama@school.com', 'ama-pass-123'))
        self.assertTrue(self._sign_in('ama@school.com', 'ama-pass-123', ip='102.176.5.5'))

    def test_failures_are_recorded_under_the_name_typed(self):
        from axes.models import AccessAttempt

        self._sign_in('ama@school.com', 'wrong-password')

        attempt = AccessAttempt.objects.get()
        self.assertEqual(attempt.username, 'ama@school.com')
        self.assertEqual(attempt.ip_address, self.SCHOOL_WIFI)

    def test_a_new_password_unlocks(self):
        from accounts.services import set_temporary_password

        self._lock('ama@school.com')
        password = set_temporary_password(self.ama)

        self.assertTrue(self._sign_in('ama@school.com', password))

    def test_locked_under_any_sign_in_name(self):
        from accounts.lockouts import locked_user_ids, unlock

        self._lock('0241234567')  # signed in by phone number
        self.assertEqual(locked_user_ids(), {self.ama.pk})

        self.assertEqual(unlock([self.ama]), 1)
        self.assertEqual(locked_user_ids(), set())
        self.assertTrue(self._sign_in('0241234567', 'ama-pass-123'))

    def test_admin_sees_and_lifts_the_lockout(self):
        from datetime import date

        from django_tenants.test.client import TenantClient
        from teachers.models import Teacher

        teacher = Teacher.objects.create(
            first_name='Ama', last_name='Mensah', email='ama@school.com', staff_id='T-001',
            phone_number='0241234567', date_of_birth=date(1990, 1, 1), user=self.ama,
        )
        admin = User.objects.create_user(email='admin@school.com', password='admin-pass-123', is_school_admin=True)
        admin_client = TenantClient(self.tenant)
        admin_client.force_login(admin)
        self._lock('ama@school.com')

        page = admin_client.get(reverse('accounts:users_access') + '?kind=teachers')
        self.assertContains(page, 'locked out after too many wrong passwords')
        self.assertContains(page, 'Unlock now')

        response = admin_client.post(
            reverse('accounts:users_access_unlock', args=['teachers']), {'ids': [teacher.pk]},
            HTTP_HX_REQUEST='true',
        )
        self.assertIn('1 person can sign in again', response['HX-Trigger'])
        self.assertTrue(self._sign_in('ama@school.com', 'ama-pass-123'))


class ClientAddressTests(TestCase):
    """Whose address a sign-in counts against (accounts.lockouts.client_ip)."""

    def _ip(self, remote, **headers):
        from django.test import RequestFactory

        from accounts.lockouts import client_ip
        return client_ip(RequestFactory().get('/', REMOTE_ADDR=remote, **headers))

    def test_cloudflare_address_through_our_proxy(self):
        self.assertEqual(self._ip('172.19.0.5', HTTP_CF_CONNECTING_IP='41.66.1.10', HTTP_X_REAL_IP='162.158.1.1'), '41.66.1.10')

    def test_nginx_address_without_cloudflare(self):
        self.assertEqual(self._ip('172.19.0.5', HTTP_X_REAL_IP='41.66.1.10'), '41.66.1.10')

    def test_headers_ignored_from_outside(self):
        self.assertEqual(self._ip('41.66.1.10', HTTP_CF_CONNECTING_IP='1.2.3.4'), '41.66.1.10')

    def test_junk_header_ignored(self):
        self.assertEqual(self._ip('172.19.0.5', HTTP_CF_CONNECTING_IP='not-an-ip'), '172.19.0.5')


class FirstSignInTests(SchoolTestCase):
    """A new teacher's first sign-in: change the temporary password, set up, reach their dashboard."""

    def setUp(self):
        from django_tenants.test.client import TenantClient

        self.client = TenantClient(self.tenant)
        self.user = User.objects.create_user(
            email=None, phone='+233559001234', password='temp-pass-12', is_teacher=True,
            must_change_password=True, profile_setup_completed=False,
        )

    def test_changing_the_password_keeps_them_signed_in_and_setup_ends_on_their_dashboard(self):
        from django.urls import reverse

        # Through the sign-in form with their phone, as a teacher would
        self.client.post(reverse('accounts:login'), {'username': '055 900 1234', 'password': 'temp-pass-12'})
        self.assertIn('_auth_user_id', self.client.session)
        response = self.client.post(reverse('accounts:password_change'), {
            'old_password': 'temp-pass-12', 'new_password1': 'Fresh-Pass-2026', 'new_password2': 'Fresh-Pass-2026',
        })
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertFalse(self.user.must_change_password)
        # Still signed in: on to profile setup, not back to the sign-in page
        response = self.client.get('/', follow=True)
        self.assertNotIn('/login/', response.redirect_chain[-1][0])
        self.assertIn('/profile-setup/', response.redirect_chain[-1][0])

        self.user.profile_setup_completed = False
        self.user.save(update_fields=['profile_setup_completed'])
        session = self.client.session
        session['profile_setup_step'] = 'complete'
        session.save()
        response = self.client.post(reverse('accounts:profile_setup_step', args=['complete']), follow=True)
        self.assertEqual(response.redirect_chain[0][0], reverse('core:index'))
        self.assertNotContains(response, 'do not have permission')

    def test_background_requests_are_not_sent_to_the_password_form(self):
        from django.urls import reverse

        self.client.force_login(self.user)
        self.assertRedirects(self.client.get('/'), reverse('accounts:password_change'), fetch_redirect_response=False)
        response = self.client.get('/sw.js')
        self.assertNotEqual(response.get('Location'), reverse('accounts:password_change'))


class GiveWholeClassLoginsTests(SchoolTestCase):
    """Users & Access: "Give them all logins" for one class of students."""

    def setUp(self):
        from datetime import date
        from django_tenants.test.client import TenantClient
        from academics.models import Class
        from students.models import Student

        self.client = TenantClient(self.tenant)
        User.objects.create_user(email='admin@school.com', password='adminpass123', is_school_admin=True)
        self.client.login(email='admin@school.com', password='adminpass123')
        self.b1 = Class.objects.create(level_type='basic', level_number=1, section='A', is_active=True)
        self.b2 = Class.objects.create(level_type='basic', level_number=2, section='A', is_active=True)
        def student(n, cls):
            return Student.objects.create(first_name=f'Kid{n}', last_name='Mensah', gender='M', date_of_birth=date(2015, 1, 1),
                                          admission_number=f'ADM-{n}', admission_date=date(2024, 1, 1), current_class=cls)
        self.in_b1 = [student(1, self.b1), student(2, self.b1)]
        self.in_b2 = student(3, self.b2)

    def test_gives_logins_to_the_chosen_class_only(self):
        from django.urls import reverse

        page = self.client.get(reverse('accounts:users_access'), {'kind': 'students', 'class': self.b1.pk})
        self.assertContains(page, '2 students in B1')
        self.assertContains(page, 'Give them all logins')
        slips = self.client.post(reverse('accounts:users_access_slips', args=['students']),
                                 {'without_login': '1', 'class': self.b1.pk})
        self.assertEqual(len(slips.context['batch'].slips), 2)
        for s in self.in_b1:
            s.refresh_from_db()
            self.assertIsNotNone(s.user_id)
        self.in_b2.refresh_from_db()
        self.assertIsNone(self.in_b2.user_id)
        # Now they have logins not used yet: a reprint button each, no "give them all"
        page = self.client.get(reverse('accounts:users_access'), {'kind': 'students', 'class': self.b1.pk})
        self.assertNotContains(page, 'Give them all logins')
        self.assertContains(page, 'Reprint slip', count=2)
