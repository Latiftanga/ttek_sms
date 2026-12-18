"""
Assessment categories by class level (category sets):
docs/plans/assessment-category-sets.md.

The fixture (ReviewFixTestCase): this term is First Term 2025/2026; Basic 4
has Maths and English exams in the "Exam" category (100%), and an exam last
term. Here Creche 1 gets its own set, "Early years": Class Work 40 +
Observation 60.
"""
import json
from datetime import date
from decimal import Decimal

from django.urls import reverse

from academics.models import Class, ClassSubject, StudentSubjectEnrollment
from students.models import Enrollment, Student

from .categories import categories_for, describe_levels, outside_set, set_for, set_for_level
from .models import (
    AssessmentCategory, AssessmentCategorySet, Assignment, CategorySetLevel, Score, SubjectTermGrade,
)
from .tests import ReviewFixTestCase


class CategorySetTestCase(ReviewFixTestCase):

    def setUp(self):
        super().setUp()
        self.default_set = AssessmentCategorySet.default()
        self.creche = Class.objects.create(level_type='creche', level_number=1, section='A', is_active=True)
        self.early = AssessmentCategorySet.objects.create(name='Early years', order=1)
        CategorySetLevel.objects.create(category_set=self.early, level_type='creche', level_number=1)
        self.class_work = AssessmentCategory.objects.create(
            category_set=self.early, name='Class Work', short_name='CW', percentage=40,
            category_type=AssessmentCategory.FORMATIVE, order=1,
        )
        self.observation = AssessmentCategory.objects.create(
            category_set=self.early, name='Observation', short_name='OB', percentage=60,
            category_type=AssessmentCategory.FORMATIVE, order=2,
        )
        self.cs_creche = ClassSubject.objects.create(class_assigned=self.creche, subject=self.maths, teacher=self.teacher)
        self.abena = Student.objects.create(
            first_name='Abena', last_name='Asare', admission_number='S-3', date_of_birth=date(2022, 2, 1),
            admission_date=date(2025, 9, 1), current_class=self.creche, status=Student.Status.ACTIVE,
        )
        Enrollment.objects.create(
            student=self.abena, academic_year=self.this_year, class_assigned=self.creche,
            status=Enrollment.Status.ACTIVE, entry_date=self.this_year.start_date,
        )
        StudentSubjectEnrollment.objects.update_or_create(
            student=self.abena, class_subject=self.cs_creche, defaults={'is_active': True},
        )

    def _assessment(self, category, klass=None, term=None, name='Work', day=date(2025, 10, 1), marks=10):
        return Assignment.objects.create(
            class_assigned=klass or self.creche, assessment_category=category, subject=self.maths,
            term=term or self.term, name=name, points_possible=marks, date=day,
        )

    def _add(self, category, klass=None):
        return self.client.post(reverse('gradebook:assignment_create'), {
            'class_id': (klass or self.creche).pk, 'subject_id': self.maths.pk, 'category_id': category.pk,
            'date': '2025-10-01', 'points_possible': '10', 'inline': '1',
        }, HTTP_HX_REQUEST='true')


