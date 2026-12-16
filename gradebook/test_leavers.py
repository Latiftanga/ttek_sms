"""
Students who leave the school part-way through a term:
docs/plans/leavers-and-report-cards.md.

The fixture (ReviewFixTestCase): First Term 2025/2026 runs 8 Sep - 19 Dec
2025. Basic 4 has Maths (a test on 1 Oct, the exam on 1 Nov) and English
(exam 2 Nov). Esi stays all term; Yaw leaves, his last day 20 Oct.
"""
import json
from datetime import date
from decimal import Decimal

from django.urls import reverse

from academics.models import StudentSubjectEnrollment
from students.models import Enrollment, Student

from .models import Assignment, Score, SubjectTermGrade, TermReport
from .sheet import build_score_sheet
from .tests import ReviewFixTestCase
from .utils import marking_grid


class LeaverTestCase(ReviewFixTestCase):

    def setUp(self):
        super().setUp()
        self.maths_test = Assignment.objects.create(
            class_assigned=self.b4, assessment_category=self.exam, subject=self.maths, term=self.term,
            name='Test 1', points_possible=100, date=date(2025, 10, 1),
        )
        self.yaw = Student.objects.create(
            first_name='Yaw', last_name='Asante', admission_number='S-3',
            date_of_birth=date(2016, 3, 1), admission_date=date(2025, 9, 1),
            current_class=self.b4, status=Student.Status.ACTIVE,
        )
        Enrollment.objects.create(
            student=self.yaw, academic_year=self.this_year, class_assigned=self.b4,
            status=Enrollment.Status.ACTIVE, entry_date=self.this_year.start_date,
        )
        StudentSubjectEnrollment.objects.update_or_create(
            student=self.yaw, class_subject=self.cs_b4, defaults={'is_active': True},
        )
        self._mark(self.esi, self.maths_test, '80')
        self._mark(self.esi, self.maths_exam, '90')
        self._mark(self.yaw, self.maths_test, '95')

    def _mark(self, student, assignment, points):
        response = self.client.post(reverse('gradebook:score_save'), {
            'student_id': student.pk, 'assignment_id': assignment.pk, 'points': points,
        }, HTTP_HX_REQUEST='true')
        return json.loads(response.get('HX-Trigger') or '{}')

    def _leave(self, last_day='2025-10-20', report_card=False):
        data = {'exit_type': 'transferred_out', 'last_day': last_day}
        if report_card:
            data['report_card'] = 'on'
        response = self.client.post(
            reverse('students:student_leave', args=[self.yaw.pk]), data, HTTP_HX_REQUEST='true',
        )
        self.assertEqual(response.status_code, 204, response.content[:300])

    def _give(self, give, **extra):
        return self.client.post(
            reverse('students:student_report_card_on_leaving', args=[self.yaw.pk]),
            {'give': '1' if give else '0', **extra}, HTTP_HX_REQUEST='true',
        )

    def _report_list(self):
        response = self.client.get(reverse('gradebook:reports') + f'?class={self.b4.pk}')
        return {s.pk for s in response.context['students']}, response

    def _report(self, student):
        return TermReport.objects.get(student=student, term=self.term)


class ReportCardTests(LeaverTestCase):

    def test_left_mid_term_gets_no_report_card_or_position(self):
        self._leave()
        self._calculate()

        on_list, response = self._report_list()
        self.assertEqual(on_list, {self.esi.pk})
        self.assertEqual([row['student'] for row in response.context['left_without_card']], [self.yaw])
        self.assertContains(response, 'Left this term: no report card (1)')

        esi = self._report(self.esi)
        self.assertEqual((esi.position, esi.out_of), (1, 1))
        # Yaw's marks still count for his subject result, but he isn't ranked
        maths = SubjectTermGrade.objects.get(student=self.yaw, subject=self.maths, term=self.term)
        self.assertEqual(maths.total_score, Decimal('95.00'))
        self.assertIsNone(maths.position)
        self.assertEqual(
            SubjectTermGrade.objects.get(student=self.esi, subject=self.maths, term=self.term).position, 1,
        )
        self.assertFalse(TermReport.objects.filter(student=self.yaw, term=self.term, position__isnull=False).exists())

    def test_given_a_report_card_when_leaving(self):
        self._leave(report_card=True)
        self._calculate()

        on_list, _ = self._report_list()
        self.assertEqual(on_list, {self.esi.pk, self.yaw.pk})
        self.assertEqual(self._report(self.yaw).out_of, 2)
        self.assertEqual(self._report(self.esi).out_of, 2)

    def test_already_left_drops_off_and_can_be_given_one(self):
        self._calculate()
        self.assertEqual(self._report(self.esi).out_of, 2)
        TermReport.objects.filter(student=self.yaw).update(class_teacher_remark='Hard working')

        self._leave()
        self.assertEqual(self._report_list()[0], {self.esi.pk})
        self.assertTrue(self._out_of_date())
        self._calculate()
        self.assertEqual(self._report(self.esi).out_of, 1)
        yaw = self._report(self.yaw)
        self.assertEqual((yaw.position, yaw.out_of, yaw.class_teacher_remark), (None, None, 'Hard working'))

        response = self._give(True, **{'from': 'reports'})
        self.assertTrue(json.loads(response['HX-Trigger'])['refreshReports'])
        self.assertEqual(self._report_list()[0], {self.esi.pk, self.yaw.pk})
        self._calculate()
        self.assertEqual(self._report(self.yaw).out_of, 2)

        self._give(False)
        self.assertEqual(self._report_list()[0], {self.esi.pk})

    def test_left_after_the_term_ended_keeps_its_report_card(self):
        self._leave(last_day='2025-12-22')
        self._calculate()

        self.assertEqual(self._report_list()[0], {self.esi.pk, self.yaw.pk})
        self.assertEqual(self._report(self.esi).out_of, 2)

    def test_left_on_the_last_day_of_term_keeps_its_report_card(self):
        self._leave(last_day='2025-12-19')

        self.assertEqual(self._report_list()[0], {self.esi.pk, self.yaw.pk})

    def test_report_card_page_says_why_there_is_none(self):
        self._leave()

        response = self.client.get(reverse('gradebook:student_report', args=[self.yaw.pk]))
        self.assertContains(response, 'No report card for First Term')
        self.assertContains(response, 'left the school on 20 Oct 2025')
        response = self.client.get(reverse('gradebook:download_report_pdf', args=[self.yaw.pk]))
        self.assertEqual(response.status_code, 302)

        self._give(True)
        response = self.client.get(reverse('gradebook:student_report', args=[self.yaw.pk]))
        self.assertNotContains(response, 'No report card for First Term')

    def test_bulk_approve_leaves_them_out(self):
        self._calculate()
        self._leave()

        self.client.post(reverse('gradebook:bulk_approve_reports', args=[self.b4.pk]), HTTP_HX_REQUEST='true')

        self.assertTrue(self._report(self.esi).head_teacher_approved)
        self.assertFalse(self._report(self.yaw).head_teacher_approved)

    def test_readmitting_clears_the_choice(self):
        self._leave(report_card=True)
        self.assertTrue(self._report(self.yaw).report_card_on_leaving)

        self.client.post(
            reverse('students:student_readmit', args=[self.yaw.pk]), {'class_id': self.b4.pk},
            HTTP_HX_REQUEST='true',
        )

        self.assertFalse(self._report(self.yaw).report_card_on_leaving)
        self.assertEqual(self._report_list()[0], {self.esi.pk, self.yaw.pk})

    def test_student_page_offers_to_change_it(self):
        self._leave()
        detail = reverse('students:student_detail', args=[self.yaw.pk])

        response = self.client.get(detail)
        self.assertContains(response, 'during First Term')
        self.assertContains(response, 'no report card or position for it')
        self.assertContains(response, 'Give one')

        self._give(True)
        self.assertContains(self.client.get(detail), "Don't give one")


