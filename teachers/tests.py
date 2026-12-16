from datetime import date, timedelta

from django.db import IntegrityError
from django.contrib.auth import get_user_model
from django.utils import timezone
from core.testing import SchoolTestCase

from teachers.models import Teacher, TeacherInvitation, Promotion, Qualification

User = get_user_model()


class TeacherModelTests(SchoolTestCase):
    """Tests for the Teacher model."""

    def _create_teacher(self, **kwargs):
        defaults = {
            'first_name': 'Kwame',
            'last_name': 'Asante',
            'date_of_birth': date(1985, 3, 15),
            'gender': 'M',
            'staff_id': 'TCH-001',
            'employment_date': date(2020, 9, 1),
        }
        defaults.update(kwargs)
        return Teacher.objects.create(**defaults)

    def test_create_teacher(self):
        teacher = self._create_teacher()
        self.assertEqual(teacher.first_name, 'Kwame')
        self.assertEqual(teacher.status, Teacher.Status.ACTIVE)

    def test_full_name(self):
        teacher = self._create_teacher(middle_name='Kwesi')
        self.assertEqual(teacher.full_name, 'Kwame Kwesi Asante')

    def test_full_name_no_middle(self):
        teacher = self._create_teacher()
        self.assertEqual(teacher.full_name, 'Kwame Asante')

    def test_str(self):
        teacher = self._create_teacher(title='mr')
        self.assertIn('Kwame', str(teacher))
        self.assertIn('Asante', str(teacher))

    def test_current_rank_no_promotions(self):
        teacher = self._create_teacher()
        self.assertEqual(teacher.current_rank, '\u2014')

    def test_current_rank_with_promotion(self):
        teacher = self._create_teacher()
        Promotion.objects.create(
            teacher=teacher,
            rank=Promotion.Rank.SUPERINTENDENT_II,
            date_promoted=date(2020, 9, 1),
        )
        self.assertNotEqual(teacher.current_rank, '\u2014')

    def test_staff_category_default(self):
        teacher = self._create_teacher()
        self.assertEqual(teacher.staff_category, Teacher.StaffCategory.TEACHING)

    def test_unique_staff_id(self):
        self._create_teacher(staff_id='TCH-001')
        with self.assertRaises(IntegrityError):
            self._create_teacher(staff_id='TCH-001', first_name='Ama')

    def test_user_link(self):
        user = User.objects.create_teacher(
            email='kwame@school.com', password='pass123'
        )
        teacher = self._create_teacher(user=user)
        self.assertEqual(teacher.user, user)