class WhichCategoriesTests(CategorySetTestCase):

    def test_existing_categories_are_in_the_default_set(self):
        self.assertEqual(self.exam.category_set, self.default_set)
        self.assertEqual(self.default_set.name, 'All classes')
        # Made without saying: the default set, as seed scripts and old code do
        made = AssessmentCategory.objects.create(name='Project', short_name='PJ', percentage=0)
        self.assertEqual(made.category_set, self.default_set)

    def test_each_level_uses_its_set(self):
        self.assertEqual(categories_for(self.creche, self.term), [self.class_work, self.observation])
        self.assertEqual(categories_for(self.b4, self.term), [self.exam])

    def test_a_new_class_takes_its_levels_set_and_other_levels_the_default(self):
        another = Class.objects.create(level_type='creche', level_number=1, section='B', is_active=True)
        self.assertEqual(set_for(another, self.term), self.early)
        nursery = Class.objects.create(level_type='nursery', level_number=1, section='A', is_active=True)
        self.assertEqual(set_for(nursery, self.term), self.default_set)

    def test_class_with_marks_keeps_its_set_when_its_level_moves(self):
        work = self._assessment(self.class_work)
        Score.objects.create(student=self.abena, assignment=work, points=5)
        CategorySetLevel.objects.filter(level_type='creche').delete()  # Creche 1 back to the default
        self.assertEqual(set_for_level('creche', 1), self.default_set)
        self.assertEqual(set_for(self.creche, self.term), self.early)  # this term: its assessments' set
        self.assertEqual(set_for(self.creche, self.later_term), self.default_set)  # next term: the level's
        empty = Class.objects.create(level_type='creche', level_number=1, section='B', is_active=True)
        self.assertEqual(set_for(empty, self.term), self.default_set)  # nothing yet: switches at once

    def test_earlier_term_keeps_its_categories_after_its_level_moves(self):
        Score.objects.create(student=self.kofi, assignment=self.past_assignment, points=60)  # B4 last year
        CategorySetLevel.objects.create(category_set=self.early, level_type='basic', level_number=4)
        self.assertEqual(set_for(self.b4, self.past_term), self.default_set)
        self.assertEqual(categories_for(self.b4, self.past_term), [self.exam])

    def test_retired_category_with_assessments_still_listed_for_that_class(self):
        self._assessment(self.observation)
        AssessmentCategory.objects.filter(pk=self.observation.pk).update(is_active=False)
        self.assertEqual(categories_for(self.creche, self.term), [self.class_work, self.observation])
        other = Class.objects.create(level_type='creche', level_number=1, section='B', is_active=True)
        self.assertEqual(categories_for(other, self.term), [self.class_work])

    def test_levels_described_compactly(self):
        self.assertEqual(
            describe_levels([('basic', 2), ('creche', 1), ('basic', 1), ('basic', 3), ('kg', 2)]),
            'Creche 1, KG 2, Basic 1–3',
        )


class AssessmentsStayInTheClassSetTests(CategorySetTestCase):

    def test_add_offers_and_accepts_only_the_class_categories(self):
        sheet = self.client.get(reverse('gradebook:score_entry_form', args=[self.creche.pk, self.maths.pk]))
        self.assertContains(sheet, 'Class Work')
        self.assertContains(sheet, 'Observation')
        self.assertNotContains(sheet, 'aria-label="Add an assessment to Exam"')

        response = self._add(self.exam)
        self.assertIn("isn't one of", json.loads(response['HX-Trigger'])['showToast']['message'])
        self.assertFalse(Assignment.objects.filter(class_assigned=self.creche).exists())

        self._add(self.class_work)
        self.assertTrue(Assignment.objects.filter(class_assigned=self.creche, assessment_category=self.class_work).exists())

    def test_moving_to_another_sets_category_is_refused(self):
        work = self._assessment(self.class_work)
        response = self.client.post(reverse('gradebook:assignment_edit', args=[work.pk]), {
            'category_id': self.exam.pk, 'inline': '1',
        }, HTTP_HX_REQUEST='true')
        self.assertIn("isn't one of", json.loads(response['HX-Trigger'])['showToast']['message'])
        work.refresh_from_db()
        self.assertEqual(work.assessment_category, self.class_work)

    def test_my_grading_shows_each_class_its_own_categories(self):
        self._login(self.teacher_user)
        data = {
            item['class'].pk: [c['category'].short_name for c in item['categories']]
            for item in self.client.get(reverse('core:my_grading')).context['class_data']
        }
        self.assertEqual(data[self.creche.pk], ['CW', 'OB'])
        self.assertEqual(data[self.b4.pk], ['EX'])

    def test_gradebook_home_says_how_each_set_makes_up_marks(self):
        page = self.client.get(reverse('gradebook:index'))
        self.assertContains(page, 'Creche 1:')
        self.assertContains(page, 'Class Work 40% + Observation 60%')
        self.assertContains(page, 'Basic 4–5:')
        self.assertNotContains(page, 'not 100%')


