"""
Sign in with whatever the person actually knows: their email, their phone
number, or - for students - their admission number.
"""
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.db import connection
from django_tenants.utils import get_public_schema_name

from .phone import normalize_login_phone

UserModel = get_user_model()


def find_user_by_identifier(identifier):
    """
    Return the single user ``identifier`` refers to, or None.

    - Anything containing ``@`` is an email (case-insensitive).
    - Otherwise it may be a phone number, a student's admission number, or
      both (admission numbers can be all digits). If those point at
      different users the identifier is ambiguous and nobody is returned,
      rather than guessing which account was meant.
    """
    identifier = (identifier or '').strip()
    if not identifier:
        return None

    if '@' in identifier:
        return UserModel._default_manager.filter(email__iexact=identifier).first()

    matches = {}
    phone = normalize_login_phone(identifier)
    if phone:
        user = UserModel._default_manager.filter(phone=phone).first()
        if user:
            matches[user.pk] = user

    if connection.schema_name != get_public_schema_name():
        Student = apps.get_model('students', 'Student')
        student = (
            Student.objects.select_related('user')
            .filter(admission_number__iexact=identifier, user__isnull=False)
            .first()
        )
        if student:
            matches[student.user.pk] = student.user

    if len(matches) == 1:
        return next(iter(matches.values()))
    return None


class IdentifierBackend(ModelBackend):
    """ModelBackend that resolves the login identifier with find_user_by_identifier."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if username is None:
            username = kwargs.get(UserModel.USERNAME_FIELD)
        if username is None or password is None:
            return None

        user = find_user_by_identifier(username)
        if user is None:
            # Run the hasher anyway so response time doesn't reveal whether
            # the identifier exists (same mitigation as ModelBackend).
            UserModel().set_password(password)
            return None
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
