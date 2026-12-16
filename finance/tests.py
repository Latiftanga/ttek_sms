from datetime import date
from decimal import Decimal

from django.db import IntegrityError
from django.contrib.auth import get_user_model
from core.testing import SchoolTestCase

from finance.models import (
    FeeStructure, Scholarship, StudentScholarship,
    Invoice, InvoiceItem, Payment,
)
from students.models import Student
from core.models import AcademicYear, Term

User = get_user_model()


class FinanceTestBase(SchoolTestCase):
    """Base class with common setup for finance tests."""

    def setUp(self):
        self.ay = AcademicYear.objects.create(
            name='2024/2025',
            start_date=date(2024, 9, 1),
            end_date=date(2025, 7, 31),
            is_current=True,
        )
        self.term = Term.objects.create(
            academic_year=self.ay,
            name='First Term',
            term_number=1,
            start_date=date(2024, 9, 1),
            end_date=date(2024, 12, 20),
            is_current=True,
        )
        self.student = Student.objects.create(
            first_name='Kwame',
            last_name='Mensah',
            date_of_birth=date(2010, 5, 15),
            gender='M',
            admission_number='STU-2024-001',
            admission_date=date(2024, 9, 1),
        )
        self.admin = User.objects.create_school_admin(
            email='admin@school.com', password='pass123'
        )


class FeeStructureModelTests(FinanceTestBase):
    """Tests for the FeeStructure model."""

    def test_create_fee_structure(self):
        fee = FeeStructure.objects.create(
            category='TUITION',
            academic_year=self.ay,
            term=self.term,
            amount=Decimal('500.00'),
        )
        self.assertIn('Tuition', str(fee))
        self.assertIn('500', str(fee))

    def test_get_description_with_term(self):
        fee = FeeStructure.objects.create(
            category='TUITION',
            academic_year=self.ay,
            term=self.term,
            amount=Decimal('500.00'),
        )
        self.assertIn('First Term', fee.get_description())

    def test_get_description_full_year(self):
        fee = FeeStructure.objects.create(
            category='PTA',
            academic_year=self.ay,
            amount=Decimal('100.00'),
        )
        self.assertIn('Full Year', fee.get_description())

    def test_get_applies_to_all_classes(self):
        fee = FeeStructure.objects.create(
            category='TUITION',
            academic_year=self.ay,
            amount=Decimal('500.00'),
        )
        self.assertEqual(fee.get_applies_to_display(), 'All Classes')

    def test_get_applies_to_level_type(self):
        fee = FeeStructure.objects.create(
            category='BOARDING',
            academic_year=self.ay,
            level_type='shs',
            amount=Decimal('1000.00'),
        )
        self.assertEqual(fee.get_applies_to_display(), 'SHS')

    def test_boarding_and_day_defaults(self):
        fee = FeeStructure.objects.create(
            category='TUITION',
            academic_year=self.ay,
            amount=Decimal('500.00'),
        )
        self.assertTrue(fee.applies_to_boarding)
        self.assertTrue(fee.applies_to_day)


class ScholarshipModelTests(FinanceTestBase):
    """Tests for the Scholarship model."""

    def test_create_percentage_scholarship(self):
        s = Scholarship.objects.create(
            name='Merit Award',
            discount_type='PERCENTAGE',
            discount_value=Decimal('25.00'),
        )
        self.assertIn('25', str(s))
        self.assertIn('%', str(s))

    def test_create_fixed_scholarship(self):
        s = Scholarship.objects.create(
            name='Needs-based',
            discount_type='FIXED',
            discount_value=Decimal('200.00'),
        )
        self.assertIn('GHS', str(s))

    def test_create_full_scholarship(self):
        s = Scholarship.objects.create(
            name='Full Scholarship',
            discount_type='FULL',
        )
        self.assertIn('Full', str(s))

    def test_applies_to_category_all(self):
        s = Scholarship.objects.create(
            name='General',
            discount_type='FULL',
            applies_to_categories=[],
        )
        self.assertTrue(s.applies_to_category('TUITION'))
        self.assertTrue(s.applies_to_category('BOARDING'))

    def test_applies_to_category_specific(self):
        s = Scholarship.objects.create(
            name='Tuition Only',
            discount_type='PERCENTAGE',
            discount_value=Decimal('50.00'),
            applies_to_categories=['TUITION', 'EXAM'],
        )
        self.assertTrue(s.applies_to_category('TUITION'))
        self.assertTrue(s.applies_to_category('EXAM'))
        self.assertFalse(s.applies_to_category('BOARDING'))

    def test_get_applies_to_display_all(self):
        s = Scholarship.objects.create(
            name='All Fees',
            discount_type='FULL',
        )
        self.assertEqual(s.get_applies_to_display(), 'All Fees')

    def test_get_applies_to_display_specific(self):
        s = Scholarship.objects.create(
            name='Specific',
            discount_type='FIXED',
            discount_value=Decimal('100.00'),
            applies_to_categories=['TUITION'],
        )
        self.assertIn('Tuition', s.get_applies_to_display())


