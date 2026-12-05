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
