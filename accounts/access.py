"""
Account status for everyone who can have a login (students, teachers,
guardians), and the bulk actions behind the Users & Access page.

Each kind of person is described by a ``PersonKind``, so the page, the
filters and the bulk actions share one definition of who a person is, how
they sign in, and how a new account for them is created.
"""
import logging
from dataclasses import dataclass, field
from types import MappingProxyType

from django.db import IntegrityError, transaction
from django.db.models import Case, CharField, Count, Exists, OuterRef, Q, Value, When
from django.utils import timezone

from .models import User
from .phone import normalize_login_phone
from .services import generate_temp_password, password_handover, set_temporary_password

logger = logging.getLogger(__name__)

OWN_PASSWORD_REASON = (
    "already chose their own password. If they've forgotten it, use Reset password on their page"
)

# Temporary passwords are hashed one by one, which takes a moment each, so
# keep a single request to a class-sized batch.
MAX_BATCH = 100


class Status:
    NO_ACCOUNT = 'none'
    INVITED = 'invited'
    NEVER_SIGNED_IN = 'never'
    ACTIVE = 'active'
    DEACTIVATED = 'deactivated'

    # Not stored: someone with too many wrong passwords (django-axes), shown
    # in place of their status because it's what needs fixing first.
    LOCKED = 'locked'

    # Plain words for school owners: what the person's login is like now
    CHOICES = (
        (NO_ACCOUNT, 'No login yet'),
        (INVITED, 'Invite sent'),
        (NEVER_SIGNED_IN, 'Not used yet'),
        (ACTIVE, 'Signing in'),
        (DEACTIVATED, 'Switched off'),
    )
    LABELS = MappingProxyType({**dict(CHOICES), LOCKED: 'Locked out'})
    # People who can't sign in yet because they have no login of their own
    WITHOUT_LOGIN = (NO_ACCOUNT, INVITED)


@dataclass(frozen=True)
class PersonKind:
    key: str
    label: str
    model_path: str
    search_fields: tuple
    order_by: tuple
    user_flag: str                  # role flag set on a new account
    invitation_path: str = ''       # model with pending invites, if this kind gets them
    select_related: tuple = field(default=('user',))

    @property
    def model(self):
        from django.apps import apps
        return apps.get_model(self.model_path)

    def name(self, person):
        return person.full_name

    def phone(self, person):
        if self.key == 'students':
            if person.phone:
                return person.phone
            guardian = person.get_primary_guardian()
            return guardian.phone_number if guardian else ''
        return person.phone_number

    def login_id(self, person, user):
        if self.key == 'students':
            return person.admission_number
        return user.login_id

    def email(self, person):
        return '' if self.key == 'students' else (person.email or '')

    def queryset(self):
        qs = self.model.objects.select_related(*self.select_related)
        if self.key == 'students':
            qs = qs.select_related('current_class')
        return qs


KINDS = {  # in tab order: teachers first, they change most often
    'teachers': PersonKind(
        key='teachers', label='Teachers', model_path='teachers.Teacher',
        search_fields=('first_name', 'last_name', 'staff_id', 'email', 'phone_number'),
        order_by=('last_name', 'first_name'),
        user_flag='is_teacher',
        invitation_path='teachers.TeacherInvitation',
    ),
    'students': PersonKind(
        key='students', label='Students', model_path='students.Student',
        search_fields=('first_name', 'last_name', 'middle_name', 'admission_number'),
        order_by=('current_class__name', 'last_name', 'first_name'),
        user_flag='is_student',
    ),
    'guardians': PersonKind(
        key='guardians', label='Parents', model_path='students.Guardian',
        search_fields=('full_name', 'email', 'phone_number'),
        order_by=('full_name',),
        user_flag='is_parent',
        invitation_path='students.GuardianInvitation',
    ),
}


def _status_expression(kind):
    """Annotate-able expression giving each person's ``Status`` value."""
    whens = []
    if kind.invitation_path:
        from django.apps import apps

        Invitation = apps.get_model(kind.invitation_path)
        fk = 'teacher' if kind.key == 'teachers' else 'guardian'
        pending = Invitation.objects.filter(
            **{fk: OuterRef('pk')},
            status=Invitation.Status.PENDING,
            expires_at__gt=timezone.now(),
        )
        whens.append(When(Q(user__isnull=True) & Exists(pending), then=Value(Status.INVITED)))
    whens += [
        When(user__isnull=True, then=Value(Status.NO_ACCOUNT)),
        When(user__is_active=False, then=Value(Status.DEACTIVATED)),
        When(user__last_login__isnull=True, then=Value(Status.NEVER_SIGNED_IN)),
    ]
    return Case(*whens, default=Value(Status.ACTIVE), output_field=CharField())