class MarksAfterLeavingTests(LeaverTestCase):

    def test_no_new_mark_after_their_last_day(self):
        self._leave()

        trigger = self._mark(self.yaw, self.maths_exam, '60')
        self.assertIn('scoreError', trigger)
        self.assertIn('Yaw left on 20 Oct', json.dumps(trigger))
        self.assertFalse(Score.objects.filter(student=self.yaw, assignment=self.maths_exam).exists())

        # Before they left: still changeable
        self.assertNotIn('scoreError', self._mark(self.yaw, self.maths_test, '90'))

    def test_a_mark_entered_after_they_left_can_be_cleared(self):
        self._mark(self.yaw, self.maths_exam, '60')
        self._leave()

        self.assertNotIn('scoreError', self._mark(self.yaw, self.maths_exam, ''))
        score = Score.objects.filter(student=self.yaw, assignment=self.maths_exam).first()
        self.assertTrue(score is None or score.points is None)

    def test_score_sheet_marks_them(self):
        self._mark(self.yaw, self.maths_exam, '60')  # entered by mistake, then he leaves
        self._leave()
        students = [self.yaw, self.esi]
        assignments = list(Assignment.objects.filter(class_assigned=self.b4, subject=self.maths, term=self.term))

        sheet = build_score_sheet(self.maths, assignments, students, class_obj=self.b4, term=self.term)

        yaw = sheet['rows'][0]
        self.assertEqual(yaw['last_day'], date(2025, 10, 20))
        cells = {c['test'].name: c for g in yaw['groups'] for c in g['cells']}
        self.assertFalse(cells['Test 1']['after_left'])
        self.assertTrue(cells['Exam']['after_left'])  # flagged: entered after he left
        self.assertEqual((sheet['missing'], sheet['expected']), (0, 3))

    def test_tests_after_they_left_are_not_missing(self):
        self._leave()
        students = [self.yaw, self.esi]
        assignments = list(Assignment.objects.filter(class_assigned=self.b4, subject=self.maths, term=self.term))

        sheet = build_score_sheet(self.maths, assignments, students, class_obj=self.b4, term=self.term)

        self.assertEqual((sheet['missing'], sheet['expected']), (0, 3))
        exam = next(item for item in sheet['by_test'] if item['test'].name == 'Exam')
        self.assertEqual([m['student'] for m in exam['marks']], [self.esi])

        row = next(r for r in marking_grid(self.term)['rows'] if r['class'] == self.b4)
        maths = next(c for c in row['cells'] if c and c['subject'] == self.maths)
        self.assertEqual((maths['entered'], maths['expected']), (3, 3))


class RecordLeavingEasyToFindTests(LeaverTestCase):

    def test_edit_page_and_student_page_offer_record_leaving(self):
        leave_url = reverse('students:student_leave', args=[self.yaw.pk])
        self.assertContains(self.client.get(reverse('students:student_edit', args=[self.yaw.pk])), leave_url)
        self.assertContains(self.client.get(reverse('students:student_detail', args=[self.yaw.pk])), leave_url)

        self._leave()
        readmit_url = reverse('students:student_readmit', args=[self.yaw.pk])
        response = self.client.get(reverse('students:student_edit', args=[self.yaw.pk]))
        self.assertContains(response, readmit_url)
        self.assertNotContains(response, leave_url)
