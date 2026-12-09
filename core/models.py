import uuid
import secrets
import logging
from io import BytesIO
from django.conf import settings
from django.db import models, connection, transaction
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.utils.translation import gettext_lazy as _
from django.utils import timezone
from PIL import Image, UnidentifiedImageError
import math
from encrypted_model_fields.fields import EncryptedCharField
from .choices import Gender

logger = logging.getLogger(__name__)


# Maximum image dimensions
PHOTO_MAX_SIZE = (128, 128)  # For student/teacher profile photos
LOGO_MAX_SIZE = (128, 128)   # For school logos
FAVICON_MAX_SIZE = (64, 64)  # For favicons (typically smaller)

# Allowed image types for photo uploads
ALLOWED_IMAGE_TYPES = {'image/jpeg', 'image/png', 'image/gif', 'image/webp'}
MAX_PHOTO_SIZE = 5 * 1024 * 1024  # 5MB

class Person(models.Model):
    """
    Abstract Person model. 
    Removes 'title' so it doesn't force it upon Students.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    first_name = models.CharField(max_length=50)
    last_name = models.CharField(max_length=50)
    middle_name = models.CharField(max_length=50, blank=True, default='')
    
    gender = models.CharField(
        max_length=1, 
        choices=Gender.choices,
        default=Gender.MALE
    )
    date_of_birth = models.DateField()
    photo = models.ImageField(upload_to='photos/', blank=True, null=True)

    # Contact & IDs
    phone_number = models.CharField(max_length=17, blank=True)
    address = models.TextField(blank=True, default='')
    email = models.EmailField(blank=True, null=True)
    
    nationality = models.CharField(max_length=50, default='Ghanaian')

    class Meta:
        abstract = True

    def __str__(self):
        parts = [self.first_name, self.middle_name, self.last_name]
        return " ".join(filter(None, parts))

    def save(self, *args, **kwargs):
        from django.core.exceptions import ValidationError

        # Resize photo if it's a new upload (has file attribute)
        if self.photo and hasattr(self.photo, 'file'):
            # Validate file size
            if hasattr(self.photo, 'size') and self.photo.size > MAX_PHOTO_SIZE:
                logger.warning(f"Photo upload rejected: size {self.photo.size} exceeds limit")
                raise ValidationError(f"Photo size must be less than {MAX_PHOTO_SIZE // (1024*1024)}MB")

            # Validate content type if available
            content_type = getattr(self.photo, 'content_type', None)
            if content_type and content_type not in ALLOWED_IMAGE_TYPES:
                logger.warning(f"Photo upload rejected: invalid type {content_type}")
                raise ValidationError("Invalid image type. Allowed: JPEG, PNG, GIF, WebP")

            try:
                img = Image.open(self.photo)

                # Validate it's actually an image by checking format
                if img.format and img.format.upper() not in ('JPEG', 'PNG', 'GIF', 'WEBP', 'JPG'):
                    logger.warning(f"Photo rejected: unsupported format {img.format}")
                    raise ValidationError("Unsupported image format")

                # Convert to RGB if necessary (for PNG with transparency)
                if img.mode in ('RGBA', 'P'):
                    img = img.convert('RGB')

                # Resize using thumbnail to maintain aspect ratio
                img.thumbnail(PHOTO_MAX_SIZE, Image.Resampling.LANCZOS)

                # Save to buffer as WebP (better compression than JPEG)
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
                # Invalid image file - reject the upload
                logger.warning("Could not process uploaded image: unidentified format")
                raise ValidationError("Invalid image file. Please upload a valid image.")
            except (IOError, OSError) as e:
                # File I/O errors - log and continue with original
                logger.warning(f"Image processing failed: {e}")

        super().save(*args, **kwargs)


def hex_to_oklch_values(hex_color):
    """
    Convert hex color to OKLCH values string for CSS.
    Returns format: "L% C H" (e.g., "54% 0.2 260")
    """
    # Remove # if present
    hex_color = hex_color.lstrip('#')

    # Convert hex to RGB (0-1 range)
    r = int(hex_color[0:2], 16) / 255
    g = int(hex_color[2:4], 16) / 255
    b = int(hex_color[4:6], 16) / 255

    # Convert RGB to linear RGB
    def to_linear(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r_lin = to_linear(r)
    g_lin = to_linear(g)
    b_lin = to_linear(b)

    # Convert to XYZ (D65)
    x = 0.4124564 * r_lin + 0.3575761 * g_lin + 0.1804375 * b_lin
    y = 0.2126729 * r_lin + 0.7151522 * g_lin + 0.0721750 * b_lin
    z = 0.0193339 * r_lin + 0.1191920 * g_lin + 0.9503041 * b_lin

    # Convert XYZ to OKLab
    l_ = 0.8189330101 * x + 0.3618667424 * y - 0.1288597137 * z
    m_ = 0.0329845436 * x + 0.9293118715 * y + 0.0361456387 * z
    s_ = 0.0482003018 * x + 0.2643662691 * y + 0.6338517070 * z

    l_ = l_ ** (1/3) if l_ >= 0 else -((-l_) ** (1/3))
    m_ = m_ ** (1/3) if m_ >= 0 else -((-m_) ** (1/3))
    s_ = s_ ** (1/3) if s_ >= 0 else -((-s_) ** (1/3))

    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    b_val = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_

    # Convert OKLab to OKLCH
    C = math.sqrt(a * a + b_val * b_val)
    H = math.degrees(math.atan2(b_val, a))
    if H < 0:
        H += 360

    # Format for CSS: "L% C H"
    L_percent = round(L * 100)
    C_rounded = round(C, 3)
    H_rounded = round(H)

    return f"{L_percent}% {C_rounded} {H_rounded}"


class AcademicYear(models.Model):
    """
    Represents an academic year (e.g., 2024/2025).
    Each tenant has their own academic years.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(
        max_length=50,
        help_text="e.g., 2024/2025 Academic Year"
    )
    start_date = models.DateField()
    end_date = models.DateField()
    is_current = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Only one academic year can be current at a time"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-start_date']
        verbose_name = "Academic Year"
        verbose_name_plural = "Academic Years"

    def __str__(self):
        return self.name

    def clean(self):
        """Validate academic year data."""
        from django.core.exceptions import ValidationError

        if self.start_date and self.end_date:
            if self.start_date >= self.end_date:
                raise ValidationError({
                    'end_date': 'End date must be after start date.'
                })
            # Check for reasonable date range (max 2 years)
            from datetime import timedelta
            if (self.end_date - self.start_date) > timedelta(days=730):
                raise ValidationError({
                    'end_date': 'Academic year cannot span more than 2 years.'
                })

        if self.is_current:
            reason = self.unfinished_promotion_reason() or self._missing_terms_reason()
            if reason:
                raise ValidationError({'is_current': reason})

    def _missing_terms_reason(self):
        """
        A year being switched to needs terms, or the school would be left
        without a term to work in. (A brand-new school has no current term
        yet and adds its first year's terms right after.)
        """
        current_term = Term.objects.filter(is_current=True).first()
        if current_term is None or current_term.academic_year_id == self.pk:
            return ''
        if self._state.adding:
            # A year being created has no terms yet.
            return (
                f"Save {self.name or 'this year'} without \"Set as Current\", add its terms, "
                f"then set it as current."
            )
        if Term.objects.filter(academic_year=self).exists():
            return ''
        return f"Add the terms for {self} first, so the school has a term to work in."

    def _bring_current_term_along(self):
        """
        The current term always belongs to the current year: when this year
        becomes current, its term covering today does too. Otherwise its last
        term for a year that has ended (switching back to finish its
        promotions), or its first term for one that hasn't started.
        """
        current_term = Term.objects.filter(is_current=True).first()
        if current_term is None or current_term.academic_year_id == self.pk:
            return
        today = timezone.localdate()
        terms = Term.objects.filter(academic_year=self)
        term = terms.filter(start_date__lte=today, end_date__gte=today).first()
        if term is None:
            if terms.filter(end_date__gte=today).exists():
                term = terms.order_by('term_number').first()
            else:
                term = terms.order_by('-end_date').first()
        Term.objects.filter(pk=current_term.pk).update(is_current=False)
        if term is not None:
            Term.objects.filter(pk=term.pk).update(is_current=True)

    def unfinished_promotion_reason(self):
        """
        Why this year can't become current yet, or ''. Moving on to a later
        year while the current one still has students waiting to be promoted,
        repeated or graduated would strand them there: promotion only works
        on the current year. Switching back to an earlier year is allowed
        (that's how stranded students get promoted).
        """
        from django.db.models import Count

        from students.models import unfinished_enrollments

        current = AcademicYear.objects.filter(is_current=True).exclude(pk=self.pk).first()
        if current is None or not self.start_date or self.start_date <= current.start_date:
            return ''
        waiting = list(
            unfinished_enrollments(current)
            .values('class_assigned__name')
            .annotate(n=Count('pk'))
            .order_by('class_assigned__name')
        )
        if not waiting:
            return ''
        total = sum(row['n'] for row in waiting)
        classes = ', '.join(f"{row['class_assigned__name']}: {row['n']}" for row in waiting[:8])
        if len(waiting) > 8:
            classes += f', and {len(waiting) - 8} more classes'
        return (
            f"{current} still has {total} student{'s' if total != 1 else ''} waiting to be "
            f"promoted, repeated or graduated ({classes}). Finish them in Students → Promotion "
            f"first, or they'll be left behind in {current}."
        )

    def save(self, *args, **kwargs):
        self.full_clean()  # Run validation before saving
        with transaction.atomic():
            # Ensure only one academic year is current
            if self.is_current:
                AcademicYear.objects.filter(is_current=True).exclude(pk=self.pk).update(is_current=False)
            super().save(*args, **kwargs)
            if self.is_current:
                self._bring_current_term_along()
                from academics.teacher_history import carry_into_year
                carry_into_year(self)
        # Invalidate cache when academic year is saved
        cache_key = f'current_academic_year_{connection.schema_name}'
        cache.delete(cache_key)
        cache.delete(f'current_term_{connection.schema_name}')
        # Purge old score audit logs when switching to a new academic year
        if self.is_current:
            self._purge_old_audit_logs()

    def _purge_old_audit_logs(self):
        """
        Delete score audit logs older than two years. Past terms can be
        reopened for catch-up, so changes to them must stay traceable well
        after the year they belong to.
        """
        from datetime import timedelta
        try:
            from gradebook.models import ScoreAuditLog
            cutoff = timezone.now() - timedelta(days=730)
            deleted, _ = ScoreAuditLog.objects.filter(created_at__lt=cutoff).delete()
            if deleted:
                logger.info(f'Purged {deleted} old score audit log(s) for {connection.schema_name}')
        except Exception as e:
            logger.warning(f'Failed to purge audit logs: {e}')

    @classmethod
    def get_current(cls):
        """Get the current academic year with tenant-aware caching."""
        cache_key = f'current_academic_year_{connection.schema_name}'
        academic_year = cache.get(cache_key)
        if academic_year is None:
            academic_year = cls.objects.filter(is_current=True).first()
            if academic_year:
                cache.set(cache_key, academic_year, 60 * 60)  # Cache for 1 hour
        return academic_year


