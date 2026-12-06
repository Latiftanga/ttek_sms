"""
Find students whose yearly class record (Enrollment) disagrees with the class
they're in, which makes promotion list them in the wrong class or not at all.

Read-only unless --fix is given; --fix only repairs what has one right
answer (records that didn't follow a change of class, or are missing) and
reports the rest for a person to decide.

    python manage.py check_enrollments                 # every school
    python manage.py check_enrollments --schema demo
    python manage.py check_enrollments --fix
"""
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import F
from django_tenants.utils import get_tenant_model, schema_context

from core.models import AcademicYear
from students.models import IN_SCHOOL_STATUSES, Enrollment, Student


class Command(BaseCommand):
    help = "Report (and with --fix, repair) class records that disagree with students' classes."

    def add_arguments(self, parser):
        parser.add_argument('--schema', help='Only check this school (schema name).')
        parser.add_argument('--fix', action='store_true', help='Repair records that have one right answer.')

    def handle(self, *args, schema=None, fix=False, **options):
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
        self._section('Removed from their class - put them in a class or mark them Withdrawn', [
            f'{e.student.full_name}: last in {e.class_assigned.name}' for e in no_class
        ])
        self._section('Never promoted out of an earlier year - switch back to that year to promote them', [
            f'{e.student.full_name}: {e.class_assigned.name}, {e.academic_year}' for e in stranded
        ])

        if not (moved or missing or no_class or stranded):
            self.stdout.write(self.style.SUCCESS('  OK'))
            return
        if fix and (moved or missing):
            with transaction.atomic():
                for student in [e.student for e in moved] + missing:
                    Enrollment.sync_with_current_class(student)
            self.stdout.write(self.style.SUCCESS(f'  Fixed {len(moved) + len(missing)} record(s).'))
        elif moved or missing:
            self.stdout.write('  Run again with --fix to repair the fixable ones.')

    def _section(self, title, lines):
        if not lines:
            return
        self.stdout.write(self.style.WARNING(f'  {title}: {len(lines)}'))
        for line in lines:
            self.stdout.write(f'    - {line}')
