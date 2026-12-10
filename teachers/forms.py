import re
from django import forms
from django.utils.translation import gettext_lazy as _
from .models import Teacher, Promotion, Qualification


def validate_phone_number(phone):
    """
    Validate and normalize phone number.
    Accepts formats like: 0241234567, +233241234567, 233241234567
    Returns normalized phone number or raises ValidationError.
    """
    if not phone:
        return phone

    # Remove all non-digit characters except +
    cleaned = re.sub(r'[^\d+]', '', phone)

    # Remove leading + if present
    if cleaned.startswith('+'):
        cleaned = cleaned[1:]

    # Handle Ghana numbers (can be extended for other countries)
    if cleaned.startswith('233'):
        cleaned = '0' + cleaned[3:]

    # Handle leading zero stripped by Excel/pandas (e.g., 0241234567 → 241234567)
    if len(cleaned) == 9 and not cleaned.startswith('0'):
        cleaned = '0' + cleaned

    # Validate length
    if len(cleaned) < 10:
        raise forms.ValidationError(_("Phone number too short (minimum 10 digits)"))
    if len(cleaned) > 15:
        raise forms.ValidationError(_("Phone number too long (maximum 15 digits)"))

    # Validate it contains only digits
    if not cleaned.isdigit():
        raise forms.ValidationError(_("Phone number should contain only digits"))

    return cleaned


class TeacherForm(forms.ModelForm):
    class Meta:
        model = Teacher
        # No status: leaving and coming back are their own buttons on the
        # teacher's page (teachers/leaving.py), which hand over classes and
        # switch the login off and on
        fields = [
            'title', 'first_name', 'middle_name', 'last_name', 'gender',
            'date_of_birth', 'ghana_card_number', 'ssnit_number',
            'staff_id', 'staff_category',
            'licence_number',
            'employment_date', 'date_posted_to_current_school',
            'phone_number', 'email', 'address', 'photo', 'nationality'
        ]
        widgets = {
            'date_of_birth': forms.DateInput(attrs={'type': 'date'}),
            'employment_date': forms.DateInput(attrs={'type': 'date'}),
            'date_posted_to_current_school': forms.DateInput(attrs={'type': 'date'}),
            'address': forms.TextInput(),
        }

    def clean_phone_number(self):
        """Validate and normalize phone number."""
        phone = self.cleaned_data.get('phone_number')
        if phone:
            return validate_phone_number(phone)
        return phone


class PromotionForm(forms.ModelForm):
    class Meta:
        model = Promotion
        fields = ['rank', 'date_promoted']
        widgets = {
            'date_promoted': forms.DateInput(attrs={'type': 'date'}),
        }


class QualificationForm(forms.ModelForm):
    class Meta:
        model = Qualification
        fields = ['title', 'institution', 'date_started', 'date_ended', 'status']
        widgets = {
            'date_started': forms.DateInput(attrs={'type': 'date'}),
            'date_ended': forms.DateInput(attrs={'type': 'date'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        date_started = cleaned_data.get('date_started')
        date_ended = cleaned_data.get('date_ended')

        if date_started and date_ended and date_ended < date_started:
            raise forms.ValidationError(_("End date cannot be before start date."))

        return cleaned_data

def next_staff_id():
    """
    The next free staff number, following the school's own pattern: after
    BT004 comes BT005; with none yet, T001.
    """
    pattern = re.compile(r'^([A-Za-z-]*)(\d+)$')
    prefixes = {}
    for staff_id in Teacher.objects.values_list('staff_id', flat=True):
        m = pattern.match(staff_id or '')
        if m:
            prefix, digits = m.groups()
            best = prefixes.get(prefix, (0, 0, 0))
            prefixes[prefix] = (best[0] + 1, max(best[1], int(digits)), max(best[2], len(digits)))
    if prefixes:
        prefix, (_, highest, width) = max(prefixes.items(), key=lambda kv: kv[1][0])
    else:
        prefix, highest, width = 'T', 0, 3
    number = highest + 1
    while True:
        candidate = f'{prefix}{number:0{width}d}'
        if not Teacher.objects.filter(staff_id__iexact=candidate).exists():
            return candidate
        number += 1


class QuickTeacherForm(forms.ModelForm):
    """
    Adding a teacher in one go: who they are and the phone they'll sign in
    with. Everything else (date of birth, Ghana Card, SSNIT, ...) can be
    filled in later under Edit. The staff number is made up if left blank.
    """

    class Meta:
        model = Teacher
        fields = ['title', 'first_name', 'last_name', 'gender', 'phone_number', 'email', 'staff_id']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['phone_number'].required = True
        self.fields['phone_number'].label = 'Phone number'
        self.fields['phone_number'].help_text = 'They sign in with this number.'
        self.fields['email'].required = False
        self.fields['email'].label = 'Email (optional)'
        self.fields['staff_id'].required = False
        self.fields['staff_id'].label = 'Staff number (optional)'
        self.fields['staff_id'].help_text = f'Leave blank and we will use {next_staff_id()}.'

    def clean_phone_number(self):
        from accounts.models import User
        from accounts.phone import normalize_login_phone

        raw = self.cleaned_data.get('phone_number', '')
        e164 = normalize_login_phone(raw)
        if not e164:
            raise forms.ValidationError('Enter a phone number like 024 123 4567.')
        # The same person coming back, or a number typed twice
        for teacher in Teacher.objects.exclude(phone_number=''):
            if normalize_login_phone(teacher.phone_number) == e164:
                raise forms.ValidationError(
                    f'{teacher.full_name} already has this number. If they have come back, '
                    f'open their page instead of adding them again.'
                )
        if User.objects.filter(phone=e164).exists():
            raise forms.ValidationError('Another account (a parent or staff member) already uses this number.')
        return validate_phone_number(raw)

    def clean_email(self):
        from accounts.models import User

        email = (self.cleaned_data.get('email') or '').strip()
        if not email:
            return None
        if Teacher.objects.filter(email__iexact=email).exists() or User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError('Another account already uses this email. Leave it blank if unsure.')
        return email

    def clean_staff_id(self):
        staff_id = (self.cleaned_data.get('staff_id') or '').strip()
        if not staff_id:
            return next_staff_id()
        if Teacher.objects.filter(staff_id__iexact=staff_id).exists():
            raise forms.ValidationError('Another teacher already has this staff number.')
        return staff_id