# Shared weekday choices (1=Monday .. 7=Sunday) for both the school-wide
# default (SchoolSettings.school_days) and a term-specific override
# (Term.school_days).
WEEKDAY_CHOICES = [
    (1, 'Mon'), (2, 'Tue'), (3, 'Wed'), (4, 'Thu'),
    (5, 'Fri'), (6, 'Sat'), (7, 'Sun'),
]


class Term(models.Model):
    """
    Represents a term/semester within an academic year.
    Generic model that works for both Terms (Primary) and Semesters (SHS).
    """
    PERIOD_NUMBER_CHOICES = [
        (1, 'First'),
        (2, 'Second'),
        (3, 'Third'),
        (4, 'Fourth'),
    ]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    academic_year = models.ForeignKey(
        AcademicYear,
        on_delete=models.CASCADE,
        related_name='terms'
    )
    name = models.CharField(
        max_length=50,
        help_text="e.g., First Term, Semester One"
    )
    term_number = models.PositiveSmallIntegerField(
        choices=PERIOD_NUMBER_CHOICES,
        default=1,
        verbose_name="Period Number"
    )
    start_date = models.DateField()
    end_date = models.DateField()
    is_current = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Only one term can be current at a time"
    )

    # Working days for this term specifically (comma-separated weekday
    # numbers, same format as SchoolSettings.school_days). Blank means
    # "inherit the school-wide default" - only set this to override the
    # default for a term with a different pattern (e.g. no Friday classes,
    # or an extra Saturday session).
    school_days = models.CharField(
        max_length=20,
        blank=True,
        default='',
        help_text="Override the school's default working days for this term only. Leave blank to use the school default."
    )

    head_teacher_message = models.TextField(
        blank=True,
        default='',
        help_text="Optional note shown on every report card for this term (e.g. reopening date, a closing remark)."
    )

    # Grade locking
    grades_locked = models.BooleanField(
        default=False,
        help_text="When locked, scores cannot be modified"
    )
    grades_locked_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When grades were locked"
    )
    grades_locked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='locked_terms',
        help_text="User who locked the grades"
    )

    # Catch-up: a past term is closed to teachers unless an admin opens it
    # until a date (inclusive), so a backlog of assessments can be entered
    # while the school carries on in the current term.
    catch_up_until = models.DateField(
        null=True,
        blank=True,
        help_text="Teachers may enter and change scores for this past term until this date."
    )
    catch_up_opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='catch_up_terms',
        help_text="Admin who opened this term for catch-up"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['academic_year', 'term_number']
        verbose_name = "Term"
        verbose_name_plural = "Terms"
        unique_together = ['academic_year', 'term_number']

    def __str__(self):
        return f"{self.name} - {self.academic_year.name}"

    @property
    def is_last_of_year(self):
        """
        The year's last term or semester - when promotion is decided -
        however many the school has (3 terms, 2 semesters...).
        """
        from django.db.models import Max

        last = Term.objects.filter(academic_year_id=self.academic_year_id).aggregate(n=Max('term_number'))['n']
        return last is not None and self.term_number >= last

    def clean(self):
        """Validate term data."""
        from django.core.exceptions import ValidationError

        if self.start_date and self.end_date:
            if self.start_date >= self.end_date:
                raise ValidationError({
                    'end_date': 'End date must be after start date.'
                })

        # Validate term dates are within academic year
        if self.academic_year and self.start_date and self.end_date:
            if self.start_date < self.academic_year.start_date:
                raise ValidationError({
                    'start_date': 'Term start date cannot be before academic year start.'
                })
            if self.end_date > self.academic_year.end_date:
                raise ValidationError({
                    'end_date': 'Term end date cannot be after academic year end.'
                })

        if self.school_days:
            try:
                days = {int(d.strip()) for d in self.school_days.split(',') if d.strip()}
            except ValueError:
                raise ValidationError({
                    'school_days': 'School days must be comma-separated weekday numbers (1-7).'
                })
            if not days or any(d < 1 or d > 7 for d in days):
                raise ValidationError({
                    'school_days': 'School days must be weekday numbers between 1 (Monday) and 7 (Sunday).'
                })

        # Checked only when a term is being made current, so a term that is
        # already current (even one left in another year by older data) can
        # still be saved - locking its grades, changing its dates.
        if self.is_current and not self._was_current():
            reason = self.other_year_reason()
            if reason:
                raise ValidationError({'is_current': reason})

    def _was_current(self):
        return (
            not self._state.adding
            and Term.objects.filter(pk=self.pk, is_current=True).exists()
        )

    @property
    def school_days_set(self):
        """
        Return this term's working days as a set of integers (1=Mon, 7=Sun),
        falling back to the school-wide SchoolSettings.school_days default
        when this term has no override of its own.
        """
        if self.school_days:
            try:
                return {int(d.strip()) for d in self.school_days.split(',') if d.strip()}
            except ValueError:
                pass
        return SchoolSettings.load().school_days_set

    def is_school_day(self, weekday_number):
        """Check if a weekday number (1=Mon, 7=Sun) is a working day for this term."""
        return weekday_number in self.school_days_set

    def other_year_reason(self):
        """Why this term can't be current, or '': it must be in the current year."""
        current_year = AcademicYear.objects.filter(is_current=True).first()
        if current_year is None or self.academic_year_id == current_year.pk:
            return ''
        return (
            f"{self.name} is in {self.academic_year}, but the current academic year is "
            f"{current_year}. To work on an earlier term's assessments, choose it on the "
            f"score sheet instead; to move the whole school, switch the academic year first."
        )

    def save(self, *args, **kwargs):
        self.full_clean()  # Run validation before saving
        with transaction.atomic():
            # Ensure only one term is current
            if self.is_current:
                Term.objects.filter(is_current=True).exclude(pk=self.pk).update(is_current=False)
            super().save(*args, **kwargs)
        # Invalidate cache when term is saved
        cache_key = f'current_term_{connection.schema_name}'
        cache.delete(cache_key)

    @classmethod
    def get_current(cls):
        """Get the current term with tenant-aware caching."""
        cache_key = f'current_term_{connection.schema_name}'
        term = cache.get(cache_key)
        if term is None:
            term = cls.objects.filter(is_current=True).select_related('academic_year').first()
            if term:
                cache.set(cache_key, term, 60 * 60)  # Cache for 1 hour
        return term

    def lock_grades(self, user):
        """Lock grades for this term."""
        from django.utils import timezone
        self.grades_locked = True
        self.grades_locked_at = timezone.now()
        self.grades_locked_by = user
        self.save(update_fields=['grades_locked', 'grades_locked_at', 'grades_locked_by'])

    def unlock_grades(self):
        """Unlock grades for this term."""
        self.grades_locked = False
        self.grades_locked_at = None
        self.grades_locked_by = None
        self.save(update_fields=['grades_locked', 'grades_locked_at', 'grades_locked_by'])