class CalculationPerSetTests(CategorySetTestCase):

    def test_each_class_totals_out_of_its_own_sets_weights(self):
        work = self._assessment(self.class_work, marks=10)
        seen = self._assessment(self.observation, name='Seen', marks=20)
        Score.objects.create(student=self.abena, assignment=work, points=5)    # 20 of 40
        Score.objects.create(student=self.abena, assignment=seen, points=20)   # 60 of 60
        response = self.client.post(reverse('gradebook:calculate_class', args=[self.creche.pk]), HTTP_HX_REQUEST='true')
        self.assertEqual(response.status_code, 204, response.content[:300])

        grade = SubjectTermGrade.objects.get(student=self.abena, subject=self.maths, term=self.term)
        self.assertEqual(grade.total_score, Decimal('80.00'))
        self.assertEqual(
            sorted(e['short_name'] for e in grade.category_scores.values()), ['CW', 'OB'],
        )

    def test_basic_4_unchanged_by_another_set(self):
        Score.objects.create(student=self.esi, assignment=self.maths_exam, points=85)
        self._calculate()
        grade = SubjectTermGrade.objects.get(student=self.esi, subject=self.maths, term=self.term)
        self.assertEqual(grade.total_score, Decimal('85.00'))
        self.assertEqual([e['short_name'] for e in grade.category_scores.values()], ['EX'])

    def test_retired_category_still_counts_with_two_sets_in_use(self):
        # Class Work retired after its test was given; Observation took its share
        work = self._assessment(self.class_work, marks=10)
        seen = self._assessment(self.observation, name='Seen', marks=10)
        Score.objects.create(student=self.abena, assignment=work, points=10)
        Score.objects.create(student=self.abena, assignment=seen, points=5)
        AssessmentCategory.objects.filter(pk=self.class_work.pk).update(is_active=False)
        self.client.post(reverse('gradebook:calculate_class', args=[self.creche.pk]), HTTP_HX_REQUEST='true')
        grade = SubjectTermGrade.objects.get(student=self.abena, subject=self.maths, term=self.term)
        self.assertEqual(grade.total_score, Decimal('70.00'))  # 40 + 30, Basic 4's Exam not counted in

    def test_student_moved_between_streams_keeps_marks_from_the_old_one(self):
        stream_b = Class.objects.create(level_type='creche', level_number=1, section='B', is_active=True)
        work = self._assessment(self.class_work, marks=10)          # given in Creche 1A
        Score.objects.create(student=self.abena, assignment=work, points=10)
        self._assessment(self.observation, klass=stream_b, name='Seen', marks=10)
        self.assertEqual(set_for(stream_b, self.term), self.early)
        grade, _ = SubjectTermGrade.objects.get_or_create(student=self.abena, subject=self.maths, term=self.term)
        grade.calculate_scores()
        self.assertEqual(grade.total_score, Decimal('40.00'))

    def test_set_with_no_exam_has_no_exam_column(self):
        from .utils import build_result_columns
        work = self._assessment(self.class_work)
        Score.objects.create(student=self.abena, assignment=work, points=10)
        self.client.post(reverse('gradebook:calculate_class', args=[self.creche.pk]), HTTP_HX_REQUEST='true')
        grades = SubjectTermGrade.objects.filter(student=self.abena, term=self.term)
        self.assertEqual([c.short_name for c in build_result_columns(grades, 'class_exam')], ['Class Score'])


