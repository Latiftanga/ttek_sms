"""
Find students whose yearly class record (Enrollment) disagrees with the class
they're in, which makes promotion list them in the wrong class or not at all.

Read-only unless --fix is given; --fix only repairs what has one right
answer (records that didn't follow a change of class, or are missing) and
reports the rest for a person to decide.

    python manage.py check_enrollments                 # every school
    python manage.py check_enrollments --schema demo
    python manage.py check_enrollments --fix
    python manage.py check_enrollments --pre-constraint   # also what would block release B

--pre-constraint also lists records that would break the dated-records
constraint (docs/plans/enrollment-dates.md, release B): missing dates or
types, a student in two classes at once, dates outside the record's year.
Release B's migration refuses to run while any remain.
"""
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import F
from django_tenants.utils import get_tenant_model, schema_context

from core.models import AcademicYear
from students import enrollment as records
from students.models import IN_SCHOOL_STATUSES, Enrollment, Student


class Command(BaseCommand):
    help = "Report (and with --fix, repair) class records that disagree with students' classes."

    def add_arguments(self, parser):
        parser.add_argument('--schema', help='Only check this school (schema name).')
        parser.add_argument('--fix', action='store_true', help='Repair records that have one right answer.')
        parser.add_argument(
            '--pre-constraint', action='store_true',
            help='Also list records that would block the no-overlap constraint (release B).',
        )

    def handle(self, *args, schema=None, fix=False, pre_constraint=False, **options):
        self.pre_constraint = pre_constraint
        schools = get_tenant_model().objects.exclude(schema_name='public')
        if schema:
            schools = schools.filter(schema_name=schema)
        for school in schools.order_by('schema_name'):
            with schema_context(school.schema_name):
                self._check_school(school, fix)

    def _check_school(self, school, fix):
        self.stdout.write(self.style.MIGRATE_HEADING(f'\n{school.name} ({school.schema_name})'))
        current_year = AcademicYear.objects.filter(is_current=True).first()
        if current_year is None:
            self.stdout.write('  No current academic year - skipped.')
            return

        in_school = Student.objects.filter(status__in=IN_SCHOOL_STATUSES)
        waiting = Enrollment.objects.filter(
            academic_year=current_year, status=Enrollment.Status.ACTIVE, student__in=in_school,
        ).select_related('student__current_class', 'class_assigned')

        moved = [e for e in waiting.exclude(student__current_class=None)
                 .exclude(student__current_class=F('class_assigned'))]
        no_class = list(waiting.filter(student__current_class=None))
        missing = list(
            in_school.exclude(current_class=None)
            .exclude(enrollments__academic_year__start_date__gte=current_year.start_date)
            .select_related('current_class')
        )
        # At school with a class, records for this year, but none still open:
        # left out of attendance sheets, class lists and billing.
        missing_pks = {student.pk for student in missing}
        closed_off = [
            student for student in
            in_school.exclude(current_class=None)
            .exclude(enrollments__exit_type__isnull=True)
            .filter(enrollments__academic_year__start_date__gte=current_year.start_date)
            .distinct().select_related('current_class')
            if student.pk not in missing_pks
        ]
        stranded = list(
            Enrollment.objects.filter(
                academic_year__start_date__lt=current_year.start_date,
                status=Enrollment.Status.ACTIVE, student__in=in_school,
            ).select_related('student', 'class_assigned', 'academic_year')
        )

        self._section('Record still in an old class after a change of class (fixable)', [
            f'{e.student.full_name}: record says {e.class_assigned.name}, '
            f'in {e.student.current_class.name}' for e in moved
        ])
        self._section(f'No record for {current_year} (fixable)', [
            f'{s.full_name}: in {s.current_class.name}' for s in missing
        ])
        self._section('At school, but their record is closed - missing from class lists (fixable)', [
            f'{s.full_name}: in {s.current_class.name}' for s in closed_off
        ])
        self._section('Removed from their class - put them in a class or mark them Withdrawn', [
            f'{e.student.full_name}: last in {e.class_assigned.name}' for e in no_class
        ])
        self._section('Never promoted out of an earlier year - switch back to that year to promote them', [
            f'{e.student.full_name}: {e.class_assigned.name}, {e.academic_year}' for e in stranded
        ])

        blocking = self._constraint_problems() if self.pre_constraint else []
        self._section('Would block the dated-records constraint (release B)', blocking)

        if not (moved or missing or closed_off or no_class or stranded or blocking):
            self.stdout.write(self.style.SUCCESS('  OK'))
            return
        if fix and (moved or missing or closed_off):
            with transaction.atomic():
                for student in [e.student for e in moved] + missing:
                    Enrollment.sync_with_current_class(student)
                for student in closed_off:
                    records.readmit(student)
            fixed = len(moved) + len(missing) + len(closed_off)
            self.stdout.write(self.style.SUCCESS(f'  Fixed {fixed} record(s).'))
        elif moved or missing or closed_off:
            self.stdout.write('  Run again with --fix to repair the fixable ones.')

    def _constraint_problems(self):
        """Records that break the rules release B enforces, one line each."""
        problems = []
        by_student = defaultdict(list)
        records = Enrollment.objects.select_related('student', 'academic_year').order_by('entry_date')
        for e in records:
            who = f'{e.student.full_name} ({e.class_name or e.class_assigned_id}, {e.academic_year})'
            if e.entry_date is None or e.entry_type is None:
                problems.append(f'{who}: no entry date or type')
                continue
            if (e.exit_date is None) != (e.exit_type is None):
                problems.append(f'{who}: exit date and exit type disagree')
            if e.exit_date is not None and e.exit_date <= e.entry_date:
                problems.append(f'{who}: leaves on or before the day they joined')
            year = e.academic_year
            if not (year.start_date <= e.entry_date <= year.end_date):
                problems.append(f'{who}: joined {e.entry_date}, outside {year}')
            by_student[e.student_id].append(e)

        for student_records in by_student.values():
            open_ones = [e for e in student_records if e.exit_date is None]
            if len(open_ones) > 1:
                problems.append(
                    f'{open_ones[0].student.full_name}: {len(open_ones)} open records '
                    f'({", ".join(str(e.academic_year) for e in open_ones)})'
                )
            for earlier, later in zip(student_records, student_records[1:]):
                # Sorted by entry date: an earlier record must end by the
                # day the next one starts (an open one never does).
                if earlier.exit_date is None or earlier.exit_date > later.entry_date:
                    ends = 'is still open' if earlier.exit_date is None else f'ends {earlier.exit_date}'
                    problems.append(
                        f'{earlier.student.full_name}: {earlier.academic_year} record {ends}, '
                        f'after {later.academic_year} starts ({later.entry_date})'
                    )
        return problems

    def _section(self, title, lines):
        if not lines:
            return
        self.stdout.write(self.style.WARNING(f'  {title}: {len(lines)}'))
        for line in lines:
            self.stdout.write(f'    - {line}')