class SchoolSettings(models.Model):
    """
    Stores operational configuration specific to this School (Tenant).
    Branding fields (logo, favicon, colors, motto) are now on the School model
    in the public schema for immediate display on login.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    PERIOD_TYPE_CHOICES = [
        ('term', 'Terms (Basic)'),
        ('semester', 'Semesters (SHS)'),
    ]

    # Academic Settings
    academic_period_type = models.CharField(
        max_length=10,
        choices=PERIOD_TYPE_CHOICES,
        default='term',
        help_text="Terms for Basic, Semesters for SHS"
    )

    # SMS Configuration
    SMS_BACKEND_CHOICES = [
        ('console', 'Console (Development)'),
        ('arkesel', 'Arkesel'),
        ('hubtel', 'Hubtel'),
        ('africastalking', "Africa's Talking"),
    ]
    sms_backend = models.CharField(
        max_length=20,
        choices=SMS_BACKEND_CHOICES,
        default='console',
        help_text="SMS provider to use for sending messages"
    )
    sms_api_key = models.CharField(
        max_length=255,
        blank=True,
        help_text="Arkesel API key (get from https://sms.arkesel.com/user/sms-api/info)"
    )
    sms_sender_id = models.CharField(
        max_length=11,
        blank=True,
        help_text="Sender ID shown on SMS (max 11 characters)"
    )
    sms_enabled = models.BooleanField(
        default=False,
        help_text="Enable SMS messaging for this school"
    )
    sms_webhook_secret = models.CharField(
        max_length=64,
        blank=True,
        default='',
        help_text="Secret token for SMS delivery webhook verification"
    )

    # Email Configuration
    EMAIL_BACKEND_CHOICES = [
        ('console', 'Console (Development)'),
        ('smtp', 'SMTP'),
    ]
    email_backend = models.CharField(
        max_length=20,
        choices=EMAIL_BACKEND_CHOICES,
        default='console',
        help_text="Email provider to use"
    )
    email_enabled = models.BooleanField(
        default=False,
        help_text="Enable custom email settings for this school"
    )

    # SMTP Settings
    email_host = models.CharField(
        max_length=255,
        blank=True,
        help_text="SMTP server hostname (e.g., smtp.gmail.com)"
    )
    email_port = models.PositiveIntegerField(
        default=587,
        help_text="SMTP port (587 for TLS, 465 for SSL)"
    )
    email_use_tls = models.BooleanField(
        default=True,
        help_text="Use TLS encryption"
    )
    email_use_ssl = models.BooleanField(
        default=False,
        help_text="Use SSL encryption (mutually exclusive with TLS)"
    )
    email_host_user = models.CharField(
        max_length=255,
        blank=True,
        help_text="SMTP username/email"
    )
    email_host_password = EncryptedCharField(
        max_length=500,
        blank=True,
        help_text="SMTP password (encrypted)"
    )

    # From address
    email_from_address = models.EmailField(
        blank=True,
        help_text="Default 'From' email address"
    )
    email_from_name = models.CharField(
        max_length=100,
        blank=True,
        help_text="Display name for 'From' address"
    )

    # School working days (comma-separated weekday numbers: 1=Mon, 2=Tue, ..., 7=Sun)
    school_days = models.CharField(
        max_length=20,
        default='1,2,3,4,5',
        help_text="Working days as comma-separated weekday numbers (1=Monday, 5=Friday, 6=Saturday)"
    )

    # Attendance backdating
    allow_past_term_attendance = models.BooleanField(
        default=False,
        help_text=(
            "Allow teachers and admins to mark or edit attendance for dates "
            "before the current term started (e.g. a past semester), as long "
            "as the date falls within a previously defined term."
        )
    )

    # Setup wizard tracking
    setup_completed = models.BooleanField(
        default=False,
        help_text="Whether the initial setup wizard has been completed"
    )
    setup_completed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When setup was completed"
    )

    # Report Card Configuration
    rc_show_student_photo = models.BooleanField(default=True, help_text="Show student photo on report card")
    rc_show_class_teacher = models.BooleanField(default=True, help_text="Show class teacher name on report card")
    rc_show_position = models.BooleanField(default=True, help_text="Show student position/ranking")
    rc_show_aggregate = models.BooleanField(default=True, help_text="Show aggregate score (SHS)")
    rc_show_attendance = models.BooleanField(default=True, help_text="Show attendance record section")
    rc_show_conduct = models.BooleanField(default=True, help_text="Show conduct & behavior section")
    rc_show_promotion = models.BooleanField(default=True, help_text="Show promotion status")
    rc_show_grading_key = models.BooleanField(default=True, help_text="Show grading scale key in footer")
    rc_show_qr_code = models.BooleanField(default=True, help_text="Show QR verification code")
    RC_SCORE_LAYOUTS = [
        ('class_exam', 'Class Score + Exam'),
        ('per_category', 'A column per category'),
    ]
    rc_score_layout = models.CharField(
        max_length=20, choices=RC_SCORE_LAYOUTS, default='class_exam',
        help_text="Marks on report cards and results pages: formative categories added up as "
                  "Class Score and summative as Exam, or a column for each category",
    )
    rc_title = models.CharField(max_length=100, default="Terminal Report Card", help_text="Custom report card title")
    rc_display_name = models.CharField(max_length=200, blank=True, default="", help_text="Custom school name for report card. Use | to split into two lines.")

    # SMS Templates
    absence_sms_template = models.TextField(
        blank=True,
        default="Dear Parent, {student_name} has been absent from {school_name} for {days} consecutive day(s) ({dates}). Please contact the school if your child is unwell. Thank you.",
        help_text="SMS template for absence alerts. Placeholders: {student_name}, {school_name}, {days}, {dates}"
    )

    # Grade Alerts
    grade_alert_enabled = models.BooleanField(default=False, help_text="Send SMS to parents when student average drops below threshold")
    grade_alert_threshold = models.DecimalField(max_digits=5, decimal_places=2, default=50, help_text="Average percentage below which parents are notified")
    grade_alert_sms_template = models.TextField(
        blank=True,
        default="Dear Parent, {student_name}'s current average in {class_name} is {average}% ({term}). Please encourage them to improve. - {school_name}",
        help_text="SMS for grade alerts. Placeholders: {student_name}, {class_name}, {average}, {term}, {school_name}, {position}"
    )

    # Auto-distribute reports on grade lock
    auto_distribute_on_lock = models.BooleanField(
        default=False,
        help_text="Automatically distribute reports via email when grades are locked"
    )
    scheduled_report_date = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Schedule automatic report distribution at this date/time"
    )

    def get_or_create_webhook_secret(self):
        """Generate and persist a webhook secret if one doesn't exist."""
        if not self.sms_webhook_secret:
            import secrets
            self.sms_webhook_secret = secrets.token_urlsafe(32)
            self.save(update_fields=['sms_webhook_secret'])
        return self.sms_webhook_secret

    @property
    def platform_email_sender(self):
        """How this school's mail appears when sent by the platform."""
        from core.email_backend import platform_sender
        return platform_sender(self)

    @property
    def email_reply_to(self):
        """Where replies to platform-sent mail go."""
        from core.email_backend import school_reply_to
        return school_reply_to(self)

    @property
    def own_email_failing_since(self):
        """Set while the school's own email account is being rejected (e.g. its password changed)."""
        from core.email_backend import own_account_failing_since
        return own_account_failing_since() if self.email_enabled else None

    @property
    def email_sender_mismatch(self):
        """
        Warning text when this school's emails are likely to be marked as spam
        because the From address is on a different domain from the SMTP login
        (e.g. sending as info@school.edu.gh through a Gmail account), else ''.
        Receiving servers check the sender's domain (SPF/DKIM/DMARC) and often
        reject or junk mail that doesn't match.
        """
        from core.email_backend import sender_domain_mismatch

        if not (self.email_enabled and self.email_backend == 'smtp'):
            return ''
        mismatch = sender_domain_mismatch(self.email_host_user, self.email_from_address)
        if not mismatch:
            return ''
        sender_domain, login_domain = mismatch
        return (
            f"Emails are sent from {self.email_from_address} through an account at {login_domain}. "
            f"Many providers send these to spam or rewrite the sender. Use a From "
            f"address at {login_domain}, or an SMTP account for {sender_domain}."
        )

    @property
    def period_label(self):
        """Return 'Term' or 'Semester' based on setting."""
        return 'Semester' if self.academic_period_type == 'semester' else 'Term'

    @property
    def period_label_plural(self):
        """Return 'Terms' or 'Semesters' based on setting."""
        return 'Semesters' if self.academic_period_type == 'semester' else 'Terms'

    @property
    def school_days_set(self):
        """Return working days as a set of integers (1=Mon, 7=Sun)."""
        if not self.school_days:
            return {1, 2, 3, 4, 5}
        try:
            return {int(d.strip()) for d in self.school_days.split(',') if d.strip()}
        except ValueError:
            return {1, 2, 3, 4, 5}

    def is_school_day(self, weekday_number):
        """Check if a weekday number (1=Mon, 7=Sun) is a working day."""
        return weekday_number in self.school_days_set

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)
        # Clear tenant-specific cache
        cache_key = f'school_settings_{connection.schema_name}'
        cache.delete(cache_key)

    @classmethod
    def load(cls):
        """
        Load or create the singleton SchoolSettings instance.
        Uses tenant-specific cache key to prevent cross-tenant data leakage.
        """
        # Use tenant-specific cache key to isolate settings per schema
        cache_key = f'school_settings_{connection.schema_name}'
        profile = cache.get(cache_key)

        if profile is None:
            # Get first settings object or create one (singleton pattern)
            profile = cls.objects.first()
            if profile is None:
                profile = cls.objects.create()
            cache.set(cache_key, profile, 60 * 60 * 24)  # Cache for 24 hours

        return profile

    class Meta:
        verbose_name = "School Settings"
        verbose_name_plural = "School Settings"

    def __str__(self):
        return "School Profile & Settings"


