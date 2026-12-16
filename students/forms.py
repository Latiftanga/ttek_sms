import re
from datetime import date
from django import forms
from django.utils.translation import gettext_lazy as _
from academics.models import Class
from core.models import AcademicYear
from .models import Student, Guardian, House, Exeat, HouseMaster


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
    # Ghana: +233XXXXXXXXX (10 digits after country code) or 0XXXXXXXXX (10 digits)
    if cleaned.startswith('233'):
        cleaned = '0' + cleaned[3:]  # Convert to local format

    # Handle leading zero stripped by Excel/pandas (e.g., 0241234567 → 241234567)
    if len(cleaned) == 9 and not cleaned.startswith('0'):
        cleaned = '0' + cleaned

    # Validate length (most phone numbers are 10-15 digits)
    if len(cleaned) < 10:
        raise forms.ValidationError(_("Phone number too short (minimum 10 digits)"))
    if len(cleaned) > 15:
        raise forms.ValidationError(_("Phone number too long (maximum 15 digits)"))

    # Validate it contains only digits
    if not cleaned.isdigit():
        raise forms.ValidationError(_("Phone number should contain only digits"))

    return cleaned


class BulkImportForm(forms.Form):
    """Form for bulk importing students from Excel/CSV."""
    file = forms.FileField(
        help_text="Upload an Excel (.xlsx) or CSV file"
    )

    def clean_file(self):
        file = self.cleaned_data.get('file')
        if file:
            ext = file.name.split('.')[-1].lower()
            if ext not in ['xlsx', 'csv']:
                raise forms.ValidationError("Only .xlsx and .csv files are supported.")
        return file


class GuardianForm(forms.ModelForm):
    """Form for creating/editing guardians."""
    phone_number = forms.CharField(
        label=_("Phone Number"),
        widget=forms.TextInput(attrs={'placeholder': 'Phone number', 'required': True, 'type': 'tel'})
    )

    class Meta:
        model = Guardian
        fields = [
            'full_name', 'phone_number', 'other_phones', 'email', 'occupation', 'religion', 'address'
        ]
        widgets = {
            'full_name': forms.TextInput(attrs={'placeholder': 'Full name'}),
            'email': forms.EmailInput(attrs={'placeholder': 'Email (optional)'}),
            'other_phones': forms.TextInput(attrs={'placeholder': 'Other numbers (optional)'}),
            'occupation': forms.TextInput(attrs={'placeholder': 'Occupation (optional)'}),
            'religion': forms.TextInput(attrs={'placeholder': 'Religion (optional)'}),
            'address': forms.Textarea(attrs={'rows': 2, 'placeholder': 'Address (optional)'}),
        }

    def clean_phone_number(self):
        """Validate and normalize phone number."""
        phone = self.cleaned_data.get('phone_number')
        normalized = validate_phone_number(phone)

        # Check for uniqueness (excluding current instance if editing)
        qs = Guardian.objects.filter(phone_number=normalized)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError(_("A guardian with this phone number already exists."))

        return normalized