class TeacherInvitationModelTests(SchoolTestCase):
    """Tests for the TeacherInvitation model."""

    def setUp(self):
        self.teacher = Teacher.objects.create(
            first_name='Ama',
            last_name='Mensah',
            date_of_birth=date(1990, 6, 15),
            gender='F',
            staff_id='TCH-002',
            email='ama@school.com',
        )

    def test_create_invitation(self):
        inv = TeacherInvitation.objects.create(
            teacher=self.teacher,
            email='ama@school.com',
        )
        self.assertEqual(inv.status, TeacherInvitation.Status.PENDING)
        self.assertIsNotNone(inv.token)
        self.assertIsNotNone(inv.expires_at)

    def test_token_auto_generated(self):
        inv = TeacherInvitation.objects.create(
            teacher=self.teacher,
            email='ama@school.com',
        )
        self.assertTrue(len(inv.token) > 20)

    def test_is_valid_pending_not_expired(self):
        inv = TeacherInvitation.objects.create(
            teacher=self.teacher,
            email='ama@school.com',
            expires_at=timezone.now() + timedelta(hours=72),
        )
        self.assertTrue(inv.is_valid)

    def test_is_expired(self):
        inv = TeacherInvitation.objects.create(
            teacher=self.teacher,
            email='ama@school.com',
            expires_at=timezone.now() - timedelta(hours=1),
        )
        self.assertTrue(inv.is_expired)
        self.assertFalse(inv.is_valid)

    def test_mark_accepted(self):
        inv = TeacherInvitation.objects.create(
            teacher=self.teacher,
            email='ama@school.com',
        )
        inv.mark_accepted()
        inv.refresh_from_db()
        self.assertEqual(inv.status, TeacherInvitation.Status.ACCEPTED)
        self.assertIsNotNone(inv.accepted_at)

    def test_mark_expired(self):
        inv = TeacherInvitation.objects.create(
            teacher=self.teacher,
            email='ama@school.com',
        )
        inv.mark_expired()
        inv.refresh_from_db()
        self.assertEqual(inv.status, TeacherInvitation.Status.EXPIRED)

    def test_cancel(self):
        inv = TeacherInvitation.objects.create(
            teacher=self.teacher,
            email='ama@school.com',
        )
        inv.cancel()
        inv.refresh_from_db()
        self.assertEqual(inv.status, TeacherInvitation.Status.CANCELLED)

    def test_create_for_teacher_cancels_existing(self):
        inv1 = TeacherInvitation.create_for_teacher(
            self.teacher, 'ama@school.com'
        )
        inv2 = TeacherInvitation.create_for_teacher(
            self.teacher, 'ama@school.com'
        )
        inv1.refresh_from_db()
        self.assertEqual(inv1.status, TeacherInvitation.Status.CANCELLED)
        self.assertEqual(inv2.status, TeacherInvitation.Status.PENDING)

    def test_get_by_token_valid(self):
        inv = TeacherInvitation.create_for_teacher(
            self.teacher, 'ama@school.com'
        )
        found = TeacherInvitation.get_by_token(inv.token)
        self.assertIsNotNone(found)
        self.assertEqual(found.pk, inv.pk)

    def test_get_by_token_expired(self):
        inv = TeacherInvitation.objects.create(
            teacher=self.teacher,
            email='ama@school.com',
            expires_at=timezone.now() - timedelta(hours=1),
        )
        found = TeacherInvitation.get_by_token(inv.token)
        self.assertIsNone(found)

    def test_get_by_token_nonexistent(self):
        found = TeacherInvitation.get_by_token('nonexistent-token')
        self.assertIsNone(found)

    def test_generate_token_uniqueness(self):
        tokens = {TeacherInvitation.generate_token() for _ in range(50)}
        self.assertEqual(len(tokens), 50)


class PromotionModelTests(SchoolTestCase):
    """Tests for the Promotion model."""

    def setUp(self):
        self.teacher = Teacher.objects.create(
            first_name='Kofi',
            last_name='Boateng',
            date_of_birth=date(1988, 1, 10),
            gender='M',
            staff_id='TCH-003',
        )

    def test_create_promotion(self):
        promo = Promotion.objects.create(
            teacher=self.teacher,
            rank=Promotion.Rank.SUPERINTENDENT_II,
            date_promoted=date(2020, 1, 1),
        )
        self.assertIn('Superintendent II', str(promo))

    def test_ordering_latest_first(self):
        Promotion.objects.create(
            teacher=self.teacher,
            rank=Promotion.Rank.SUPERINTENDENT_II,
            date_promoted=date(2020, 1, 1),
        )
        Promotion.objects.create(
            teacher=self.teacher,
            rank=Promotion.Rank.SUPERINTENDENT_I,
            date_promoted=date(2023, 1, 1),
        )
        latest = self.teacher.promotions.first()
        self.assertEqual(latest.rank, Promotion.Rank.SUPERINTENDENT_I)


class QualificationModelTests(SchoolTestCase):
    """Tests for the Qualification model."""

    def setUp(self):
        self.teacher = Teacher.objects.create(
            first_name='Abena',
            last_name='Osei',
            date_of_birth=date(1992, 7, 20),
            gender='F',
            staff_id='TCH-004',
        )

    def test_create_qualification(self):
        qual = Qualification.objects.create(
            teacher=self.teacher,
            title='B.Ed Mathematics',
            institution='University of Cape Coast',
            date_started=date(2010, 9, 1),
            date_ended=date(2014, 7, 1),
            status=Qualification.Status.COMPLETED,
        )
        self.assertIn('B.Ed Mathematics', str(qual))

    def test_default_status_completed(self):
        qual = Qualification.objects.create(
            teacher=self.teacher,
            title='M.Phil Education',
            institution='UEW',
        )
        self.assertEqual(qual.status, Qualification.Status.COMPLETED)