def generate_verification_code():
    """Generate a unique 12-character verification code."""
    return secrets.token_urlsafe(9)[:12].upper()


class DocumentVerification(models.Model):
    """
    Stores verification records for generated PDF documents.
    Allows external parties to verify document authenticity.
    """
    class DocumentType(models.TextChoices):
        REPORT_CARD = 'report_card', _('Report Card')
        TRANSCRIPT = 'transcript', _('Transcript')
        STUDENT_PROFILE = 'student_profile', _('Student Profile')
        STAFF_PROFILE = 'staff_profile', _('Staff Profile')
        INVOICE = 'invoice', _('Invoice')
        RECEIPT = 'receipt', _('Receipt')

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    verification_code = models.CharField(
        max_length=12,
        unique=True,
        default=generate_verification_code,
        db_index=True,
        help_text="Unique code for document verification"
    )
    document_type = models.CharField(
        max_length=20,
        choices=DocumentType.choices,
    )

    # Document metadata
    student_name = models.CharField(max_length=200)
    student_admission_number = models.CharField(max_length=50)
    document_title = models.CharField(
        max_length=200,
        help_text="e.g., 'Report Card - Term 1 2024/2025'"
    )

    # Optional references (stored as strings for flexibility)
    student_id = models.CharField(max_length=50, blank=True)
    term_id = models.CharField(max_length=50, blank=True)
    academic_year = models.CharField(max_length=100, blank=True)

    # Timestamps
    generated_at = models.DateTimeField(default=timezone.now)
    generated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='generated_documents'
    )

    # Verification tracking
    verification_count = models.PositiveIntegerField(default=0)
    last_verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-generated_at']
        verbose_name = "Document Verification"
        verbose_name_plural = "Document Verifications"
        indexes = [
            # Note: 'verification_code' index is implicit from unique=True, db_index=True
            models.Index(fields=['student_admission_number']),
            models.Index(fields=['document_type', 'generated_at']),
        ]

    def __str__(self):
        return f"{self.verification_code} - {self.document_title}"

    def record_verification(self):
        """Record that this document was verified."""
        self.verification_count += 1
        self.last_verified_at = timezone.now()
        self.save(update_fields=['verification_count', 'last_verified_at'])

    @classmethod
    def create_for_document(cls, document_type, title, user=None, term=None, academic_year=None,
                            student=None, teacher=None):
        """
        Create a verification record for a document.

        Args:
            document_type: One of DocumentType choices
            title: Document title string
            user: User who generated the document (optional)
            term: Term model instance (optional)
            academic_year: Academic year string (optional)
            student: Student model instance (optional)
            teacher: Teacher model instance (optional)

        Returns:
            DocumentVerification instance
        """
        # Handle both student and teacher documents
        if student:
            person_name = student.full_name
            person_id_number = student.admission_number
            person_pk = str(student.pk)
        elif teacher:
            person_name = teacher.full_name
            person_id_number = teacher.staff_id
            person_pk = str(teacher.pk)
        else:
            raise ValueError("Either student or teacher must be provided")

        return cls.objects.create(
            document_type=document_type,
            student_name=person_name,  # Using same field for both (name field)
            student_admission_number=person_id_number,  # Using same field for both (ID number field)
            document_title=title,
            student_id=person_pk,  # Using same field for both (PK reference)
            term_id=str(term.pk) if term else '',
            academic_year=academic_year or '',
            generated_by=user,
        )