def people(kind, *, search='', status='', class_id=''):
    """Everyone of ``kind``, annotated with ``access_status``, filtered as asked."""
    qs = kind.queryset().annotate(access_status=_status_expression(kind))
    if kind.key == 'students':
        qs = qs.filter(status=kind.model.Status.ACTIVE)
        if class_id:
            qs = qs.filter(current_class_id=class_id)
    elif kind.key == 'teachers':
        # Teachers who have left are on the Teachers page, not here
        qs = qs.exclude(status=kind.model.Status.INACTIVE)
    if search:
        query = Q()
        for name in kind.search_fields:
            query |= Q(**{f'{name}__icontains': search})
        qs = qs.filter(query)
    if status in Status.LABELS:
        qs = qs.filter(access_status=status)
    return qs.order_by(*kind.order_by)


def status_counts(kind, *, search='', class_id=''):
    """How many people of ``kind`` are in each status (before the status filter)."""
    rows = (
        people(kind, search=search, class_id=class_id)
        .order_by()
        .values('access_status')
        .annotate(n=Count('pk'))
    )
    counts = {value: 0 for value, _ in Status.CHOICES}
    counts.update({row['access_status']: row['n'] for row in rows})
    return counts


@dataclass
class SlipBatch:
    """Result of preparing login slips: hand-overs to print, and who was skipped why."""
    slips: list = field(default_factory=list)
    skipped: list = field(default_factory=list)   # (name, reason)
    created: int = 0
    reset: int = 0


def _new_account(kind, person):
    """
    Create an account for ``person`` with a temporary password, signing in
    with what they already have on file: admission number for students,
    email or phone for others. Returns (user, password) or raises ValueError
    with a reason an admin can act on.
    """
    email = kind.email(person) or None
    phone = '' if kind.key == 'students' else normalize_login_phone(kind.phone(person))
    if email and User.objects.filter(email__iexact=email).exists():
        raise ValueError(f"another account already uses {email}")
    if phone and User.objects.filter(phone=phone).exists():
        if not email:
            raise ValueError("another account already uses this phone number")
        phone = None  # sign in by email only; don't take over the other account's number
    if kind.key != 'students' and not (email or phone):
        raise ValueError("no email or valid phone number on file")

    first_name, last_name = _split_name(person)
    password = generate_temp_password()
    with transaction.atomic():
        user = User.objects.create_user(
            email=email, password=password, phone=phone or None,
            first_name=first_name, last_name=last_name,
            must_change_password=True, profile_setup_completed=False,
            **{kind.user_flag: True},
        )
        person.user = user
        person.save(update_fields=['user'])
    return user, password


def _split_name(person):
    if hasattr(person, 'first_name'):
        return person.first_name, person.last_name
    first, _, last = person.full_name.partition(' ')
    return first, last


def prepare_login_slips(request, kind, pks):
    """
    Give each selected person a working temporary password - creating their
    account if they have none - and return the hand-overs to print.

    Only temporary passwords are ever replaced (accounts never signed into,
    or a lost slip). Anyone who has chosen their own password is skipped:
    resetting a forgotten password is a deliberate, per-person action on
    their page. The admin's own account is never touched.
    """
    batch = SlipBatch()
    for person in kind.queryset().filter(pk__in=pks).order_by(*kind.order_by):
        name = kind.name(person)
        user = person.user
        if user == request.user:
            batch.skipped.append((name, "that's your own account"))
            continue
        if user is not None and not user.must_change_password:
            # They signed in and chose their own password; a slip would
            # replace it and lock them out.
            batch.skipped.append((name, OWN_PASSWORD_REASON))
            continue
        try:
            if user is None:
                user, password = _new_account(kind, person)
                batch.created += 1
            else:
                password = set_temporary_password(user)
                batch.reset += 1
        except (ValueError, IntegrityError) as exc:
            batch.skipped.append((name, str(exc) if isinstance(exc, ValueError) else 'account clash'))
            continue
        batch.slips.append(_Slip(
            handover=password_handover(
                request, user, password, name=name, phone=kind.phone(person),
                login_id=kind.login_id(person, user),
            ),
            detail=_slip_detail(kind, person),
            active=user.is_active,
        ))
    logger.info(
        "Admin %s prepared %d %s login slips (%d created, %d reset)",
        request.user.pk, len(batch.slips), kind.key, batch.created, batch.reset,
    )
    return batch


@dataclass(frozen=True)
class _Slip:
    handover: object
    detail: str
    active: bool


def _slip_detail(kind, person):
    if kind.key == 'students':
        return person.current_class.name if person.current_class else ''
    if kind.key == 'teachers':
        return f"Staff ID {person.staff_id}"
    return 'Parent / Guardian'


def set_accounts_active(request, kind, pks, active):
    """Activate or deactivate the selected people's accounts. Returns how many changed."""
    users = User.objects.filter(
        pk__in=kind.model.objects.filter(pk__in=pks, user__isnull=False).values('user_id'),
        is_active=not active,
    ).exclude(pk=request.user.pk)
    changed = users.update(is_active=active)
    logger.info(
        "Admin %s %s %d %s accounts", request.user.pk,
        'activated' if active else 'deactivated', changed, kind.key,
    )
    return changed
