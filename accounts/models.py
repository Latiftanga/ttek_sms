import secrets
import uuid
from datetime import timedelta

from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django_tenants.utils import get_tenant_model

from .phone import format_local_phone, normalize_login_phone


class UserManager(BaseUserManager):
    """
    Custom manager for users in both public and tenant schemas.
    
    - In PUBLIC schema: Creates platform administrators (superusers only)
    - In TENANT schemas: Creates school-specific users (NO superusers allowed)
    """

    @classmethod
    def normalize_email(cls, email):
        """
        Lowercase the whole address, not just the domain as Django does.

        Sign-in compares emails case-insensitively; storing them lowercase
        keeps that true everywhere else too (lookups, uniqueness, display).
        """
        return (email or '').strip().lower()

    def get_by_natural_key(self, username):
        return self.get(**{f'{self.model.USERNAME_FIELD}__iexact': username})

    def create_user(self, email, password=None, **extra_fields):
        """
        Base method for creating a generic user.

        An email is optional when the person can sign in another way: a
        student with their admission number, anyone else with their phone
        number (see accounts.backends.IdentifierBackend).
        """
        if not (email or '').strip() and not (
            extra_fields.get('is_student') or normalize_login_phone(extra_fields.get('phone'))
        ):
            raise ValueError(_('An email or phone number must be set'))
        email = self.normalize_email(email) or None
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        """
        Create a Platform Superuser (PUBLIC SCHEMA ONLY).
        
        This method should ONLY be called in the public schema.
        For tenant schemas, use create_school_admin() instead.
        """
        from django.db import connection
        
        # Enforce: Superusers can only be created in public schema
        if connection.schema_name != 'public':
            raise ValueError(_(
                'Superusers can only be created in the public schema (platform level). '
                'For school administrators, use User.objects.create_school_admin() instead.'
            ))
        
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields.setdefault('is_active', True)

        if extra_fields.get('is_staff') is not True:
            raise ValueError(_('Superuser must have is_staff=True.'))
        if extra_fields.get('is_superuser') is not True:
            raise ValueError(_('Superuser must have is_superuser=True.'))

        return self.create_user(email, password, **extra_fields)

    # --- TENANT-SPECIFIC ROLE HELPERS ---

    def create_school_admin(self, email, password=None, **extra_fields):
        """
        Create a School Administrator (Principal/Head).
        This is the highest level of access in a tenant schema.
        """
        from django.db import connection
        
        if connection.schema_name == 'public':
            raise ValueError(_(
                'School admins cannot be created in the public schema. '
                'Use create_superuser() for platform administrators.'
            ))
        
        extra_fields.setdefault('is_school_admin', True)
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', False)  # Never a superuser
        return self.create_user(email, password, **extra_fields)

    def create_teacher(self, email, password=None, **extra_fields):
        """Create a Teacher. Only for tenant schemas."""
        from django.db import connection
        
        if connection.schema_name == 'public':
            raise ValueError(_('Teachers can only be created in tenant schemas.'))
        
        extra_fields.setdefault('is_teacher', True)
        extra_fields.setdefault('is_staff', False)
        extra_fields.setdefault('is_superuser', False)
        return self.create_user(email, password, **extra_fields)

    def create_student(self, email, password=None, **extra_fields):
        """Create a Student. Only for tenant schemas."""
        from django.db import connection
        
        if connection.schema_name == 'public':
            raise ValueError(_('Students can only be created in tenant schemas.'))
        
        extra_fields.setdefault('is_student', True)
        extra_fields.setdefault('is_staff', False)
        extra_fields.setdefault('is_superuser', False)
        return self.create_user(email, password, **extra_fields)

    def create_parent(self, email, password=None, **extra_fields):
        """Create a Parent. Only for tenant schemas."""
        from django.db import connection
        
        if connection.schema_name == 'public':
            raise ValueError(_('Parents can only be created in tenant schemas.'))
        
        extra_fields.setdefault('is_parent', True)
        extra_fields.setdefault('is_staff', False)
        extra_fields.setdefault('is_superuser', False)
        return self.create_user(email, password, **extra_fields)