class Notification(models.Model):
    """
    User notifications for various system events.
    """
    class NotificationType(models.TextChoices):
        INFO = 'info', 'Information'
        SUCCESS = 'success', 'Success'
        WARNING = 'warning', 'Warning'
        ERROR = 'error', 'Error'

    class Category(models.TextChoices):
        SYSTEM = 'system', 'System'
        ACADEMIC = 'academic', 'Academic'
        ATTENDANCE = 'attendance', 'Attendance'
        FINANCE = 'finance', 'Finance'
        STUDENT = 'student', 'Student'
        TEACHER = 'teacher', 'Teacher'

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='notifications'
    )
    title = models.CharField(max_length=255)
    message = models.TextField()
    notification_type = models.CharField(
        max_length=20,
        choices=NotificationType.choices,
        default=NotificationType.INFO
    )
    category = models.CharField(
        max_length=20,
        choices=Category.choices,
        default=Category.SYSTEM
    )
    icon = models.CharField(max_length=50, blank=True, default='')
    link = models.CharField(max_length=255, blank=True, default='')
    is_read = models.BooleanField(default=False)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', 'is_read']),
            models.Index(fields=['user', '-created_at']),
        ]

    def __str__(self):
        return f"{self.title} - {self.user}"

    def mark_as_read(self):
        if not self.is_read:
            self.is_read = True
            self.read_at = timezone.now()
            self.save(update_fields=['is_read', 'read_at'])
            # Invalidate cached count
            cls = self.__class__
            cls._invalidate_unread_cache(self.user_id)

    @classmethod
    def create_notification(cls, user, title, message, notification_type='info',
                           category='system', icon='', link=''):
        """Create a notification for a user."""
        notification = cls.objects.create(
            user=user,
            title=title,
            message=message,
            notification_type=notification_type,
            category=category,
            icon=icon,
            link=link,
        )
        cls._invalidate_unread_cache(user.pk)
        return notification

    @classmethod
    def notify_admins(cls, title, message, notification_type='info', category='system', icon='', link=''):
        """Send notification to all school admins."""
        from accounts.models import User
        admins = User.objects.filter(
            models.Q(is_superuser=True) | models.Q(is_school_admin=True)
        )
        notifications = []
        for admin in admins:
            notifications.append(cls(
                user=admin,
                title=title,
                message=message,
                notification_type=notification_type,
                category=category,
                icon=icon,
                link=link,
            ))
        result = cls.objects.bulk_create(notifications)
        # Invalidate cache for all notified admins
        for admin in admins:
            cls._invalidate_unread_cache(admin.pk)
        return result

    @classmethod
    def _invalidate_unread_cache(cls, user_id):
        """Invalidate the cached unread count for a user."""
        cache_key = f'notif_unread_{connection.schema_name}_{user_id}'
        cache.delete(cache_key)

    @classmethod
    def unread_count(cls, user):
        """Get unread notification count for a user. Cached for 60 seconds."""
        cache_key = f'notif_unread_{connection.schema_name}_{user.pk}'
        count = cache.get(cache_key)
        if count is None:
            count = cls.objects.filter(user=user, is_read=False).count()
            cache.set(cache_key, count, 60)  # Cache for 60 seconds
        return count