class CategorySettingsTests(CategorySetTestCase):

    def _category(self, category_set, name, short, weight, kind='CLASS_SCORE', **extra):
        data = {'set': category_set.pk, 'name': name, 'short_name': short, 'percentage': weight,
                'category_type': kind, 'tests': 'many'}
        data.update(extra)
        return self.client.post(reverse('gradebook:category_create'), data)

    def test_weights_add_up_per_set(self):
        # Both sets are at 100; more in one set is refused, whatever the other has
        response = self._category(self.early, 'Project', 'PJ', 10)
        self.assertContains(response, 'more than 100')
        self.observation.percentage = 50
        self.observation.save()
        response = self._category(self.early, 'Project', 'PJ', 10)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(AssessmentCategory.objects.get(name='Project').category_set, self.early)

    def test_same_name_allowed_in_another_set_not_in_the_same(self):
        AssessmentCategory.objects.filter(pk=self.observation.pk).update(percentage=0)
        response = self._category(self.early, 'class work', 'CW2', 10)
        self.assertContains(response, 'already has a category called')
        response = self._category(self.default_set, 'Class Work', 'CW', 0)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(AssessmentCategory.objects.filter(name='Class Work').count(), 2)

    def test_settings_page_shows_each_set(self):
        page = self.client.get(reverse('gradebook:settings'))
        self.assertContains(page, 'Early years')
        self.assertContains(page, 'every class not in another set')
        self.assertContains(page, 'Another set of categories')

    def test_one_set_looks_as_before(self):
        CategorySetLevel.objects.all().delete()
        self.class_work.delete()
        self.observation.delete()
        self.early.delete()
        page = self.client.get(reverse('gradebook:settings'))
        self.assertContains(page, 'Use different categories for some classes')
        self.assertNotContains(page, 'every class not in another set')

    def test_new_set_takes_ticked_levels_and_says_who_keeps_theirs(self):
        CategorySetLevel.objects.all().delete()  # Creche back on the default set
        Score.objects.create(student=self.esi, assignment=self.maths_exam, points=70)  # B4 has marks
        response = self.client.post(reverse('gradebook:category_set_create'), {
            'name': 'Upper primary', 'levels': ['basic:4', 'basic:5'],
        }, HTTP_HX_REQUEST='true')
        self.assertEqual(response.status_code, 204)
        upper = AssessmentCategorySet.objects.get(name='Upper primary')
        self.assertEqual(set_for_level('basic', 5), upper)
        self.assertEqual(set_for(self.b5, self.term), upper)   # no assessments yet: at once
        self.assertEqual(set_for(self.b4, self.term), self.default_set)  # keeps its marked exams' set
        toast = json.loads(response['HX-Trigger'])['showToast']['message']
        self.assertIn('B4-A', toast)
        self.assertNotIn('B5-A', toast)

    def test_set_needs_a_name_and_levels(self):
        response = self.client.post(reverse('gradebook:category_set_create'), {'name': '', 'levels': ['basic:4']})
        self.assertContains(response, 'Give the set a name')
        response = self.client.post(reverse('gradebook:category_set_create'), {'name': 'Upper'})
        self.assertContains(response, 'Tick the class levels')
        response = self.client.post(reverse('gradebook:category_set_create'), {'name': 'early YEARS', 'levels': ['basic:4']})
        self.assertContains(response, 'already a set called')

    def test_unticking_a_level_returns_it_to_the_default(self):
        self.client.post(reverse('gradebook:category_set_edit', args=[self.early.pk]), {
            'name': 'Early years', 'levels': [],
        })
        # Nothing ticked: refused, levels kept
        self.assertEqual(set_for_level('creche', 1), self.early)
        Class.objects.create(level_type='nursery', level_number=1, section='A', is_active=True)
        self.client.post(reverse('gradebook:category_set_edit', args=[self.early.pk]), {
            'name': 'Early years', 'levels': ['nursery:1'],
        })
        self.assertEqual(set_for_level('creche', 1), self.default_set)
        self.assertEqual(set_for_level('nursery', 1), self.early)

    def test_delete_only_a_set_nobody_has_used(self):
        self.client.post(reverse('gradebook:category_set_delete', args=[self.default_set.pk]), HTTP_HX_REQUEST='true')
        self.assertTrue(AssessmentCategorySet.objects.filter(pk=self.default_set.pk).exists())

        self._assessment(self.class_work)
        self.client.post(reverse('gradebook:category_set_delete', args=[self.early.pk]), HTTP_HX_REQUEST='true')
        self.assertTrue(AssessmentCategorySet.objects.filter(pk=self.early.pk).exists())

        Assignment.objects.filter(class_assigned=self.creche).delete()
        self.client.post(reverse('gradebook:category_set_delete', args=[self.early.pk]), HTTP_HX_REQUEST='true')
        self.assertFalse(AssessmentCategorySet.objects.filter(pk=self.early.pk).exists())
        self.assertFalse(AssessmentCategory.objects.filter(name='Class Work').exists())
        self.assertEqual(set_for_level('creche', 1), self.default_set)

    def test_preset_fills_an_empty_set(self):
        empty = AssessmentCategorySet.objects.create(name='JHS', order=2)
        self.client.post(reverse('gradebook:category_preset'), {'preset': 'ca_exam', 'set': empty.pk}, HTTP_HX_REQUEST='true')
        self.assertEqual(sorted(empty.categories.values_list('short_name', flat=True)), ['CA', 'EXAM'])
        # Not into a set that has categories
        self.client.post(reverse('gradebook:category_preset'), {'preset': 'ca_exam', 'set': self.early.pk}, HTTP_HX_REQUEST='true')
        self.assertEqual(self.early.categories.count(), 2)

    def test_moving_a_category_stays_within_its_set(self):
        self.client.post(reverse('gradebook:category_move', args=[self.observation.pk, 'up']), HTTP_HX_REQUEST='true')
        self.assertEqual(categories_for(self.creche, self.term), [self.observation, self.class_work])
        self.exam.refresh_from_db()
        self.assertEqual(categories_for(self.b4, self.term), [self.exam])


