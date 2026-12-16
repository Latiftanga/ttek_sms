import logging
import secrets
import uuid
from datetime import timedelta
from io import BytesIO

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import models
from django.conf import settings
from django.utils.translation import gettext_lazy as _
from django.utils import timezone

from PIL import Image, UnidentifiedImageError

from accounts.constants import INVITATION_EXPIRY_HOURS

logger = logging.getLogger(__name__)


class House(models.Model):
    """
    Represents a school house for grouping students.
    Used for inter-house competitions, organizing students, etc.
    """
    name = models.CharField(
        _("house name"),
        max_length=50,
        unique=True,
        help_text="e.g., Blue House, Nkrumah House"
    )
    color = models.CharField(
        _("color name"),
        max_length=30,
        blank=True,
        help_text="e.g., Blue, Red, Green"
    )
    color_code = models.CharField(
        _("color code"),
        max_length=7,
        blank=True,
        help_text="Hex color code e.g., #3B82F6"
    )
    motto = models.CharField(
        _("motto"),
        max_length=255,
        blank=True
    )
    description = models.TextField(_("description"), blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("House")
        verbose_name_plural = _("Houses")
        ordering = ['name']

    def __str__(self):
        return self.name

    @property
    def student_count(self):
        """Return count of active students in this house.

        Prefers the annotated value (student_count_val) when available
        to avoid an extra DB query. Falls back to a count query.
        """
        if hasattr(self, 'student_count_val'):
            return self.student_count_val
        return self.students.filter(status='active').count()


class Guardian(models.Model):
    """
    Represents a guardian or parent of a student.
    A guardian can be associated with multiple students.
    """
    class Relationship(models.TextChoices):
        FATHER = 'father', _('Father')
        MOTHER = 'mother', _('Mother')
        BROTHER = 'brother', _('Brother')
        SISTER = 'sister', _('Sister')
        UNCLE = 'uncle', _('Uncle')
        AUNT = 'aunt', _('Aunt')
        GRANDFATHER = 'grandfather', _('Grandfather')
        GRANDMOTHER = 'grandmother', _('Grandmother')
        GUARDIAN = 'guardian', _('Guardian')
        # Besides family: who recommended the child, and who answers for
        # them (often the fees)
        REFEREE = 'referee', _('Referee')
        GUARANTOR = 'guarantor', _('Guarantor')
        OTHER = 'other', _('Other')

    # Link to User account for portal access
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='guardian_profile',
        help_text="Associated user account for guardian portal login"
    )

    class NotifyPref(models.TextChoices):
        SMS = 'sms', _('SMS Only')
        EMAIL = 'email', _('Email Only')
        BOTH = 'both', _('SMS & Email')
        NONE = 'none', _('No Notifications')

    # Personal Information
    full_name = models.CharField(_("full name"), max_length=255)
    phone_number = models.CharField(_("phone number"), max_length=20, unique=True)
    # More ways to reach them, as written. Never used for SMS or for
    # recognising a guardian: phone_number is their one main number.
    other_phones = models.CharField(_("other phone numbers"), max_length=100, blank=True)
    email = models.EmailField(_("email address"), blank=True, null=True)
    occupation = models.CharField(_("occupation"), max_length=100, blank=True)
    religion = models.CharField(_("religion"), max_length=50, blank=True)
    address = models.TextField(_("address"), blank=True)
    notification_preference = models.CharField(
        max_length=5,
        choices=NotifyPref.choices,
        default=NotifyPref.SMS,
        help_text="How this guardian prefers to receive notifications"
    )

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Guardian")
        verbose_name_plural = _("Guardians")
        ordering = ['full_name']
        indexes = [
            models.Index(fields=['phone_number'], name='students_gdn_phone_idx'),
            models.Index(fields=['email'], name='guardian_email_idx'),
            models.Index(fields=['user'], name='guardian_user_idx'),
        ]

    def __str__(self):
        return self.full_name


class StudentGuardian(models.Model):
    """
    Through model for Student-Guardian many-to-many relationship.
    Stores the relationship type and whether this is the primary guardian.
    """
    student = models.ForeignKey(
        'Student',
        on_delete=models.CASCADE,
        related_name='student_guardians'
    )
    guardian = models.ForeignKey(
        Guardian,
        on_delete=models.CASCADE,
        related_name='guardian_students'
    )
    relationship = models.CharField(
        _("relationship"),
        max_length=20,
        choices=Guardian.Relationship.choices,
        default=Guardian.Relationship.GUARDIAN
    )
    is_primary = models.BooleanField(
        _("primary guardian"),
        default=False,
        help_text=_("Is this the primary guardian/contact?")
    )
    is_emergency_contact = models.BooleanField(
        _("emergency contact"),
        default=True,
        help_text=_("Can be contacted in emergencies?")
    )

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Student Guardian")
        verbose_name_plural = _("Student Guardians")
        unique_together = ['student', 'guardian']
        ordering = ['-is_primary', 'guardian__full_name']
        indexes = [
            models.Index(fields=['student', 'is_primary'], name='sg_student_primary_idx'),
            models.Index(fields=['guardian'], name='sg_guardian_idx'),
        ]

    def __str__(self):
        return f"{self.guardian.full_name} ({self.get_relationship_display()}) - {self.student.full_name}"

    def save(self, *args, **kwargs):
        # If this is set as primary, unset other primary guardians for this student
        if self.is_primary:
            from django.db import transaction
            with transaction.atomic():
                StudentGuardian.objects.select_for_update().filter(
                    student=self.student,
                    is_primary=True,
                ).exclude(pk=self.pk).update(is_primary=False)
                super().save(*args, **kwargs)
        else:
            super().save(*args, **kwargs)