class TeacherAccountHandoverViewTests(SchoolTestCase):
    """
    Account flows must always give the admin a way to hand access over
    directly, whether or not email is used or delivered.
    """

    def setUp(self):
        from django_tenants.test.client import TenantClient

        self.client = TenantClient(self.tenant)
        self.admin = User.objects.create_user(
            email='admin@school.com', password='adminpass123', is_school_admin=True,
        )
        self.client.login(email='admin@school.com', password='adminpass123')
        self.teacher = Teacher.objects.create(
            first_name='Ama', last_name='Mensah', date_of_birth=date(1990, 6, 15),
            gender='F', staff_id='TCH-010', email='ama@school.com', phone_number='0241234567',
        )

    def _url(self, name):
        from django.urls import reverse
        return reverse(f'teachers:{name}', args=[self.teacher.pk])

    # --- Instant account (temporary password) ---------------------------

    def test_create_account_shows_working_password_without_emailing(self):
        from django.core import mail

        response = self.client.post(self._url('create_account'), {'email': 'ama@school.com'})

        self.assertEqual(response.status_code, 200)
        handover = response.context['handover']
        self.teacher.refresh_from_db()
        self.assertTrue(self.teacher.user.check_password(handover.temp_password))
        self.assertTrue(self.teacher.user.must_change_password)
        self.assertContains(response, handover.temp_password)
        self.assertIsNone(response.context['email_status'])
        self.assertEqual(len(mail.outbox), 0)

    def test_create_account_can_also_email_without_storing_the_password(self):
        from django.core import mail

        from accounts.testing import sending_account_emails
        from communications.models import EmailMessage

        with sending_account_emails(self):
            response = self.client.post(
                self._url('create_account'), {'email': 'ama@school.com', 'send_email': 'on'},
            )

        password = response.context['handover'].temp_password
        self.assertEqual(response.context['email_status'], 'queued')
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(password, mail.outbox[0].body)
        record = EmailMessage.objects.get(recipient_email='ama@school.com')
        self.assertEqual(record.status, EmailMessage.Status.SENT)
        self.assertNotIn(password, record.message)
        self.assertIn('[hidden]', record.message)

    def test_failed_email_is_shown_on_the_account_tab(self):
        from smtplib import SMTPRecipientsRefused
        from unittest.mock import patch

        from django.urls import reverse

        from accounts.testing import sending_account_emails

        refused = SMTPRecipientsRefused({'ama@school.com': (550, b'No such user')})
        with patch('django.core.mail.EmailMultiAlternatives.send', side_effect=refused), \
                sending_account_emails(self):
            response = self.client.post(
                self._url('create_account'), {'email': 'ama@school.com', 'send_email': 'on'},
            )
        # The hand-over still gives the admin a working password.
        self.assertContains(response, response.context['handover'].temp_password)

        detail = self.client.get(reverse('teachers:teacher_detail', args=[self.teacher.pk]))
        self.assertContains(detail, 'The mail server refused this address')

    # --- Invitations ------------------------------------------------------

    def test_invite_shows_shareable_link_without_emailing(self):
        from django.core import mail

        response = self.client.post(self._url('send_invitation'), {'email': 'ama@school.com'})

        invitation = TeacherInvitation.objects.get(teacher=self.teacher)
        handover = response.context['handover']
        self.assertTrue(handover.is_invitation)
        self.assertIn(invitation.token, handover.link)
        self.assertContains(response, 'wa.me/233241234567')
        self.assertEqual(len(mail.outbox), 0)

    def test_shared_invite_link_opens_the_accept_page(self):
        response = self.client.post(self._url('send_invitation'), {'email': 'ama@school.com'})
        link = response.context['handover'].link

        self.client.logout()
        accept = self.client.get(link)
        self.assertEqual(accept.status_code, 200)
        self.assertTemplateUsed(accept, 'teachers/accept_invitation.html')

    def test_inviting_again_keeps_the_already_shared_link_working(self):
        self.client.post(self._url('send_invitation'), {'email': 'ama@school.com'})
        first = TeacherInvitation.objects.get(teacher=self.teacher)
        TeacherInvitation.objects.filter(pk=first.pk).update(
            expires_at=timezone.now() + timedelta(hours=1),
        )

        self.client.post(self._url('send_invitation'), {'email': 'ama@school.com'})

        self.assertEqual(TeacherInvitation.objects.filter(teacher=self.teacher).count(), 1)
        first.refresh_from_db()
        self.assertTrue(first.is_valid)
        self.assertGreater(first.expires_at, timezone.now() + timedelta(days=6))

    def test_email_again_reuses_link_and_reports_status(self):
        from django.core import mail

        self.client.post(self._url('send_invitation'), {'email': 'ama@school.com'})
        token = TeacherInvitation.objects.get(teacher=self.teacher).token

        from accounts.testing import sending_account_emails

        with sending_account_emails(self):
            response = self.client.post(self._url('resend_invitation'))

        self.assertEqual(response.context['email_status'], 'queued')
        self.assertIn(token, response.context['handover'].link)
        self.assertIn(token, mail.outbox[-1].body)
        self.assertTrue(mail.outbox[-1].alternatives, 'branded HTML version should be attached')

    def test_share_invitation_shows_pending_link(self):
        self.client.post(self._url('send_invitation'), {'email': 'ama@school.com'})
        token = TeacherInvitation.objects.get(teacher=self.teacher).token

        response = self.client.get(self._url('share_invitation'))

        self.assertIn(token, response.context['handover'].link)

    def test_share_invitation_refuses_expired_invite(self):
        TeacherInvitation.objects.create(
            teacher=self.teacher, email='ama@school.com',
            expires_at=timezone.now() - timedelta(minutes=1),
        )

        response = self.client.get(self._url('share_invitation'))

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response['HX-Refresh'], 'true')

    # --- Password reset ----------------------------------------------------

    def _give_teacher_account(self):
        self.teacher.user = User.objects.create_user(
            email='ama@school.com', password='original-pass-1', is_teacher=True,
        )
        self.teacher.save(update_fields=['user'])
        return self.teacher.user

    def test_reset_get_only_confirms(self):
        user = self._give_teacher_account()

        response = self.client.get(self._url('reset_password'))

        self.assertTemplateUsed(response, 'accounts/partials/reset_password_confirm.html')
        user.refresh_from_db()
        self.assertTrue(user.check_password('original-pass-1'))

    def test_reset_post_shows_new_working_password(self):
        user = self._give_teacher_account()

        response = self.client.post(self._url('reset_password'))

        user.refresh_from_db()
        self.assertTrue(user.check_password(response.context['handover'].temp_password))
        self.assertFalse(user.check_password('original-pass-1'))
        self.assertTrue(user.must_change_password)

    def test_admin_cannot_reset_own_password_here(self):
        self.teacher.user = self.admin
        self.teacher.save(update_fields=['user'])

        response = self.client.post(self._url('reset_password'))

        self.assertIn('error', response.context)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password('adminpass123'))

    def test_non_admin_cannot_use_handover_views(self):
        User.objects.create_user(email='t@school.com', password='teacherpass1', is_teacher=True)
        self.client.logout()
        self.client.login(email='t@school.com', password='teacherpass1')

        for name in ('create_account', 'send_invitation', 'share_invitation', 'reset_password'):
            response = self.client.get(self._url(name))
            self.assertEqual(response.status_code, 302, name)