class OtherClassesAssessmentsTests(CategorySetTestCase):
    """
    A grade counts only the student's own assessments: their class's, and
    any they have a mark in. Calculations fetch a subject's assessments
    across the school, and another class's put an empty "-" column for its
    category on this class's report cards (Project Work on Creche reports).
    """

    def setUp(self):
        super().setUp()
        self.stream_b = Class.objects.create(level_type='creche', level_number=1, section='B', is_active=True)
        self.work = self._assessment(self.class_work)
        Score.objects.create(student=self.abena, assignment=self.work, points=10)
        self._assessment(self.observation, klass=self.stream_b, name='Seen')  # Creche 1B's, not hers

    def _columns(self):
        grade = SubjectTermGrade.objects.get(student=self.abena, subject=self.maths, term=self.term)
        return sorted(e['short_name'] for e in grade.category_scores.values())

    def test_calculate_grades_leaves_out_another_class_category(self):
        response = self.client.post(reverse('gradebook:calculate_class', args=[self.creche.pk]), HTTP_HX_REQUEST='true')
        self.assertEqual(response.status_code, 204, response.content[:300])
        self.assertEqual(self._columns(), ['CW'])

    def test_recalculation_after_a_mark_leaves_it_out_too(self):
        Score.objects.filter(student=self.abena).delete()
        response = self.client.post(reverse('gradebook:score_save'), {
            'student_id': self.abena.pk, 'assignment_id': self.work.pk, 'points': '8',
        }, HTTP_HX_REQUEST='true')
        self.assertNotIn('scoreError', response.get('HX-Trigger', ''))
        self.assertEqual(self._columns(), ['CW'])
        grade = SubjectTermGrade.objects.get(student=self.abena, subject=self.maths, term=self.term)
        grade.calculate_scores()
        self.assertEqual(sorted(e['short_name'] for e in grade.category_scores.values()), ['CW'])

    def test_own_class_assessment_not_marked_for_her_still_shows_as_a_dash(self):
        self._assessment(self.observation, name='Seen here')
        self.client.post(reverse('gradebook:calculate_class', args=[self.creche.pk]), HTTP_HX_REQUEST='true')
        self.assertEqual(self._columns(), ['CW', 'OB'])
        grade = SubjectTermGrade.objects.get(student=self.abena, subject=self.maths, term=self.term)
        self.assertIsNone(grade.category_scores[str(self.observation.pk)]['score'])

    def test_marks_from_a_class_she_left_mid_term_still_count(self):
        seen = Assignment.objects.get(class_assigned=self.stream_b)
        Score.objects.create(student=self.abena, assignment=seen, points=5)
        self.client.post(reverse('gradebook:calculate_class', args=[self.creche.pk]), HTTP_HX_REQUEST='true')
        self.assertEqual(self._columns(), ['CW', 'OB'])
        grade = SubjectTermGrade.objects.get(student=self.abena, subject=self.maths, term=self.term)
        self.assertEqual(grade.total_score, Decimal('70.00'))  # 40 + 30