# Below this age, months are worth showing (creche, nursery and KG).
AGE_WITH_MONTHS_UNTIL = 6


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def format_age(date_of_birth, today):
    """
    A readable age on ``today``: weeks for newborns, months under a year,
    years and months for young children, whole years after that. "—" when
    the date of birth is missing or in the future.
    """
    if not date_of_birth or date_of_birth > today:
        return "—"
    months = (today.year - date_of_birth.year) * 12 + today.month - date_of_birth.month
    if today.day < date_of_birth.day:
        months -= 1
    if months < 1:
        weeks = (today - date_of_birth).days // 7
        return _plural(weeks, 'week') if weeks else "under a week"
    years, months = divmod(months, 12)
    if not years:
        return _plural(months, 'month')
    if years >= AGE_WITH_MONTHS_UNTIL or not months:
        return _plural(years, 'year')
    return f"{_plural(years, 'year')} {_plural(months, 'month')}"


class Student(models.Model):
    """
    Represents a student enrolled in the school.
    """
    class Gender(models.TextChoices):
        MALE = 'M', _('Male')
        FEMALE = 'F', _('Female')

    class Status(models.TextChoices):
        ACTIVE = 'active', _('Active')
        GRADUATED = 'graduated', _('Graduated')
        WITHDRAWN = 'withdrawn', _('Withdrawn')
        SUSPENDED = 'suspended', _('Suspended')
        TRANSFERRED = 'transferred', _('Transferred')

    class ResidenceType(models.TextChoices):
        DAY = 'day', _('Day')
        BOARDING = 'boarding', _('Boarding')

    class BloodGroup(models.TextChoices):
        A_POS = 'A+', _('A+')
        A_NEG = 'A-', _('A-')
        B_POS = 'B+', _('B+')
        B_NEG = 'B-', _('B-')
        AB_POS = 'AB+', _('AB+')
        AB_NEG = 'AB-', _('AB-')
        O_POS = 'O+', _('O+')
        O_NEG = 'O-', _('O-')

    # Personal Information
    first_name = models.CharField(max_length=100)
    middle_name = models.CharField(max_length=100, blank=True)
    last_name = models.CharField(max_length=100)
    # Optional: schools moving in often don't have it; the office adds it later
    date_of_birth = models.DateField(null=True, blank=True)
    gender = models.CharField(max_length=1, choices=Gender.choices)
    photo = models.ImageField(upload_to='students/photos/', blank=True, null=True)

    # Contact Information
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=20, blank=True, help_text="Student's phone (if any)")

    # Health & Identification
    blood_group = models.CharField(
        max_length=3, choices=BloodGroup.choices, blank=True
    )
    health_conditions = models.TextField(
        blank=True,
        help_text="Allergies, medical conditions, medications, etc."
    )
    ghana_card_number = models.CharField(
        _("Ghana Card number"), max_length=20, blank=True
    )
    nhis_number = models.CharField(
        _("NHIS card number"), max_length=20, blank=True
    )

    # Languages
    mother_tongue = models.CharField(max_length=50, blank=True)
    other_languages = models.CharField(
        max_length=255, blank=True,
        help_text="Other languages spoken (comma-separated)"
    )

    # Siblings already enrolled - symmetrical, so linking A to B also links B to A
    siblings = models.ManyToManyField(
        'self', blank=True,
        help_text="Other enrolled students who are this student's siblings"
    )

    # Guardians (Many-to-Many through StudentGuardian)
    guardians = models.ManyToManyField(
        Guardian,
        through='StudentGuardian',
        related_name='wards',
        blank=True
    )

    # Admission Details
    admission_number = models.CharField(
        max_length=50,
        unique=True,
        help_text="Unique student ID/admission number"
    )
    admission_date = models.DateField()

    # Enrollment
    current_class = models.ForeignKey(
        'academics.Class',
        on_delete=models.PROTECT,
        related_name='students',
        null=True,
        blank=True
    )

    # House
    house = models.ForeignKey(
        House,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='students',
        help_text="School house the student belongs to"
    )

    # Residence Type (Day/Boarding) - primarily for SHS
    residence_type = models.CharField(
        max_length=10,
        choices=ResidenceType.choices,
        blank=True,
        default='',
        help_text="Day or Boarding student"
    )

    # Status
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE
    )

    # Optional User Account
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='student_profile'
    )

    # Metadata
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['last_name', 'first_name']
        verbose_name = "Student"
        verbose_name_plural = "Students"
        indexes = [
            # Frequently filtered by status (active, graduated, etc.)
            models.Index(fields=['status']),
            # Frequently joined/filtered by current_class
            models.Index(fields=['current_class']),
            # Common filter: active students in a class
            models.Index(fields=['current_class', 'status']),
            # Admission number lookups
            models.Index(fields=['admission_number']),
        ]

    def __str__(self):
        return f"{self.full_name} ({self.admission_number})"

    @property
    def full_name(self):
        """Return full name of student."""
        parts = [self.first_name, self.middle_name, self.last_name]
        return " ".join(filter(None, parts))

    @property
    def age(self):
        """Student's age in whole years, or None when their date of birth isn't known."""
        from datetime import date
        if not self.date_of_birth:
            return None
        today = date.today()
        return today.year - self.date_of_birth.year - (
            (today.month, today.day) < (self.date_of_birth.month, self.date_of_birth.day)
        )

    @property
    def age_display(self):
        """Age for people to read: "8 months", "1 year 2 months", "12 years"."""
        from datetime import date
        return format_age(self.date_of_birth, date.today())

    def get_primary_guardian(self):
        """Return the primary guardian for this student. Caches result to avoid repeated queries."""
        # Use cached value if available (set by prefetch or previous call)
        if hasattr(self, '_cached_primary_guardian'):
            return self._cached_primary_guardian

        # Use Prefetch to_attr if available
        if hasattr(self, 'primary_guardian_list'):
            sg = self.primary_guardian_list[0] if self.primary_guardian_list else None
            self._cached_primary_guardian = sg.guardian if sg else None
            return self._cached_primary_guardian

        sg = self.student_guardians.filter(is_primary=True).select_related('guardian').first()
        self._cached_primary_guardian = sg.guardian if sg else None
        return self._cached_primary_guardian

    @property
    def guardian_name(self):
        """Backward compatible property for primary guardian's name."""
        guardian = self.get_primary_guardian()
        return guardian.full_name if guardian else None

    @property
    def guardian_phone(self):
        """Backward compatible property for primary guardian's phone."""
        guardian = self.get_primary_guardian()
        return guardian.phone_number if guardian else None

    @property
    def guardian_email(self):
        """Backward compatible property for primary guardian's email."""
        guardian = self.get_primary_guardian()
        return guardian.email if guardian else None

    def get_guardians_with_relationships(self):
        """Return all guardians with their relationship info."""
        return self.student_guardians.select_related('guardian').all()

    def add_guardian(self, guardian, relationship, is_primary=False, is_emergency_contact=True):
        """Add a guardian to this student."""
        sg, created = StudentGuardian.objects.get_or_create(
            student=self,
            guardian=guardian,
            defaults={
                'relationship': relationship,
                'is_primary': is_primary,
                'is_emergency_contact': is_emergency_contact
            }
        )
        if not created:
            # Update existing relationship
            sg.relationship = relationship
            sg.is_primary = is_primary
            sg.is_emergency_contact = is_emergency_contact
            sg.save()
        return sg

    def remove_guardian(self, guardian):
        """Remove a guardian from this student."""
        return self.student_guardians.filter(guardian=guardian).delete()

    def save(self, *args, **kwargs):
        """Override save to resize and validate photo if uploaded."""
        PHOTO_MAX_SIZE = (150, 150)
        ALLOWED_IMAGE_TYPES = {'image/jpeg', 'image/png', 'image/gif', 'image/webp'}
        MAX_PHOTO_SIZE = 5 * 1024 * 1024  # 5MB

        # Validate and resize photo if it's a new upload
        if self.photo and hasattr(self.photo, 'file'):
            # Validate file size
            if hasattr(self.photo, 'size') and self.photo.size > MAX_PHOTO_SIZE:
                logger.warning("Student photo rejected: size exceeds limit")
                raise ValidationError("Photo size must be less than 5MB")

            # Validate content type if available
            content_type = getattr(self.photo, 'content_type', None)
            if content_type and content_type not in ALLOWED_IMAGE_TYPES:
                logger.warning(f"Student photo rejected: invalid type {content_type}")
                raise ValidationError("Invalid image type. Allowed: JPEG, PNG, GIF, WebP")

            try:
                img = Image.open(self.photo)

                # Validate it's actually an image
                if img.format and img.format.upper() not in ('JPEG', 'PNG', 'GIF', 'WEBP', 'JPG'):
                    raise ValidationError("Unsupported image format")

                # Convert to RGB if necessary (for PNG with transparency)
                if img.mode in ('RGBA', 'P'):
                    img = img.convert('RGB')

                # Resize using thumbnail to maintain aspect ratio
                img.thumbnail(PHOTO_MAX_SIZE, Image.Resampling.LANCZOS)

                # Save to buffer as WebP (better compression)
                buffer = BytesIO()
                img.save(buffer, format='WEBP', quality=80, optimize=True)
                buffer.seek(0)

                # Generate filename with .webp extension
                filename = self.photo.name.rsplit('.', 1)[0] + '.webp'
                if '/' in filename:
                    filename = filename.rsplit('/', 1)[-1]

                # Replace the photo with resized version
                self.photo.save(filename, ContentFile(buffer.read()), save=False)
            except UnidentifiedImageError:
                logger.warning("Could not process student photo: unidentified format")
                raise ValidationError("Invalid image file. Please upload a valid image.")
            except (IOError, OSError) as e:
                logger.warning(f"Student photo processing failed: {e}")
                raise ValidationError(f"Failed to process photo: {e}")

        super().save(*args, **kwargs)