class StudentScholarshipModelTests(FinanceTestBase):
    """Tests for the StudentScholarship model."""

    def test_assign_scholarship(self):
        scholarship = Scholarship.objects.create(
            name='Merit',
            discount_type='PERCENTAGE',
            discount_value=Decimal('10.00'),
        )
        ss = StudentScholarship.objects.create(
            student=self.student,
            scholarship=scholarship,
            academic_year=self.ay,
            approved_by=self.admin,
        )
        self.assertIn('Kwame', str(ss))
        self.assertIn('Merit', str(ss))

    def test_unique_together(self):
        scholarship = Scholarship.objects.create(
            name='Award',
            discount_type='FULL',
        )
        StudentScholarship.objects.create(
            student=self.student,
            scholarship=scholarship,
            academic_year=self.ay,
        )
        with self.assertRaises(IntegrityError):
            StudentScholarship.objects.create(
                student=self.student,
                scholarship=scholarship,
                academic_year=self.ay,
            )


class InvoiceModelTests(FinanceTestBase):
    """Tests for the Invoice model."""

    def _create_invoice(self, **kwargs):
        defaults = {
            'student': self.student,
            'academic_year': self.ay,
            'term': self.term,
            'due_date': date(2024, 10, 15),
            'total_amount': Decimal('1000.00'),
        }
        defaults.update(kwargs)
        return Invoice.objects.create(**defaults)

    def test_auto_generate_invoice_number(self):
        inv = self._create_invoice()
        self.assertTrue(inv.invoice_number.startswith('INV-'))
        self.assertIn('-00001', inv.invoice_number)

    def test_sequential_invoice_numbers(self):
        inv1 = self._create_invoice()
        inv2 = self._create_invoice()
        num1 = int(inv1.invoice_number.split('-')[-1])
        num2 = int(inv2.invoice_number.split('-')[-1])
        self.assertEqual(num2, num1 + 1)

    def test_balance_calculation(self):
        inv = self._create_invoice(
            total_amount=Decimal('1000.00'),
            amount_paid=Decimal('400.00'),
        )
        self.assertEqual(inv.balance, Decimal('600.00'))

    def test_status_paid(self):
        inv = self._create_invoice(
            total_amount=Decimal('1000.00'),
            amount_paid=Decimal('1000.00'),
            status='ISSUED',
        )
        self.assertEqual(inv.status, 'PAID')

    def test_status_partially_paid(self):
        inv = self._create_invoice(
            total_amount=Decimal('1000.00'),
            amount_paid=Decimal('500.00'),
            status='ISSUED',
        )
        self.assertEqual(inv.status, 'PARTIALLY_PAID')

    def test_status_cancelled_not_overridden(self):
        inv = self._create_invoice(
            total_amount=Decimal('1000.00'),
            amount_paid=Decimal('1000.00'),
            status='CANCELLED',
        )
        self.assertEqual(inv.status, 'CANCELLED')

    def test_str(self):
        inv = self._create_invoice()
        self.assertIn(inv.invoice_number, str(inv))
        self.assertIn('Kwame', str(inv))

    def test_update_totals(self):
        inv = self._create_invoice(total_amount=Decimal('0.00'))
        InvoiceItem.objects.create(
            invoice=inv,
            category='TUITION',
            description='Tuition Fee',
            amount=Decimal('500.00'),
        )
        InvoiceItem.objects.create(
            invoice=inv,
            category='PTA',
            description='PTA Dues',
            amount=Decimal('100.00'),
        )
        inv.update_totals()
        inv.refresh_from_db()
        self.assertEqual(inv.subtotal, Decimal('600.00'))
        self.assertEqual(inv.total_amount, Decimal('600.00'))


class InvoiceItemModelTests(FinanceTestBase):
    """Tests for the InvoiceItem model."""

    def test_create_item(self):
        inv = Invoice.objects.create(
            student=self.student,
            academic_year=self.ay,
            term=self.term,
            due_date=date(2024, 10, 15),
            total_amount=Decimal('500.00'),
        )
        item = InvoiceItem.objects.create(
            invoice=inv,
            category='TUITION',
            description='Tuition Fee - Term 1',
            amount=Decimal('500.00'),
        )
        self.assertIn('Tuition Fee', str(item))