class UnmarkedAssessmentsDontHoldAClassTests(CategorySetTestCase):
    """
    Only marks keep a class on a set when its level moves. A school that sets
    up a level's categories after teachers have created the term's
    assessments, but before marks, switches at once; the empty assessments
    left in the old set are shown apart, take no marks and don't count,
    until an admin moves them into the class's categories or deletes them.
    """

    def setUp(self):
        super().setUp()
        # Made in the old set before Creche 1 had its own: no marks yet
        self.leftover = self._assessment(self.exam, name='Old exam')

    def test_class_with_only_unmarked_assessments_switches_at_once(self):
        self.assertEqual(set_for(self.creche, self.term), self.early)
        self.assertTrue(outside_set(self.leftover))
        self.assertEqual(categories_for(self.creche, self.term), [self.class_work, self.observation])

    def test_toast_names_only_classes_with_marks(self):
        CategorySetLevel.objects.all().delete()
        response = self.client.post(reverse('gradebook:category_set_edit', args=[self.early.pk]), {
            'name': 'Early years', 'levels': ['creche:1', 'basic:4'],
        }, HTTP_HX_REQUEST='true')
        self.assertEqual(response.status_code, 204)
        self.assertEqual(set_for(self.b4, self.term), self.early)  # B4's exams have no marks
        self.assertNotIn('showToast', json.loads(response['HX-Trigger']))

    def test_score_sheet_shows_them_apart_without_mark_entry(self):
        sheet = self.client.get(reverse('gradebook:score_entry_form', args=[self.creche.pk, self.maths.pk]))
        self.assertContains(sheet, 'Old exam')
        self.assertContains(sheet, "not this class's · move or delete")
        groups = {g['category'].pk: g for g in sheet.context['sheet']['groups']}
        self.assertTrue(groups[self.exam.pk]['other_set'])
        self.assertFalse(groups[self.class_work.pk]['other_set'])
        self.assertEqual(sheet.context['sheet']['missing'], 0)
        self.assertEqual(sheet.context['sheet']['by_test'], [])

    def test_marks_refused_until_moved(self):
        response = self.client.post(reverse('gradebook:score_save'), {
            'student_id': self.abena.pk, 'assignment_id': self.leftover.pk, 'points': '8',
        }, HTTP_HX_REQUEST='true')
        self.assertIn('no longer uses', response.get('HX-Trigger', ''))
        self.assertFalse(Score.objects.filter(assignment=self.leftover).exists())

        # An admin moves it into one of the class's categories: then it takes marks
        response = self.client.post(reverse('gradebook:assignment_edit', args=[self.leftover.pk]), {
            'category_id': self.observation.pk, 'inline': '1',
        }, HTTP_HX_REQUEST='true')
        self.leftover.refresh_from_db()
        self.assertEqual(self.leftover.assessment_category, self.observation)
        response = self.client.post(reverse('gradebook:score_save'), {
            'student_id': self.abena.pk, 'assignment_id': self.leftover.pk, 'points': '8',
        }, HTTP_HX_REQUEST='true')
        self.assertNotIn('scoreError', response.get('HX-Trigger', ''))
        self.assertTrue(Score.objects.filter(assignment=self.leftover, points=8).exists())

    def test_move_form_offers_its_own_category_marked_as_not_this_class(self):
        from .views.scores import _category_options
        labels = [o['label'] for o in _category_options(self.creche, self.maths, self.term, moving=self.leftover)]
        self.assertIn("Exam (1) - not this class's", labels)
        self.assertEqual(labels[:2], ['Class Work', 'Observation'])

    def test_they_dont_count_in_grades(self):
        work = self._assessment(self.class_work)
        Score.objects.create(student=self.abena, assignment=work, points=10)
        self.client.post(reverse('gradebook:calculate_class', args=[self.creche.pk]), HTTP_HX_REQUEST='true')
        grade = SubjectTermGrade.objects.get(student=self.abena, subject=self.maths, term=self.term)
        self.assertEqual([e['short_name'] for e in grade.category_scores.values()], ['CW'])
        self.assertEqual(grade.total_score, Decimal('40.00'))

    def test_import_skips_them_and_says_so(self):
        # B4's level moves to Early years before any marks: its exams are left over
        CategorySetLevel.objects.create(category_set=self.early, level_type='basic', level_number=4)
        self._login(self.teacher_user)
        session = self.client.session
        session[f'import_scores_{self.b4.pk}_{self.maths.pk}'] = json.dumps([
            {'student_id': self.esi.pk, 'scores': [{'assignment_id': str(self.maths_exam.pk), 'value': 60}]},
        ])
        session.save()
        response = self.client.post(reverse('core:import_scores_confirm', args=[self.b4.pk, self.maths.pk]))
        self.assertContains(response, 'no longer uses')
        self.assertFalse(Score.objects.filter(assignment=self.maths_exam).exists())