class AddATeacherTests(SchoolTestCase):
    """Adding a teacher: a short form, and a login ready at the end."""

    def setUp(self):
        from django_tenants.test.client import TenantClient

        self.client = TenantClient(self.tenant)
        User.objects.create_user(email='admin@school.com', password='adminpass123', is_school_admin=True)
        self.client.login(email='admin@school.com', password='adminpass123')
        self.ama = Teacher.objects.create(
            first_name='Ama', last_name='Mensah', gender='F', staff_id='BT007', phone_number='0241234567',
        )

    def _add(self, **data):
        from django.urls import reverse
        form = {'title': 'MR', 'first_name': 'Kojo', 'last_name': 'Mensah', 'gender': 'M',
                'phone_number': '055 900 1234', 'email': '', 'staff_id': ''}
        form.update(data)
        return self.client.post(reverse('teachers:teacher_create'), form)

    def test_name_and_phone_are_enough_and_the_login_is_ready(self):
        from django.urls import reverse
        page = self.client.get(reverse('teachers:teacher_create'))
        self.assertContains(page, 'Leave blank and we will use BT008.')
        self.assertNotContains(page, 'Date of birth')

        response = self._add()
        self.assertEqual(response.status_code, 200)
        kojo = Teacher.objects.get(first_name='Kojo')
        self.assertEqual(kojo.staff_id, 'BT008')
        self.assertIsNone(kojo.date_of_birth)
        user = kojo.user
        self.assertEqual(user.phone, '+233559001234')
        self.assertTrue(user.is_teacher and user.must_change_password)
        handover = response.context['handover']
        self.assertTrue(user.check_password(handover.temp_password))
        self.assertContains(response, 'Kojo Mensah has been added')
        self.assertContains(response, 'Give them classes')
        self.assertEqual(response['Cache-Control'], 'no-store')

    def test_a_number_already_in_use_is_refused_and_nothing_is_added(self):
        response = self._add(phone_number='024 123 4567')  # Ama's
        self.assertContains(response, 'Ama Mensah already has this number')
        User.objects.create_user(email='dad@home.com', password='x', phone='+233559001234', is_parent=True)
        response = self._add()
        self.assertContains(response, 'Another account (a parent or staff member) already uses this number')
        self.assertContains(self._add(phone_number=''), 'This field is required')
        self.assertContains(self._add(phone_number='12'), 'Enter a phone number like 024 123 4567')
        self.assertFalse(Teacher.objects.filter(first_name='Kojo').exists())

    def test_staff_number_follows_the_schools_pattern(self):
        from teachers.forms import next_staff_id
        self.assertEqual(next_staff_id(), 'BT008')
        Teacher.objects.all().delete()
        self.assertEqual(next_staff_id(), 'T001')
        self.assertContains(self._add(staff_id='T001'), 'has been added')
        self.assertContains(self._add(first_name='Esi', phone_number='0201112222', staff_id='t001'),
                            'Another teacher already has this staff number')