class StudentForm(forms.ModelForm):
    """Form for creating/editing individual students (without guardian fields)."""

    # Maximum photo size in bytes (5MB)
    MAX_PHOTO_SIZE = 5 * 1024 * 1024

    class Meta:
        model = Student
        fields = [
            # Personal info
            'first_name', 'middle_name', 'last_name',
            'date_of_birth', 'gender', 'photo',
            'address', 'phone',
            # Health & identification
            'blood_group', 'health_conditions', 'ghana_card_number', 'nhis_number',
            # Languages
            'mother_tongue', 'other_languages',
            # Admission
            'admission_number', 'admission_date',
            # Enrollment
            'current_class',
            # House & Residence (SHS)
            'house', 'residence_type',
            # Status
            'status',
        ]
        widgets = {
            'first_name': forms.TextInput(attrs={'placeholder': 'First name'}),
            'middle_name': forms.TextInput(attrs={'placeholder': 'Middle name (optional)'}),
            'last_name': forms.TextInput(attrs={'placeholder': 'Last name'}),
            'date_of_birth': forms.DateInput(attrs={'type': 'date'}),
            'address': forms.TextInput(attrs={'placeholder': 'Student address'}),
            'phone': forms.TextInput(attrs={'placeholder': 'Phone number (optional)', 'type': 'tel'}),
            'health_conditions': forms.Textarea(attrs={
                'rows': 2, 'placeholder': 'Allergies, medical conditions, medications (optional)'
            }),
            'ghana_card_number': forms.TextInput(attrs={'placeholder': 'GHA-XXXXXXXXX-X (optional)'}),
            'nhis_number': forms.TextInput(attrs={'placeholder': 'NHIS card number (optional)'}),
            'mother_tongue': forms.TextInput(attrs={'placeholder': 'e.g., Twi, Ewe, Ga (optional)'}),
            'other_languages': forms.TextInput(attrs={'placeholder': 'e.g., English, French (optional)'}),
            'admission_number': forms.TextInput(attrs={'placeholder': 'e.g., STU-2024-001'}),
            'admission_date': forms.DateInput(attrs={'type': 'date'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Only show active classes
        self.fields['current_class'].queryset = Class.objects.filter(is_active=True)
        self.fields['current_class'].required = False

        # admission_number is immutable once assigned — lock it on edit
        if self.instance and self.instance.pk:
            self.fields['admission_number'].disabled = True

        # Leaving (with a date and reason) and re-admitting have their own
        # forms on the student page; here a student is only Active or
        # Suspended, and a student who has left keeps their status.
        if 'status' in self.fields:
            in_school = [Student.Status.ACTIVE, Student.Status.SUSPENDED]
            current = self.instance.status if self.instance and self.instance.pk else None
            if current and current not in in_school:
                self.fields['status'].disabled = True
                self.fields['status'].help_text = 'Use Re-admit below to bring them back.'
            else:
                self.fields['status'].choices = [
                    (value, label) for value, label in Student.Status.choices if value in in_school
                ]
                self.fields['status'].help_text = 'If they left the school, use Record leaving below.'

        # Get school config from tenant
        from django.db import connection
        tenant = connection.tenant

        # Check if student's current class is SHS (for editing existing students)
        student_class_is_shs = False
        if self.instance and self.instance.pk and self.instance.current_class:
            student_class_is_shs = self.instance.current_class.level_type == 'shs'

        # School has SHS capability
        school_has_shs = tenant.education_system in ('shs', 'both')

        # House field - show for SHS students or if school has houses and is SHS-capable
        if tenant.has_houses and (student_class_is_shs or school_has_shs):
            self.fields['house'].queryset = House.objects.filter(is_active=True)
            self.fields['house'].required = False
        elif 'house' in self.fields:
            del self.fields['house']

        # Residence type - show only for SHS classes
        # For new students in schools with SHS: show field (they might select SHS class)
        # For existing students: show only if their class is SHS
        if self.instance and self.instance.pk:
            # Editing existing student - show only if class is SHS
            if student_class_is_shs:
                self.fields['residence_type'].required = False
            elif 'residence_type' in self.fields:
                del self.fields['residence_type']
        else:
            # New student - show if school has SHS capability
            if school_has_shs:
                self.fields['residence_type'].required = False
            elif 'residence_type' in self.fields:
                del self.fields['residence_type']

    def clean_photo(self):
        """Validate photo file size."""
        photo = self.cleaned_data.get('photo')
        if photo and hasattr(photo, 'size'):
            if photo.size > self.MAX_PHOTO_SIZE:
                raise forms.ValidationError(
                    "Photo size exceeds 5MB limit. Please upload a smaller image."
                )
        return photo

    def clean_admission_date(self):
        """
        Not after the last school year set up: a date like 2029 is a slip of
        the year, and the student would be on no class list until then.
        """
        from students.enrollment import latest_admission_date

        admitted = self.cleaned_data.get('admission_date')
        latest = latest_admission_date()
        if admitted and latest and admitted > latest:
            raise forms.ValidationError(
                f"{admitted:%-d %b %Y} is after the last school year set up ends "
                f"({latest:%-d %b %Y}). Check the year."
            )
        return admitted

    def clean_phone(self):
        """Validate and normalize student phone number (optional field)."""
        phone = self.cleaned_data.get('phone')
        if phone:
            return validate_phone_number(phone)
        return phone


class StudentGuardianForm(forms.Form):
    """Form for adding a guardian to a student."""
    guardian = forms.ModelChoiceField(
        queryset=Guardian.objects.all(),
        required=True,
        widget=forms.HiddenInput()
    )
    relationship = forms.ChoiceField(
        choices=Guardian.Relationship.choices,
        initial=Guardian.Relationship.GUARDIAN
    )
    is_primary = forms.BooleanField(required=False, initial=False)
    is_emergency_contact = forms.BooleanField(required=False, initial=True)


class HouseForm(forms.ModelForm):
    """Form for creating/editing houses."""
    class Meta:
        model = House
        fields = ['name', 'color', 'color_code', 'motto', 'description', 'is_active']
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'e.g., Blue House, Nkrumah House'}),
            'color': forms.TextInput(attrs={'placeholder': 'e.g., Blue, Red, Green'}),
            'color_code': forms.TextInput(attrs={'type': 'color', 'class': 'h-10'}),
            'motto': forms.TextInput(attrs={'placeholder': 'House motto (optional)'}),
            'description': forms.Textarea(attrs={'rows': 2, 'placeholder': 'Description (optional)'}),
        }


