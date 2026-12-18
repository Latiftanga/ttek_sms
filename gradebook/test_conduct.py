"""
Report cards show one "Conduct and Attitude" rating instead of separate
Conduct and Attitude rows; migration 0030 merged the attitude already
entered into conduct.
"""
import importlib

from django.apps import apps
from django.urls import reverse

from academics.models import Class

from .models import TermReport
from .tests import ReviewFixTestCase


class ConductAndAttitudeTests(ReviewFixTestCase):

    def test_report_card_shows_one_conduct_and_attitude_row(self):
        TermReport.objects.create(student=self.esi, term=self.term, out_of=1, conduct_rating='Very good, hardworking')
        page = self.client.get(reverse('gradebook:report_card_print', args=[self.esi.pk]))
        self.assertContains(page, 'Conduct and Attitude:')
        self.assertContains(page, 'Very good, hardworking')
        self.assertNotContains(page, '>Attitude:</td>')
        self.assertNotContains(page, '>Conduct:</td>')

    def test_remarks_page_has_one_field_saving_conduct(self):
        page = self.client.get(reverse('gradebook:bulk_remarks', args=[self.b4.pk]))
        self.assertContains(page, 'Conduct and Attitude')
        self.assertNotContains(page, '"field": "attitude_rating"')

        long_value = 'Respectful and calm in class; ' * 5  # over the old 100 characters
        Class.objects.filter(pk=self.b4.pk).update(class_teacher=self.teacher)
        response = self.client.post(reverse('gradebook:bulk_remark_save'), {
            'student_id': self.esi.pk, 'field': 'conduct_rating', 'value': long_value,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(TermReport.objects.get(student=self.esi, term=self.term).conduct_rating, long_value.strip())

        response = self.client.post(reverse('gradebook:bulk_remark_save'), {
            'student_id': self.esi.pk, 'field': 'attitude_rating', 'value': 'Good',
        })
        self.assertEqual(response.status_code, 400)

    def test_interest_is_labelled_talent_area(self):
        TermReport.objects.create(student=self.esi, term=self.term, out_of=1, interest_rating='Football')
        card = self.client.get(reverse('gradebook:report_card_print', args=[self.esi.pk]))
        self.assertContains(card, 'Talent Area:')
        self.assertContains(card, 'Football')
        self.assertNotContains(card, '>Interest:</td>')

        remarks = self.client.get(reverse('gradebook:bulk_remarks', args=[self.b4.pk]))
        self.assertContains(remarks, '>Talent Area</span>')
        self.assertContains(remarks, 'value="Football"')
        self.assertNotContains(remarks, '>Interest</span>')

    def test_migration_merges_attitude_into_conduct(self):
        merge = importlib.import_module('gradebook.migrations.0030_merge_conduct_and_attitude').merge
        cases = {
            ('Very Good', 'Hardworking'): 'Very Good, Hardworking',
            ('', 'Good'): 'Good',
            ('Good', 'good'): 'Good',
            ('Excellent', ''): 'Excellent',
        }
        reports = {}
        for (conduct, attitude), _ in cases.items():
            term = self.term if not reports else self.past_term if len(reports) == 1 else self.later_term
            student = self.esi if len(reports) < 3 else self.kofi
            reports[(conduct, attitude)] = TermReport.objects.create(
                student=student, term=term, out_of=1, conduct_rating=conduct, attitude_rating=attitude,
            )
        merge(apps, None)
        for key, expected in cases.items():
            report = TermReport.objects.get(pk=reports[key].pk)
            self.assertEqual((report.conduct_rating, report.attitude_rating), (expected, ''), key)