class HolidayCategory(models.Model):
    """
    School-defined reason a day is excluded from attendance - e.g. Public
    Holiday, Weather Closure, Cultural Day. A lookup table rather than a
    hardcoded choices list, so a school can add whatever categories fit
    their own calendar without a code change.
    """
    name = models.CharField(max_length=50, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name = "Holiday Category"
        verbose_name_plural = "Holiday Categories"

    def __str__(self):
        return self.name


class SchoolHoliday(models.Model):
    """
    School holidays/closures when attendance should not be taken.
    Examples: Republic Day, Farmers' Day, Independence Day, staff in-service days.
    """
    name = models.CharField(max_length=100, help_text="e.g., Republic Day, Farmers' Day")
    date = models.DateField(db_index=True)
    category = models.ForeignKey(
        HolidayCategory,
        on_delete=models.PROTECT,
        related_name='holidays',
        help_text="Why attendance isn't taken this day - shown as a breakdown on report cards.",
    )
    recurring_annually = models.BooleanField(
        default=False,
        help_text="If true, this holiday applies every year on the same month/day."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['date']
        verbose_name = "School Holiday"
        verbose_name_plural = "School Holidays"
        constraints = [
            models.UniqueConstraint(fields=['date'], name='unique_holiday_date'),
        ]

    def __str__(self):
        return f"{self.name} ({self.date.strftime('%b %d, %Y')})"

    @classmethod
    def is_holiday(cls, check_date):
        """Check if a given date is a school holiday (single DB query)."""
        from django.db.models import Q
        return cls.objects.filter(
            Q(date=check_date) |
            Q(recurring_annually=True,
              date__month=check_date.month,
              date__day=check_date.day)
        ).exists()

    @classmethod
    def get_holiday_dates(cls, dates):
        """
        Return the subset of `dates` that are school holidays.
        Fetches all holidays in one query then matches in Python.
        Use this instead of calling is_holiday() in a loop.
        """
        if not dates:
            return set()
        all_holidays = list(cls.objects.only('date', 'recurring_annually'))
        result = set()
        for d in dates:
            for h in all_holidays:
                if h.date == d or (
                    h.recurring_annually
                    and h.date.month == d.month
                    and h.date.day == d.day
                ):
                    result.add(d)
                    break
        return result

    @classmethod
    def get_holiday_dates_with_category(cls, dates):
        """
        Like get_holiday_dates(), but returns {date: category_name} instead
        of a bare set, for callers that need to know *why* each date was
        excluded (e.g. a term report's Public Holiday vs Weather Closure
        breakdown).
        """
        if not dates:
            return {}
        all_holidays = list(
            cls.objects.select_related('category')
            .only('date', 'recurring_annually', 'category__name')
        )
        result = {}
        for d in dates:
            for h in all_holidays:
                if h.date == d or (
                    h.recurring_annually
                    and h.date.month == d.month
                    and h.date.day == d.day
                ):
                    result[d] = h.category.name
                    break
        return result

    @classmethod
    def get_holiday_name(cls, check_date):
        """Get the holiday name for a date, or None."""
        holiday = cls.objects.filter(date=check_date).first()
        if holiday:
            return holiday.name
        # Check recurring
        holiday = cls.objects.filter(
            recurring_annually=True,
            date__month=check_date.month,
            date__day=check_date.day,
        ).first()
        return holiday.name if holiday else None