class PaymentModelTests(FinanceTestBase):
    """Tests for the Payment model."""

    def setUp(self):
        super().setUp()
        self.invoice = Invoice.objects.create(
            student=self.student,
            academic_year=self.ay,
            term=self.term,
            due_date=date(2024, 10, 15),
            total_amount=Decimal('1000.00'),
            subtotal=Decimal('1000.00'),
            status='ISSUED',
        )
        # Add line item so update_totals() recalculates correctly
        InvoiceItem.objects.create(
            invoice=self.invoice,
            category='TUITION',
            description='Tuition Fee',
            amount=Decimal('1000.00'),
        )

    def test_auto_generate_receipt_number(self):
        payment = Payment.objects.create(
            invoice=self.invoice,
            amount=Decimal('500.00'),
            method='CASH',
            status='PENDING',
        )
        self.assertTrue(payment.receipt_number.startswith('RCP-'))

    def test_sequential_receipt_numbers(self):
        p1 = Payment.objects.create(
            invoice=self.invoice,
            amount=Decimal('200.00'),
            method='CASH',
            status='PENDING',
        )
        p2 = Payment.objects.create(
            invoice=self.invoice,
            amount=Decimal('300.00'),
            method='MOBILE_MONEY',
            status='PENDING',
        )
        num1 = int(p1.receipt_number.split('-')[-1])
        num2 = int(p2.receipt_number.split('-')[-1])
        self.assertEqual(num2, num1 + 1)

    def test_completed_payment_updates_invoice(self):
        Payment.objects.create(
            invoice=self.invoice,
            amount=Decimal('500.00'),
            method='CASH',
            status='COMPLETED',
        )
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid, Decimal('500.00'))
        self.assertEqual(self.invoice.balance, Decimal('500.00'))
        self.assertEqual(self.invoice.status, 'PARTIALLY_PAID')

    def test_full_payment_marks_invoice_paid(self):
        Payment.objects.create(
            invoice=self.invoice,
            amount=Decimal('1000.00'),
            method='BANK_TRANSFER',
            status='COMPLETED',
        )
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, 'PAID')
        self.assertEqual(self.invoice.balance, Decimal('0.00'))

    def test_str(self):
        payment = Payment.objects.create(
            invoice=self.invoice,
            amount=Decimal('500.00'),
            method='CASH',
            status='PENDING',
        )
        self.assertIn(payment.receipt_number, str(payment))


class NextYearTestBase(FinanceTestBase):
    """This year, next year with its first term, a class, and a signed-in admin."""

    def setUp(self):
        super().setUp()
        from django.core.cache import cache
        from django.urls import reverse
        from django_tenants.test.client import TenantClient

        from academics.models import Class

        cache.clear()
        self.addCleanup(cache.clear)
        self.reverse = reverse
        self.next = AcademicYear.objects.create(name='2025/2026', start_date=date(2025, 9, 1), end_date=date(2026, 7, 31))
        self.next_term1 = Term.objects.create(
            academic_year=self.next, name='First Term', term_number=1,
            start_date=date(2025, 9, 8), end_date=date(2025, 12, 19),
        )
        self.b1 = Class.objects.create(level_type='basic', level_number=1, section='A', is_active=True)
        self.client = TenantClient(self.tenant)
        self.client.force_login(self.admin)



