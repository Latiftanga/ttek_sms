import re

from django import forms
from django.contrib.auth.forms import AuthenticationForm


class LoginForm(AuthenticationForm):
    """
    Sign-in form. The login can be an email, a phone number, or a student's
    admission number; accounts.backends.IdentifierBackend resolves it.
    """

    username = forms.CharField(
        label="Email, phone or admission number",
        max_length=254,
        widget=forms.TextInput(attrs={
            'autofocus': True,
            'autocomplete': 'username',
            'autocapitalize': 'none',
        })
    )
    password = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput(attrs={
            'autocomplete': 'current-password',
        })
    )

    error_messages = {
        'invalid_login': "That login or password is incorrect. Please try again.",
        'inactive': "This account is inactive. Contact your administrator.",
    }

    def clean_username(self):
        username = self.cleaned_data.get('username', '').strip()
        if '@' in username:
            return username.lower()
        return username


PHONE_RE = re.compile(r'^\+?[\d\s\-()]{7,17}$')


class ProfilePhoneForm(forms.Form):
    """Validate phone number for profile setup."""
    phone = forms.CharField(
        max_length=17,
        required=False,
    )
    address = forms.CharField(
        max_length=500,
        required=False,
    )

    def clean_phone(self):
        phone = self.cleaned_data.get('phone', '').strip()
        if phone and not PHONE_RE.match(phone):
            raise forms.ValidationError('Enter a valid phone number.')
        return phone

    def clean_address(self):
        return self.cleaned_data.get('address', '').strip()