class User(AbstractUser):
    """
    Universal User model used in both public and tenant schemas.
    
    PUBLIC SCHEMA:
    - Only superusers (platform administrators)
    - Manage all schools via Django admin
    
    TENANT SCHEMAS:
    - NO superusers allowed
    - School admins (highest level), teachers, students, parents
    - Completely isolated per school
    """
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    username = None
    # Optional: students sign in with their admission number, others by phone.
    email = models.EmailField(_('email address'), unique=True, null=True, blank=True)

    # --- SCHOOL ROLES (Tenant-specific only) ---
    is_school_admin = models.BooleanField(
        default=False,
        help_text=_('School administrator (Principal/Head) - highest access in tenant schema')
    )
    is_teacher = models.BooleanField(
        default=False,
        help_text=_('Teacher')
    )
    is_student = models.BooleanField(
        default=False,
        help_text=_('Student')
    )
    is_parent = models.BooleanField(
        default=False,
        help_text=_('Parent/Guardian')
    )

    # --- SIGN-IN ---
    phone = models.CharField(
        _('phone number'),
        max_length=16,
        unique=True,
        null=True,
        blank=True,
        help_text=_(
            'Phone number the user can sign in with, stored as +233XXXXXXXXX. '
            'Kept in sync from the teacher or guardian profile.'
        ),
    )

    # --- PASSWORD MANAGEMENT ---
    must_change_password = models.BooleanField(
        default=False,
        help_text=_('User must change password on next login')
    )

    # --- PROFILE SETUP ---
    profile_setup_completed = models.BooleanField(
        default=True,  # True for existing users, set False for new invited users
        help_text=_('User has completed the profile setup wizard')
    )

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = []

    objects = UserManager()

    class Meta:
        verbose_name = _('user')
        verbose_name_plural = _('users')
        ordering = ['-date_joined']
        constraints = [
            models.UniqueConstraint(Lower('email'), name='accounts_user_email_ci_unique'),
        ]

    def __str__(self):
        return self.login_id or self.get_full_name() or str(self.pk)

    @property
    def login_id(self):
        """What this person types to sign in: email, else admission number, else phone."""
        if self.email:
            return self.email
        student = getattr(self, 'student_profile', None)
        if student is not None:
            return student.admission_number
        return format_local_phone(self.phone) if self.phone else ''
    
    @property
    def is_in_public_schema(self):
        """Check if the current user is in the public schema."""
        from django.db import connection
        return connection.schema_name == 'public'
    
    @property
    def is_platform_admin(self):
        """
        Check if user is a platform administrator.
        Only superusers in public schema are platform admins.
        """
        return self.is_in_public_schema and self.is_superuser
    
    @property
    def role_label(self):
        """Helper to get a string representation of the user's role."""
        # Public schema - only platform admins
        if self.is_in_public_schema:
            return "Platform Admin" if self.is_superuser else "Platform User"
        
        # Tenant schema - school roles only
        if self.is_school_admin:
            return "School Admin"
        if self.is_teacher:
            return "Teacher"
        if self.is_student:
            return "Student"
        if self.is_parent:
            return "Parent"
        return "User"
    
    @property
    def is_school_staff(self):
        """Check if user is staff within a school (admin or teacher)."""
        return self.is_school_admin or self.is_teacher
    
    def get_school(self):
        """
        Get the school this user belongs to (if in tenant schema).
        Returns None if in public schema.
        """
        from django.db import connection
        if connection.schema_name == 'public':
            return None
        
        try:
            School = get_tenant_model()
            return School.objects.get(schema_name=connection.schema_name)
        except School.DoesNotExist:
            return None
    
    def has_role(self, role):
        """
        Check if user has a specific role.

        Args:
            role (str): One of 'platform_admin', 'school_admin', 'teacher', 'student', 'parent'
        """
        role_map = {
            'platform_admin': self.is_platform_admin,
            'school_admin': self.is_school_admin,
            'teacher': self.is_teacher,
            'student': self.is_student,
            'parent': self.is_parent,
        }
        return role_map.get(role, False)

    def get_profile(self):
        """
        Get the associated profile (Teacher or Student) for this user.
        Returns None if no profile is linked. Caches result on the instance
        to avoid repeated DB queries within the same request.
        """
        if hasattr(self, '_cached_profile'):
            return self._cached_profile

        from django.core.exceptions import ObjectDoesNotExist
        # Try teacher profile first (school admins may also have teacher profiles)
        for attr in ('teacher_profile', 'student_profile'):
            try:
                profile = getattr(self, attr)
                self._cached_profile = profile
                return profile
            except ObjectDoesNotExist:
                continue

        self._cached_profile = None
        return None

    @property
    def display_name(self):
        """
        Get a display name for the user.
        Returns first_name from profile if available, otherwise email.
        Caches result on the instance to avoid repeated DB queries.
        """
        if hasattr(self, '_cached_display_name'):
            return self._cached_display_name

        profile = self.get_profile()
        if profile and profile.first_name:
            self._cached_display_name = profile.first_name
        else:
            self._cached_display_name = self.email
        return self._cached_display_name
    
    def save(self, *args, **kwargs):
        """
        Override save to enforce schema-specific rules.
        """
        from django.db import connection

        # Store a missing email as NULL, not '', so the unique constraint allows many.
        self.email = UserManager.normalize_email(self.email) or None
        self.phone = normalize_login_phone(self.phone)

        # Prevent superusers from being created in tenant schemas
        if connection.schema_name != 'public' and self.is_superuser:
            raise ValueError(_(
                'Superusers cannot exist in tenant schemas. '
                'Use is_school_admin=True for school administrators.'
            ))
        
        # Prevent school roles in public schema
        if connection.schema_name == 'public':
            if any([self.is_school_admin, self.is_teacher, self.is_student, self.is_parent]):
                raise ValueError(_(
                    'School-specific roles cannot be assigned in the public schema.'
                ))

        # set_password() leaves the new password pending until this save.
        password_set = self._password is not None
        super().save(*args, **kwargs)
        if password_set:
            # A new password (account created, reset by an admin, invitation
            # accepted, own reset by email or phone) clears any sign-in
            # lockout, so the person can use it straight away.
            from accounts.lockouts import unlock
            unlock([self])