class NextYearRolloverTests(NextYearTestBase):
    """Copying fees, and carrying scholarships, into next year - reviewed first."""

    def _fee(self, **fields):
        return FeeStructure.objects.create(academic_year=self.ay, amount=Decimal('500.00'), **fields)

    def test_copy_fees_with_new_amounts_and_matching_terms(self):
        tuition = self._fee(category='TUITION', class_assigned=self.b1, term=self.term, due_date=date(2024, 9, 30))
        pta = self._fee(category='PTA', level_type='basic')

        response = self.client.get(self.reverse('finance:fee_structure_copy'))
        self.assertContains(response, '2024/2025')
        self.assertContains(response, f'name="amount_{tuition.pk}"')

        self.client.post(self.reverse('finance:fee_structure_copy'), {
            'from_year': self.ay.pk, 'to_year': self.next.pk,
            'copy': [tuition.pk], f'amount_{tuition.pk}': '550', f'amount_{pta.pk}': '100',
        })

        copied = FeeStructure.objects.get(academic_year=self.next)  # PTA wasn't ticked
        self.assertEqual(
            (copied.category, copied.class_assigned, copied.term, copied.amount, copied.due_date),
            ('TUITION', self.b1, self.next_term1, Decimal('550.00'), None),
        )

    def test_fees_already_set_or_without_a_term_are_not_copied(self):
        from finance import rollover

        self._fee(category='TUITION', class_assigned=self.b1, term=self.term)
        term3 = Term.objects.create(
            academic_year=self.ay, name='Third Term', term_number=3,
            start_date=date(2025, 4, 20), end_date=date(2025, 7, 25),
        )
        self._fee(category='TUITION', class_assigned=self.b1, term=term3)
        FeeStructure.objects.create(
            academic_year=self.next, category='TUITION', class_assigned=self.b1, term=self.next_term1, amount=Decimal('600'),
        )

        problems = sorted(row['problem'] for row in rollover.fees_to_copy(self.ay, self.next))

        self.assertEqual(problems, ['2025/2026 has no term 3 yet', 'already set for 2025/2026'])

    def test_carry_scholarships_for_students_still_at_school(self):
        from finance.models import Scholarship, StudentScholarship

        bursary = Scholarship.objects.create(name='Bursary', discount_type='PERCENTAGE', discount_value=50)
        self.student.status = Student.Status.ACTIVE
        self.student.save()
        left = Student.objects.create(
            first_name='Esi', last_name='Left', date_of_birth=date(2010, 1, 1), gender='F',
            admission_number='STU-2', admission_date=date(2024, 9, 1), status=Student.Status.WITHDRAWN,
        )
        kept = StudentScholarship.objects.create(student=self.student, scholarship=bursary, academic_year=self.ay, reason='Needy')
        dropped = StudentScholarship.objects.create(student=left, scholarship=bursary, academic_year=self.ay)

        response = self.client.get(self.reverse('finance:scholarship_carry'))
        self.assertContains(response, 'Kwame Mensah')
        self.assertNotContains(response, 'Esi Left')

        self.client.post(self.reverse('finance:scholarship_carry'), {
            'from_year': self.ay.pk, 'to_year': self.next.pk, 'carry': [kept.pk, dropped.pk],
        })

        new = StudentScholarship.objects.get(academic_year=self.next)
        self.assertEqual((new.student, new.reason, new.start_date), (self.student, 'Needy', self.next.start_date))


class BillAheadTests(NextYearTestBase):
    """Next year's first term can be billed before the year switch, with next year's fees."""

    def test_bills_next_years_class_at_next_years_fees(self):
        from academics.models import Class
        from finance.models import Invoice
        from students.models import Enrollment

        b2 = Class.objects.create(level_type='basic', level_number=2, section='A', is_active=True)
        self.student.status = Student.Status.ACTIVE
        self.student.current_class = b2  # promoted: in B2 from next year
        self.student.save()
        Enrollment.objects.create(
            student=self.student, academic_year=self.ay, class_assigned=self.b1,
            status=Enrollment.Status.PROMOTED, entry_date=self.ay.start_date, exit_date=self.next.start_date,
        )
        Enrollment.objects.create(
            student=self.student, academic_year=self.next, class_assigned=b2,
            status=Enrollment.Status.ACTIVE, entry_date=self.next.start_date,
        )
        FeeStructure.objects.create(academic_year=self.ay, term=self.term, class_assigned=b2, category='TUITION', amount=Decimal('400'))
        FeeStructure.objects.create(
            academic_year=self.next, term=self.next_term1, class_assigned=b2, category='TUITION', amount=Decimal('700'),
        )

        self.client.post(self.reverse('finance:invoice_generate'), {
            'class_assigned': b2.pk, 'term': self.next_term1.pk, 'due_date': '2025-09-30',
        })

        invoice = Invoice.objects.get(student=self.student)
        self.assertEqual((invoice.academic_year, invoice.term, invoice.total_amount), (self.next, self.next_term1, Decimal('700.00')))

    def test_says_when_nobody_is_in_the_class_yet(self):
        from academics.models import Class

        b2 = Class.objects.create(level_type='basic', level_number=2, section='A', is_active=True)
        FeeStructure.objects.create(
            academic_year=self.next, term=self.next_term1, class_assigned=b2, category='TUITION', amount=Decimal('700'),
        )

        response = self.client.post(self.reverse('finance:invoice_generate'), {
            'class_assigned': b2.pk, 'term': self.next_term1.pk, 'due_date': '2025-09-30',
        }, follow=True)

        self.assertContains(response, 'promote students into the class first')