class TeacherHasLeftTests(SchoolTestCase):
    """A teacher leaving: classes handed over, login off, history kept; and coming back."""

    def setUp(self):
        from django.utils import timezone
        from django_tenants.test.client import TenantClient
        from academics.models import Class, ClassSubject, Subject
        from core.models import AcademicYear

        self.client = TenantClient(self.tenant)
        self.admin = User.objects.create_user(email='admin@school.com', password='adminpass123', is_school_admin=True)
        self.client.login(email='admin@school.com', password='adminpass123')
        today = timezone.localdate()
        AcademicYear.objects.create(name='This year', start_date=today - timedelta(days=60),
                                    end_date=today + timedelta(days=200), is_current=True)
        self.kojo = Teacher.objects.create(first_name='Kojo', last_name='Mensah', gender='M', staff_id='T1',
                                           phone_number='0559001234')
        self.kojo.user = User.objects.create_user(email=None, phone='+233559001234', password='x', is_teacher=True)
        self.kojo.save()
        self.ama = Teacher.objects.create(first_name='Ama', last_name='Owusu', gender='F', staff_id='T2')
        self.b1 = Class.objects.create(level_type='basic', level_number=1, section='A', is_active=True)
        self.b2 = Class.objects.create(level_type='basic', level_number=2, section='A', is_active=True)
        from academics.teacher_history import set_class_teacher
        set_class_teacher(self.b1, self.kojo)
        self.maths = ClassSubject.objects.create(class_assigned=self.b1, subject=Subject.objects.create(name='Mathematics', short_name='MTH'), teacher=self.kojo)
        self.eng = ClassSubject.objects.create(class_assigned=self.b2, subject=Subject.objects.create(name='English', short_name='ENG'), teacher=self.kojo)
        # Kojo has been teaching since the year began (a change the same day would be a correction)
        from academics.models import ClassTeacherAssignment, SubjectTeacherAssignment
        for model in (ClassTeacherAssignment, SubjectTeacherAssignment):
            model.objects.filter(teacher=self.kojo).update(start_date=today - timedelta(days=60))

    def _url(self, name, teacher=None):
        from django.urls import reverse
        return reverse(f'teachers:{name}', args=[(teacher or self.kojo).pk])

    def test_page_lists_what_they_do_and_who_could_take_over(self):
        page = self.client.get(self._url('teacher_left'))
        self.assertEqual([d.label for d in page.context['duties']],
                         [f'Class teacher of {self.b1.name}', f'{self.b1.name} Mathematics', f'{self.b2.name} English'])
        self.assertContains(page, 'Ama Owusu')
        self.assertContains(page, 'Nobody yet')
        self.assertContains(self.client.get(self._url('teacher_detail')), 'Has left the school')

    def test_leaving_hands_over_switches_off_login_and_keeps_history(self):
        from academics.models import ClassTeacherAssignment, SubjectTeacherAssignment
        from django.utils import timezone

        response = self.client.post(self._url('teacher_left'), {
            'last_day': timezone.localdate().isoformat(),
            f'class_{self.b1.pk}': str(self.ama.pk),
            f'subject_{self.maths.pk}': str(self.ama.pk),
            f'subject_{self.eng.pk}': '',  # nobody yet
        })
        self.assertEqual(response.status_code, 302)
        for obj in (self.kojo, self.b1, self.maths, self.eng):
            obj.refresh_from_db()
        self.assertEqual(self.kojo.status, Teacher.Status.INACTIVE)
        self.assertEqual(self.kojo.left_on, timezone.localdate())
        self.assertFalse(self.kojo.user.is_active)
        self.assertEqual((self.b1.class_teacher, self.maths.teacher, self.eng.teacher), (self.ama, self.ama, None))
        # Kojo's time as class teacher is still on record, for report cards
        self.assertTrue(ClassTeacherAssignment.objects.filter(teacher=self.kojo, class_assigned=self.b1).exists())
        self.assertTrue(SubjectTeacherAssignment.objects.filter(teacher=self.kojo).exists())
        # Gone from the teacher list and pickers, not from "left"
        from django.urls import reverse
        listing = self.client.get(reverse('teachers:index'))
        self.assertContains(listing, 'Kojo Mensah has left')  # the message after leaving
        self.assertNotIn(self.kojo, list(listing.context['teachers']))
        self.assertContains(listing, 'Show teachers who have left (1)')
        self.assertIn(self.kojo, list(self.client.get(reverse('teachers:index') + '?status=inactive').context['teachers']))
        detail = self.client.get(self._url('teacher_detail'))
        self.assertContains(detail, 'Left the school on')
        self.assertContains(detail, 'Came back')

        self.client.post(self._url('teacher_came_back'))
        self.kojo.refresh_from_db()
        self.assertEqual((self.kojo.status, self.kojo.left_on, self.kojo.user.is_active), (Teacher.Status.ACTIVE, None, True))

    def test_future_day_and_own_account_are_refused(self):
        from django.utils import timezone
        future = (timezone.localdate() + timedelta(days=3)).isoformat()
        self.assertContains(self.client.post(self._url('teacher_left'), {'last_day': future}), "be in the future")
        me = Teacher.objects.create(first_name='Owner', last_name='Admin', gender='M', staff_id='T9', user=self.admin)
        self.assertContains(self.client.post(self._url('teacher_left', me), {}), "record yourself as having left")
        self.kojo.refresh_from_db()
        me.refresh_from_db()
        self.assertEqual((self.kojo.status, me.status), (Teacher.Status.ACTIVE, Teacher.Status.ACTIVE))