class PhoneResetCode(models.Model):
    """
    A one-time code texted to a user who forgot their password and has no
    email. Only a hash of the code is stored.
    """

    LIFETIME_MINUTES = 10
    LIFETIME = timedelta(minutes=LIFETIME_MINUTES)
    MAX_ATTEMPTS = 5
    MAX_PER_HOUR = 3

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='phone_reset_codes')
    code_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user', 'created_at'])]

    def __str__(self):
        return f"Reset code for {self.user_id} ({self.created_at:%Y-%m-%d %H:%M})"

    @classmethod
    def can_issue(cls, user):
        """Limit codes per user so texting can't be used to run up SMS costs."""
        an_hour_ago = timezone.now() - timedelta(hours=1)
        return cls.objects.filter(user=user, created_at__gte=an_hour_ago).count() < cls.MAX_PER_HOUR

    @classmethod
    def issue(cls, user):
        """Create a fresh code for ``user``, retiring any earlier ones. Returns (record, code)."""
        now = timezone.now()
        cls.objects.filter(user=user, used_at__isnull=True).update(used_at=now)
        code = f'{secrets.randbelow(10 ** 6):06d}'
        record = cls.objects.create(
            user=user, code_hash=make_password(code), expires_at=now + cls.LIFETIME,
        )
        return record, code

    @property
    def is_usable(self):
        return (
            self.used_at is None
            and self.expires_at > timezone.now()
            and self.attempts < self.MAX_ATTEMPTS
        )

    def verify(self, code):
        """
        Check ``code``, counting the attempt. A correct code is used up, so it
        works once; after MAX_ATTEMPTS wrong guesses the code stops working.
        """
        if not self.is_usable:
            return False
        self.attempts += 1
        ok = check_password((code or '').strip(), self.code_hash)
        if ok:
            self.used_at = timezone.now()
        self.save(update_fields=['attempts', 'used_at'])
        return ok