class Enrollment(models.Model):
    """
    Tracks a student's enrollment in a class for a specific academic year.
    This provides historical record of student progression through classes.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Status(models.TextChoices):
        ACTIVE = 'active', _('Active')
        PROMOTED = 'promoted', _('Promoted')
        REPEATED = 'repeated', _('Repeated')
        WITHDRAWN = 'withdrawn', _('Withdrawn')
        TRANSFERRED = 'transferred', _('Transferred')
        GRADUATED = 'graduated', _('Graduated')

    class EntryType(models.TextChoices):
        """How the student came to be in this class (a fixed list on purpose)."""
        NEW_ADMISSION = 'new_admission', _('New admission')
        PROMOTED = 'promoted', _('Promoted')
        REPEATED = 'repeated', _('Repeated')
        CLASS_TRANSFER = 'class_transfer', _('Class transfer')
        READMITTED = 'readmitted', _('Re-admitted')
        TRANSFERRED_IN = 'transferred_in', _('Transferred in')

    class ExitType(models.TextChoices):
        """How the student left this class. Null while the record is open."""
        PROMOTED = 'promoted', _('Promoted')
        REPEATED = 'repeated', _('Repeated')
        GRADUATED = 'graduated', _('Graduated')
        CLASS_TRANSFER = 'class_transfer', _('Class transfer')
        TRANSFERRED_OUT = 'transferred_out', _('Transferred out')
        WITHDRAWN = 'withdrawn', _('Withdrawn')
        DROPPED_OUT = 'dropped_out', _('Dropped out')

    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name='enrollments'
    )
    academic_year = models.ForeignKey(
        'core.AcademicYear',
        on_delete=models.PROTECT,
        related_name='enrollments'
    )
    class_assigned = models.ForeignKey(
        'academics.Class',
        on_delete=models.PROTECT,
        related_name='enrollments'
    )
    enrolled_on = models.DateField(auto_now_add=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE
    )
    remarks = models.TextField(blank=True, help_text="Notes about this enrollment")

    # Historical snapshot — captures the class name at enrollment time
    class_name = models.CharField(
        max_length=20, blank=True,
        help_text="Snapshot of class name at time of enrollment"
    )

    # Track promotion source
    promoted_from = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='promoted_to',
        help_text="The enrollment this student was promoted from"
    )

    # Dated record: in the class from entry_date up to, not including,
    # exit_date (null = still open). Nullable only until every school's
    # records are backfilled (release A); release B makes them required and
    # adds the no-overlap constraint. See docs/plans/enrollment-dates.md.
    entry_date = models.DateField(null=True, blank=True)
    exit_date = models.DateField(
        null=True, blank=True,
        help_text="First day no longer in the class; empty while still in it",
    )
    entry_type = models.CharField(max_length=20, choices=EntryType.choices, null=True, blank=True)
    exit_type = models.CharField(max_length=20, choices=ExitType.choices, null=True, blank=True)
    exit_reason = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-academic_year__start_date', 'student__last_name']
        unique_together = ['student', 'academic_year']
        verbose_name = "Enrollment"
        verbose_name_plural = "Enrollments"
        indexes = [
            # Frequently filtered by academic year
            models.Index(fields=['academic_year']),
            # Frequently filtered by status
            models.Index(fields=['status']),
            # Common query: active enrollments for a year
            models.Index(fields=['academic_year', 'status']),
            # Lookup enrollments by class
            models.Index(fields=['class_assigned']),
            # Enrollment history lookups by student
            models.Index(fields=['student']),
        ]

    # Release A keeps the old ``status`` column and the new dated fields in
    # step, whichever one the calling code set (release B drops ``status``).
    STATUS_FOR_EXIT = {
        ExitType.PROMOTED: Status.PROMOTED,
        ExitType.REPEATED: Status.REPEATED,
        ExitType.GRADUATED: Status.GRADUATED,
        ExitType.TRANSFERRED_OUT: Status.TRANSFERRED,
        ExitType.WITHDRAWN: Status.WITHDRAWN,
        ExitType.DROPPED_OUT: Status.WITHDRAWN,
        # CLASS_TRANSFER needs two records in one year: release B only.
    }
    EXIT_FOR_STATUS = {
        Status.PROMOTED: ExitType.PROMOTED,
        Status.REPEATED: ExitType.REPEATED,
        Status.GRADUATED: ExitType.GRADUATED,
        Status.TRANSFERRED: ExitType.TRANSFERRED_OUT,
        Status.WITHDRAWN: ExitType.WITHDRAWN,
    }
    _DATED_FIELDS = ('status', 'entry_date', 'entry_type', 'exit_date', 'exit_type')

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        instance._loaded_status = instance.__dict__.get('status')
        instance._loaded_exit_type = instance.__dict__.get('exit_type')
        return instance

    def _fill_dated_fields(self):
        """Fill whichever of ``status`` and the dated fields the caller left stale."""
        year = self.academic_year
        if self.entry_type is None:
            if self.promoted_from_id:
                repeated = self.promoted_from.status == self.Status.REPEATED
                self.entry_type = self.EntryType.REPEATED if repeated else self.EntryType.PROMOTED
            else:
                self.entry_type = self.EntryType.NEW_ADMISSION
        if self.entry_date is None:
            if self.promoted_from_id:
                self.entry_date = year.start_date
            else:
                self.entry_date = min(max(timezone.localdate(), year.start_date), year.end_date)

        loaded_status = getattr(self, '_loaded_status', None)
        loaded_exit = getattr(self, '_loaded_exit_type', None)
        status_changed = loaded_status is not None and self.status != loaded_status
        exit_changed = self.exit_type != loaded_exit

        if status_changed or (loaded_status is None and self.exit_type is None):
            # Old-style code set ``status``: derive the exit from it.
            if self.status == self.Status.ACTIVE:
                self.exit_type = None
                self.exit_date = None
            else:
                self.exit_type = self.EXIT_FOR_STATUS[self.status]
                if self.exit_date is None:
                    self.exit_date = year.end_date + timedelta(days=1)
        elif exit_changed or loaded_status is None:
            # New-style code set the exit: derive ``status`` from it.
            if self.exit_type is None:
                self.status = self.Status.ACTIVE
                self.exit_date = None
            else:
                self.status = self.STATUS_FOR_EXIT[self.exit_type]

        if self.exit_date is not None and self.exit_date <= self.entry_date:
            self.exit_date = self.entry_date + timedelta(days=1)

    def save(self, *args, **kwargs):
        if not self.class_name and self.class_assigned_id:
            self.class_name = self.class_assigned.name
        self._fill_dated_fields()
        update_fields = kwargs.get('update_fields')
        if update_fields is not None:
            kwargs['update_fields'] = set(update_fields) | set(self._DATED_FIELDS)
        super().save(*args, **kwargs)
        self._loaded_status = self.status
        self._loaded_exit_type = self.exit_type

    @property
    def is_open(self):
        return self.exit_type is None

    def __str__(self):
        return f"{self.student.full_name} - {self.class_assigned.name} ({self.academic_year})"

    @classmethod
    def joining_year(cls, class_obj, current_year):
        """
        The academic year a student newly placed in ``class_obj`` belongs to.

        Normally the current year. But once promotion has started for the
        class - students promoted or repeated into it for next year, or its
        own students already promoted out - the class holds next year's group,
        and a newcomer (e.g. admitted over the holidays) joins that year.
        Recording them in the current year instead would have them promoted
        a level they never sat, or hold up the switch to the new year.
        """
        from core.models import AcademicYear

        next_year = AcademicYear.objects.filter(
            start_date__gt=current_year.end_date,
        ).order_by('start_date').first()
        if next_year is None:
            return current_year
        in_class = cls.objects.filter(class_assigned=class_obj)
        started = (
            in_class.filter(academic_year=next_year).exists()
            or in_class.filter(
                academic_year=current_year,
                status__in=(cls.Status.PROMOTED, cls.Status.REPEATED, cls.Status.GRADUATED),
            ).exists()
        )
        return next_year if started else current_year

    @classmethod
    def sync_with_current_class(cls, student):
        """
        Keep the student's live enrollment in the class they're actually in.

        Promotion, report cards' history and the year switch all work from
        enrollments, while class pages move students by ``current_class``;
        a change of class (B2-A -> B2-B) must move the live enrollment too.
        The live enrollment is the student's active one for the current
        year, or for next year once they've been promoted or repeated.
        Removing a student from a class (no current_class) leaves their
        enrollment as it is: promotion then flags them as having no class,
        and class lists (students.rosters) leave them out.
        A student with no record yet gets one for the year the class is on
        (see ``joining_year``).

        Returns (enrollment, created); (None, False) when there's nothing to
        sync (no current year or class, or this year already closed out).
        """
        from core.models import AcademicYear

        current_year = AcademicYear.get_current()
        new_class = student.current_class
        if current_year is None or new_class is None:
            return None, False

        live = cls.objects.filter(
            student=student,
            status=cls.Status.ACTIVE,
            academic_year__start_date__gte=current_year.start_date,
        ).order_by('-academic_year__start_date').first()

        if live is None:
            if cls.objects.filter(student=student, academic_year=current_year).exists():
                return None, False  # this year is closed out (promoted, graduated...)
            from students.enrollment import default_entry_date

            returning = cls.objects.filter(student=student).exists()
            year, entry_date = default_entry_date(
                new_class, current_year, admitted=None if returning else student.admission_date,
            )
            if year != current_year and cls.objects.filter(student=student, academic_year=year).exists():
                return None, False
            return cls.objects.create(
                student=student, academic_year=year, class_assigned=new_class,
                class_name=new_class.name, entry_date=entry_date,
                entry_type=cls.EntryType.READMITTED if returning else cls.EntryType.NEW_ADMISSION,
            ), True

        if live.class_assigned_id != new_class.pk:
            live.class_assigned = new_class
            live.class_name = new_class.name
            live.save(update_fields=['class_assigned', 'class_name', 'updated_at'])
        return live, False


# Students still at the school: they take part in promotion. Suspension is
# temporary, so suspended students move up (or repeat) with their class.
IN_SCHOOL_STATUSES = (Student.Status.ACTIVE, Student.Status.SUSPENDED)


def unfinished_enrollments(academic_year):
    """
    Enrollments in ``academic_year`` still waiting to be promoted, repeated
    or graduated, for students still at the school. The year can't be left
    while any remain, or those students would be stranded in it.
    """
    return Enrollment.objects.filter(
        academic_year=academic_year,
        status=Enrollment.Status.ACTIVE,
        student__status__in=IN_SCHOOL_STATUSES,
    )


class GuardianInvitation(models.Model):
    """
    Secure invitation tokens for guardian portal account creation.
    Guardians receive an email with a link to set their own password.
    """

    class Status(models.TextChoices):
        PENDING = 'pending', _('Pending')
        ACCEPTED = 'accepted', _('Accepted')
        EXPIRED = 'expired', _('Expired')
        CANCELLED = 'cancelled', _('Cancelled')

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    guardian = models.ForeignKey(
        Guardian,
        on_delete=models.CASCADE,
        related_name='invitations'
    )
    token = models.CharField(
        max_length=64,
        unique=True,
        help_text="Secure token for invitation link"
    )
    email = models.EmailField(help_text="Email address invitation was sent to")
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.PENDING
    )
    expires_at = models.DateTimeField(help_text="When this invitation expires")

    # Tracking
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='sent_guardian_invitations'
    )
    accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            # Note: 'token' index is implicit from unique=True, db_index=True
            models.Index(fields=['status'], name='guardian_inv_status_idx'),
            models.Index(fields=['guardian'], name='guardian_inv_guardian_idx'),
            models.Index(fields=['guardian', 'status'], name='guardian_inv_gdn_status_idx'),
            models.Index(fields=['email'], name='guardian_inv_email_idx'),
        ]

    def __str__(self):
        return f"Invitation for {self.guardian.full_name} ({self.status})"

    def save(self, *args, **kwargs):
        if not self.token:
            self.token = self.generate_token()
        if not self.expires_at:
            self.expires_at = timezone.now() + timedelta(hours=INVITATION_EXPIRY_HOURS)
        super().save(*args, **kwargs)

    @staticmethod
    def generate_token():
        """Generate a cryptographically secure token."""
        return secrets.token_urlsafe(48)

    @property
    def is_valid(self):
        """Check if invitation is still valid (pending and not expired)."""
        return (
            self.status == self.Status.PENDING and
            self.expires_at > timezone.now()
        )

    @property
    def is_expired(self):
        """Check if invitation has expired."""
        return self.expires_at <= timezone.now()

    def mark_accepted(self):
        """Mark invitation as accepted."""
        self.status = self.Status.ACCEPTED
        self.accepted_at = timezone.now()
        self.save(update_fields=['status', 'accepted_at'])

    def mark_expired(self):
        """Mark invitation as expired."""
        self.status = self.Status.EXPIRED
        self.save(update_fields=['status'])

    def cancel(self):
        """Cancel this invitation."""
        self.status = self.Status.CANCELLED
        self.save(update_fields=['status'])

    @classmethod
    def create_for_guardian(cls, guardian, email, created_by=None, expires_hours=INVITATION_EXPIRY_HOURS):
        """
        Create a new invitation for a guardian.
        Cancels any existing pending invitations.
        """
        # Cancel existing pending invitations
        cls.objects.filter(
            guardian=guardian,
            status=cls.Status.PENDING
        ).update(status=cls.Status.CANCELLED)

        # Create new invitation
        return cls.objects.create(
            guardian=guardian,
            email=email,
            created_by=created_by,
            expires_at=timezone.now() + timedelta(hours=expires_hours)
        )

    @classmethod
    def get_by_token(cls, token):
        """Get a valid invitation by token, or None if not found/invalid."""
        try:
            invitation = cls.objects.select_related('guardian').get(token=token)
            # Auto-expire if past expiry date
            if invitation.status == cls.Status.PENDING and invitation.is_expired:
                invitation.mark_expired()
                return None
            return invitation if invitation.is_valid else None
        except cls.DoesNotExist:
            return None


class HouseMaster(models.Model):
    """
    Assigns a teacher as housemaster for a house in a specific academic year.
    One teacher can be marked as Senior Housemaster (Discipline Master) per year.
    """
    teacher = models.ForeignKey(
        'teachers.Teacher',
        on_delete=models.CASCADE,
        related_name='housemaster_assignments'
    )
    house = models.ForeignKey(
        House,
        on_delete=models.CASCADE,
        related_name='housemaster_assignments'
    )
    academic_year = models.ForeignKey(
        'core.AcademicYear',
        on_delete=models.CASCADE,
        related_name='housemaster_assignments'
    )
    is_senior = models.BooleanField(
        default=False,
        help_text="Senior Housemaster (Discipline Master) - approves external exeats"
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-academic_year__start_date', 'house__name']
        unique_together = ['house', 'academic_year', 'teacher']  # One assignment per teacher per house per year
        verbose_name = "House Master"
        verbose_name_plural = "House Masters"

    def __str__(self):
        senior = " (Senior)" if self.is_senior else ""
        return f"{self.teacher.full_name} - {self.house.name}{senior} ({self.academic_year})"

    @classmethod
    def get_for_house(cls, house, academic_year=None):
        """Get housemaster assignments for a specific house. Returns queryset."""
        from core.models import AcademicYear
        if not academic_year:
            academic_year = AcademicYear.get_current()
        if not academic_year:
            return cls.objects.none()
        return cls.objects.filter(
            house=house,
            academic_year=academic_year,
            is_active=True
        ).select_related('teacher')


class Exeat(models.Model):
    """
    Tracks student exeat (permission to leave campus) requests.
    Internal exeats are approved by housemaster.
    External exeats require housemaster recommendation + senior housemaster approval.
    """
    class ExeatType(models.TextChoices):
        INTERNAL = 'internal', _('Internal (Within town, same day return)')
        EXTERNAL = 'external', _('External (Outside school location)')

    class Status(models.TextChoices):
        PENDING = 'pending', _('Pending')
        RECOMMENDED = 'recommended', _('Recommended')  # For external - awaiting senior approval
        APPROVED = 'approved', _('Approved')
        REJECTED = 'rejected', _('Rejected')
        ACTIVE = 'active', _('Active (Student out)')
        COMPLETED = 'completed', _('Completed (Returned)')
        OVERDUE = 'overdue', _('Overdue')
        CANCELLED = 'cancelled', _('Cancelled')

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name='exeats'
    )
    exeat_type = models.CharField(
        max_length=10,
        choices=ExeatType.choices,
        default=ExeatType.INTERNAL
    )
    reason = models.TextField(help_text="Reason for the exeat request")
    destination = models.CharField(max_length=255, help_text="Where the student is going")

    # Departure details
    departure_date = models.DateField()
    departure_time = models.TimeField()
    expected_return_date = models.DateField()
    expected_return_time = models.TimeField()

    # Actual departure/return (filled when student departs/returns)
    actual_departure = models.DateTimeField(null=True, blank=True)
    actual_return = models.DateTimeField(null=True, blank=True)

    # Contact information (for emergency)
    contact_phone = models.CharField(max_length=20, blank=True, help_text="Emergency contact phone")
    contact_person = models.CharField(max_length=100, blank=True, help_text="Emergency contact person name")

    # Status tracking
    status = models.CharField(
        max_length=15,
        choices=Status.choices,
        default=Status.PENDING
    )

    # Request tracking
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='exeat_requests'
    )
    housemaster = models.ForeignKey(
        'teachers.Teacher',
        on_delete=models.SET_NULL,
        null=True,
        related_name='exeats_as_housemaster',
        help_text="The student's housemaster handling this request"
    )

    # Recommendation (for external exeats)
    recommended_by = models.ForeignKey(
        'teachers.Teacher',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='exeats_recommended',
        help_text="Housemaster who recommended (external exeats)"
    )
    recommended_at = models.DateTimeField(null=True, blank=True)

    # Approval
    approved_by = models.ForeignKey(
        'teachers.Teacher',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='exeats_approved'
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True)
    rejected_by = models.ForeignKey(
        'teachers.Teacher',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='exeats_rejected'
    )
    rejected_at = models.DateTimeField(null=True, blank=True)

    # Notifications
    guardian_notified_approval = models.BooleanField(default=False)
    guardian_notified_return = models.BooleanField(default=False)
    guardian_notified_overdue = models.BooleanField(default=False)

    # SMS audit trail - links to actual SMS messages for tracking delivery
    approval_sms = models.ForeignKey(
        'communications.SMSMessage',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='exeat_approvals',
        help_text="SMS sent when exeat was approved"
    )
    return_sms = models.ForeignKey(
        'communications.SMSMessage',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='exeat_returns',
        help_text="SMS sent when student returned"
    )

    notes = models.TextField(blank=True, help_text="Additional notes")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Exeat"
        verbose_name_plural = "Exeats"
        indexes = [
            models.Index(fields=['status']),
            models.Index(fields=['student', 'status']),
            models.Index(fields=['exeat_type', 'status']),
            models.Index(fields=['departure_date']),
        ]

    def __str__(self):
        return f"{self.student.full_name} - {self.get_exeat_type_display()} ({self.status})"

    @property
    def is_overdue(self):
        """Check if the exeat is overdue (already marked or past expected return)."""
        if self.status == self.Status.OVERDUE:
            return True
        if self.status not in [self.Status.ACTIVE, self.Status.APPROVED]:
            return False
        from datetime import datetime
        expected = timezone.make_aware(datetime.combine(self.expected_return_date, self.expected_return_time))
        return timezone.now() > expected

    def mark_departed(self):
        """Mark student as departed. Uses atomic update to prevent race conditions."""
        updated = Exeat.objects.filter(
            pk=self.pk, status=self.Status.APPROVED
        ).update(
            actual_departure=timezone.now(),
            status=self.Status.ACTIVE,
        )
        if updated:
            self.refresh_from_db()
            return True
        return False

    def mark_returned(self):
        """Mark student as returned. Uses atomic update to prevent race conditions."""
        updated = Exeat.objects.filter(
            pk=self.pk, status__in=[self.Status.ACTIVE, self.Status.OVERDUE]
        ).update(
            actual_return=timezone.now(),
            status=self.Status.COMPLETED,
        )
        if updated:
            self.refresh_from_db()
            return True
        return False

    def mark_overdue(self):
        """Mark exeat as overdue. Uses atomic update to prevent race conditions."""
        updated = Exeat.objects.filter(
            pk=self.pk, status__in=[self.Status.ACTIVE, self.Status.APPROVED]
        ).update(
            status=self.Status.OVERDUE,
            updated_at=timezone.now(),
        )
        if updated:
            self.refresh_from_db()
            return True
        return False

    def recommend(self, teacher):
        """Housemaster recommends external exeat for senior approval."""
        updated = Exeat.objects.filter(
            pk=self.pk, status=self.Status.PENDING
        ).update(
            recommended_by=teacher,
            recommended_at=timezone.now(),
            status=self.Status.RECOMMENDED,
        )
        if updated:
            self.refresh_from_db()
            return True
        return False

    def approve(self, teacher):
        """Approve the exeat. Uses atomic update to prevent race conditions."""
        valid_statuses = [self.Status.PENDING, self.Status.RECOMMENDED]
        updated = Exeat.objects.filter(
            pk=self.pk, status__in=valid_statuses
        ).update(
            approved_by=teacher,
            approved_at=timezone.now(),
            status=self.Status.APPROVED,
        )
        if updated:
            self.refresh_from_db()
            return True
        return False

    def cancel(self):
        """Cancel the exeat. Only valid from pending, recommended, or approved status."""
        valid_statuses = [self.Status.PENDING, self.Status.RECOMMENDED, self.Status.APPROVED]
        updated = Exeat.objects.filter(
            pk=self.pk, status__in=valid_statuses
        ).update(status=self.Status.CANCELLED)
        if updated:
            self.refresh_from_db()
            return True
        return False

    def reject(self, teacher=None, reason=''):
        """Reject the exeat. Uses atomic update to prevent race conditions."""
        valid_statuses = [self.Status.PENDING, self.Status.RECOMMENDED, self.Status.OVERDUE]
        updated = Exeat.objects.filter(
            pk=self.pk, status__in=valid_statuses
        ).update(
            status=self.Status.REJECTED,
            rejection_reason=reason,
            rejected_by=teacher,
            rejected_at=timezone.now(),
        )
        if updated:
            self.refresh_from_db()
            return True
        return False