class ExeatForm(forms.ModelForm):
    """Form for creating/editing exeat requests."""

    class Meta:
        model = Exeat
        fields = [
            'student', 'exeat_type', 'reason', 'destination',
            'departure_date', 'departure_time',
            'expected_return_date', 'expected_return_time',
        ]
        widgets = {
            'reason': forms.Textarea(attrs={'rows': 2, 'placeholder': 'Reason for exeat'}),
            'destination': forms.TextInput(attrs={'placeholder': 'Where student is going'}),
            'departure_date': forms.DateInput(attrs={'type': 'date'}),
            'departure_time': forms.TimeInput(attrs={'type': 'time'}),
            'expected_return_date': forms.DateInput(attrs={'type': 'date'}),
            'expected_return_time': forms.TimeInput(attrs={'type': 'time'}),
        }

    def __init__(self, *args, students=None, **kwargs):
        super().__init__(*args, **kwargs)
        if students is not None:
            self.fields['student'].queryset = students

    def clean_student(self):
        student = self.cleaned_data.get('student')
        if student:
            guardian = student.get_primary_guardian()
            if not guardian:
                raise forms.ValidationError(
                    _("This student has no primary guardian. Please assign a guardian before creating an exeat.")
                )
            if not guardian.phone_number:
                raise forms.ValidationError(
                    _("The student's guardian has no phone number. Please update guardian contact information.")
                )
        return student

    def clean(self):
        cleaned_data = super().clean()
        student = cleaned_data.get('student')
        departure_date = cleaned_data.get('departure_date')
        expected_return_date = cleaned_data.get('expected_return_date')

        # Validate departure date is not in the past (only for new exeats)
        if departure_date and not self.instance.pk:
            if departure_date < date.today():
                self.add_error('departure_date', _("Departure date cannot be in the past."))

        # Validate return date is after departure date
        if departure_date and expected_return_date:
            if expected_return_date < departure_date:
                self.add_error('expected_return_date', _("Return date cannot be before departure date."))

        # Prevent duplicate active exeats for the same student
        if student and departure_date and not self.instance.pk:
            active_statuses = [Exeat.Status.PENDING, Exeat.Status.RECOMMENDED, Exeat.Status.APPROVED, Exeat.Status.ACTIVE]
            overlapping = Exeat.objects.filter(
                student=student,
                status__in=active_statuses,
                departure_date__lte=expected_return_date or departure_date,
                expected_return_date__gte=departure_date,
            ).exists()
            if overlapping:
                raise forms.ValidationError(
                    _("This student already has an active or pending exeat that overlaps with these dates.")
                )

        return cleaned_data


class HouseMasterForm(forms.ModelForm):
    """Form for assigning a teacher as housemaster."""

    class Meta:
        model = HouseMaster
        fields = ['teacher', 'house', 'academic_year', 'is_senior']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Default to current academic year
        current_year = AcademicYear.get_current()
        if current_year:
            self.fields['academic_year'].initial = current_year

        # Only show active houses
        self.fields['house'].queryset = House.objects.filter(is_active=True)

        # Get teachers
        from teachers.models import Teacher
        self.fields['teacher'].queryset = Teacher.objects.filter(
            status='active'
        ).select_related('user').order_by('last_name', 'first_name')

    def clean(self):
        cleaned_data = super().clean()
        teacher = cleaned_data.get('teacher')
        house = cleaned_data.get('house')
        academic_year = cleaned_data.get('academic_year')
        is_senior = cleaned_data.get('is_senior')

        if teacher and house and academic_year:
            # Single query to check all constraints
            existing = HouseMaster.objects.filter(
                academic_year=academic_year,
                is_active=True,
            )
            if self.instance.pk:
                existing = existing.exclude(pk=self.instance.pk)
            existing = existing.values_list('teacher_id', 'house_id', 'is_senior')

            for t_id, h_id, senior in existing:
                if t_id == teacher.pk and h_id == house.pk:
                    raise forms.ValidationError(
                        _("This teacher is already assigned to this house.")
                    )
                if t_id == teacher.pk and h_id != house.pk:
                    raise forms.ValidationError(
                        _("This teacher is already assigned to another house.")
                    )
                if is_senior and senior:
                    raise forms.ValidationError(
                        _("There is already a senior housemaster for this academic year.")
                    )

        return cleaned_data
