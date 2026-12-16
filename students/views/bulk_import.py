import json
import io
from collections import defaultdict
from datetime import datetime

from django.core.cache import cache
from django.shortcuts import render, redirect
from django.http import HttpResponse, FileResponse
from django.db import transaction
from django.contrib import messages
import pandas as pd

from accounts.models import User
from academics.models import Class, ClassSubject, StudentSubjectEnrollment
from accounts.services import generate_temp_password, password_handover, queue_handover_email
from core.models import AcademicYear
from gradebook.utils import get_school_context
from students.models import Student, Enrollment, Guardian, StudentGuardian, House
from students.enrollment import default_entry_date
from .utils import (
    admin_required, parse_date, clean_value, normalize_phone_number,
)


# Files made with the old one-sheet template (snake_case headings such as
# first_name, guardian_phone, class_name) still import through the pandas
# path in bulk_import; new files use the two-sheet student form.

# Classes in the order a school goes through them, for the form's dropdown
LEVEL_ORDER = {'creche': 0, 'nursery': 1, 'kg': 2, 'basic': 3, 'shs': 4}

# Cap on rows returned by bulk_export in a single download, to bound memory use.
MAX_EXPORT_ROWS = 10_000


def _upload_screen(request, error=''):
    """The import window: download the form, fill it in, upload it; with a message if something went wrong."""
    return render(request, 'students/partials/modal_bulk_import.html', {'error': error})


def is_shs_school(school=None):
    """Check if school has SHS students."""
    if school is None:
        school_ctx = get_school_context()
        school = school_ctx.get('school')
    return school and school.education_system in ('shs', 'both')


def _is_student_form(file):
    """True for our two-sheet student form (Students + Guardians), else the old one-sheet template."""
    from openpyxl import load_workbook
    from students.import_reading import is_student_form

    try:
        names = load_workbook(file, read_only=True).sheetnames
    except Exception:
        return False
    finally:
        file.seek(0)
    return is_student_form(names)


def _check_student_form(request, file, shs_school):
    """Read and check the student form; keep the ready rows for the confirm step and show the preview."""
    from students.import_reading import FormError, Lookups, StudentChecks, label_key, check_form, read_form
    from students.import_template import student_label

    try:
        student_rows, guardian_rows = read_form(file)
    except FormError as exc:
        return _upload_screen(request, str(exc))
    if not student_rows:
        return _upload_screen(request, 'The Students sheet is empty: write one row for each child, then upload again.')
    relationships = {}
    for value, label in Guardian.Relationship.choices:
        relationships[value] = value
        relationships[str(label).lower()] = value
    checked = check_form(student_rows, guardian_rows, Lookups(
        classes={c.name: {'pk': c.pk, 'level_type': c.level_type} for c in Class.objects.filter(is_active=True)},
        relationships=relationships,
        blood_groups=set(Student.BloodGroup.values),
        existing_admissions=set(Student.objects.values_list('admission_number', flat=True)),
        existing_guardians={phone: (pk, name) for pk, phone, name in
                            Guardian.objects.values_list('pk', 'phone_number', 'full_name')},
        houses={h.name.lower(): h.pk for h in House.objects.all()} if shs_school else {},
        shs=shs_school,
        existing_students={
            label_key(student_label(first, middle, last, class_name))
            for first, middle, last, class_name in Student.objects.filter(current_class__isnull=False)
            .values_list('first_name', 'middle_name', 'last_name', 'current_class__name')
        },
        student_checks=StudentChecks.load(),
    ))
    cache_key = f'bulk_import_data:{request.user.pk}'
    cache.set(cache_key, json.dumps(checked.ready, default=str), 1800)  # 30 min TTL
    request.session['bulk_import_cache_key'] = cache_key
    request.session['bulk_import_is_shs'] = shs_school
    return render(request, 'students/partials/modal_bulk_preview.html', {
        'valid_rows': checked.ready,
        'all_errors': checked.problems,
        'warnings': checked.warnings,
        'notes': checked.notes,
        'guardian_count': checked.guardian_count,
        'student_form': True,
        'total_rows': len(student_rows),
        'valid_count': len(checked.ready),
        'error_count': len(checked.problems),
        'is_shs_school': shs_school,
    })


@admin_required
def bulk_import(request):
    """Handle bulk import of students from Excel/CSV."""
    school_ctx = get_school_context()
    school = school_ctx.get('school')
    shs_school = is_shs_school(school)

    if request.method == 'GET':
        return _upload_screen(request)

    # POST - process file
    if 'file' not in request.FILES:
        return _upload_screen(request, 'Please select a file to upload.')

    file = request.FILES['file']
    ext = file.name.split('.')[-1].lower()

    if ext not in ['xlsx', 'csv']:
        return _upload_screen(request, 'Only .xlsx and .csv files are supported.')

    if ext == 'xlsx' and _is_student_form(file):
        return _check_student_form(request, file, shs_school)

    try:
        # Read file
        if ext == 'xlsx':
            df = pd.read_excel(file, engine='openpyxl')
        else:
            df = pd.read_csv(file)

        if df.empty:
            return _upload_screen(request, 'The file is empty.')

        # Normalize column names
        df.columns = df.columns.str.strip().str.lower().str.replace(' ', '_')

        # Build lookups - use values_list for memory efficiency
        # Store class info with level_type for SHS detection
        class_map = {c.name: {'pk': c.pk, 'level_type': c.level_type} for c in Class.objects.filter(is_active=True)}
        guardian_map = dict(Guardian.objects.values_list('phone_number', 'pk'))
        existing_admissions = set(Student.objects.values_list('admission_number', flat=True))
        existing_emails = set(User.objects.values_list('email', flat=True))

        # SHS-specific lookups (house map needed if school has any SHS classes)
        house_map = {}
        if shs_school:
            house_map = {h.name.lower(): h.pk for h in House.objects.all()}

        # Admission dates and possible duplicates, as Add Student checks
        from students.import_reading import StudentChecks
        student_checks = StudentChecks.load()

        # Process rows
        all_errors = []
        warnings = []
        valid_rows = []

        for idx, row in df.iterrows():
            row_num = idx + 2  # Excel row number
            errors = []

            # Extract and clean values
            first_name = clean_value(row.get('first_name', ''))
            middle_name = clean_value(row.get('middle_name', ''))
            last_name = clean_value(row.get('last_name', ''))
            gender = clean_value(row.get('gender', '')).upper()
            guardian_name = clean_value(row.get('guardian_name', ''))
            guardian_phone = clean_value(row.get('guardian_phone', ''))
            guardian_email = clean_value(row.get('guardian_email', '')).lower()
            guardian_relationship = clean_value(row.get('guardian_relationship', 'guardian')).lower()
            admission_number = clean_value(row.get('admission_number', ''))
            class_name = clean_value(row.get('class_name', ''))
            blood_group = clean_value(row.get('blood_group', '')).upper()
            health_conditions = clean_value(row.get('health_conditions', ''))
            ghana_card_number = clean_value(row.get('ghana_card_number', ''))
            nhis_number = clean_value(row.get('nhis_number', ''))
            mother_tongue = clean_value(row.get('mother_tongue', ''))
            other_languages = clean_value(row.get('other_languages', ''))
            student_email = clean_value(row.get('student_email', '')).lower()

            # Parse dates
            date_of_birth = parse_date(row.get('date_of_birth'))
            admission_date = parse_date(row.get('admission_date'))

            # Normalize gender
            if gender in ['M', 'MALE']:
                gender = 'M'
            elif gender in ['F', 'FEMALE']:
                gender = 'F'
            else:
                gender = ''

            # Validate required fields
            if not first_name:
                errors.append('First name is required')
            if not last_name:
                errors.append('Last name is required')
            if clean_value(row.get('date_of_birth', '')) and not date_of_birth:
                errors.append('Date of birth is not a date')
            if not gender:
                errors.append('Gender must be M or F')
            if not guardian_name:
                errors.append('Guardian name is required')
            # Validate guardian relationship - falls back to 'guardian' when the
            # column is blank, but an unrecognized value is rejected rather than
            # silently stored, since it wouldn't match any Guardian.Relationship
            # choice and get_relationship_display() would just echo it back raw.
            if not guardian_relationship:
                guardian_relationship = Guardian.Relationship.GUARDIAN
            elif guardian_relationship not in Guardian.Relationship.values:
                valid_values = ', '.join(sorted(Guardian.Relationship.values))
                errors.append(f'Guardian relationship "{guardian_relationship}" is not valid (use: {valid_values})')
            # Validate guardian phone
            phone_valid, normalized_phone, phone_error = normalize_phone_number(guardian_phone)
            if not phone_valid:
                errors.append(phone_error)
            else:
                guardian_phone = normalized_phone  # Use normalized phone number
            if admission_number and admission_number in existing_admissions:
                errors.append(f'Admission number "{admission_number}" already exists')
            if clean_value(row.get('admission_date', '')) and not admission_date:
                errors.append('Admission date is not a date')
            elif student_checks.admission_error(admission_date):
                errors.append(student_checks.admission_error(admission_date))
            # Validate blood group - optional, but if given must be a recognized
            # value (same reasoning as guardian_relationship above).
            if blood_group and blood_group not in Student.BloodGroup.values:
                valid_values = ', '.join(sorted(Student.BloodGroup.values))
                errors.append(f'Blood group "{blood_group}" is not valid (use: {valid_values})')

            # Validate class
            class_pk = None
            class_is_shs = False
            if class_name and class_name in class_map:
                class_info = class_map[class_name]
                class_pk = class_info['pk']
                class_is_shs = class_info['level_type'] == 'shs'
            elif class_name:
                errors.append(f'Class "{class_name}" not found')

            # SHS-specific fields - only process if class is SHS level
            house_pk = None
            residence_type = ''
            if shs_school and class_is_shs:
                house_name = clean_value(row.get('house_name', '')).lower()
                residence_type = clean_value(row.get('residence_type', '')).lower()

                # Validate house (optional)
                if house_name:
                    if house_name in house_map:
                        house_pk = house_map[house_name]
                    else:
                        errors.append(f'House "{house_name}" not found')

                # Normalize residence_type (optional)
                if residence_type:
                    if residence_type in ['day', 'd']:
                        residence_type = 'day'
                    elif residence_type in ['boarding', 'b', 'boarder']:
                        residence_type = 'boarding'
                    else:
                        errors.append('Residence type must be "day" or "boarding"')

            # Validate student email (optional - for account creation)
            if student_email:
                if student_email in existing_emails:
                    errors.append(f'Email "{student_email}" already exists')
                elif '@' not in student_email:
                    errors.append(f'Invalid email format: "{student_email}"')
                else:
                    existing_emails.add(student_email)  # Track to prevent duplicates in same import

            # Look up existing guardian (defer creation to confirm step)
            guardian_pk = None
            if guardian_phone in guardian_map:
                guardian_pk = guardian_map[guardian_phone]

            if errors:
                all_errors.append({'row': row_num, 'errors': errors})
            else:
                row_data = {
                    'row_num': row_num,
                    'first_name': first_name,
                    'middle_name': middle_name,
                    'last_name': last_name,
                    'date_of_birth': date_of_birth.isoformat() if date_of_birth else '',
                    'gender': gender,
                    'admission_number': admission_number,
                    'admission_date': admission_date.isoformat() if admission_date else '',
                    'class_name': class_name,
                    'class_pk': class_pk,
                    'guardians': [{
                        'pk': guardian_pk, 'existing_name': '', 'name': guardian_name,
                        'phone': guardian_phone, 'email': guardian_email,
                        'relationship': guardian_relationship, 'other_phones': '',
                        'occupation': '', 'address': '', 'primary': True,
                    }],
                    'blood_group': blood_group,
                    'health_conditions': health_conditions,
                    'ghana_card_number': ghana_card_number,
                    'nhis_number': nhis_number,
                    'mother_tongue': mother_tongue,
                    'other_languages': other_languages,
                    'student_email': student_email,  # Optional - for account creation
                }
                # Add SHS fields only if class is SHS level
                if class_is_shs:
                    row_data['house_pk'] = house_pk
                    row_data['residence_type'] = residence_type

                valid_rows.append(row_data)
                if admission_number:
                    existing_admissions.add(admission_number)
                look = student_checks.warnings(
                    row=f'row {row_num}', first=first_name, last=last_name, born=date_of_birth,
                    joined=admission_date, class_pk=class_pk, class_name=class_name,
                )
                if look:
                    warnings.append({'row': f'Row {row_num}: {first_name} {last_name}', 'messages': look})

        cache_key = f'bulk_import_data:{request.user.pk}'
        cache.set(cache_key, json.dumps(valid_rows), 1800)  # 30 min TTL
        request.session['bulk_import_cache_key'] = cache_key
        request.session['bulk_import_is_shs'] = shs_school

        return render(request, 'students/partials/modal_bulk_preview.html', {
            'valid_rows': valid_rows,
            'all_errors': all_errors,
            'warnings': warnings,
            'total_rows': len(df),
            'valid_count': len(valid_rows),
            'error_count': len(all_errors),
            'is_shs_school': shs_school,
        })

    except Exception as e:
        return _upload_screen(request, f'Error reading file: {str(e)}')


def _link_siblings(new_students, guardian_ids):
    """Children who share a guardian are siblings: the new ones, and any already here."""
    new_ids = {st.pk for st in new_students}
    families = defaultdict(set)
    for guardian_id, student_id in StudentGuardian.objects.filter(
        guardian_id__in=guardian_ids,
    ).values_list('guardian_id', 'student_id'):
        families[guardian_id].add(student_id)
    by_id = {st.pk: st for st in new_students}
    for members in families.values():
        for student_id in members & new_ids:
            others = members - {student_id}
            if others:
                by_id[student_id].siblings.add(*others)


@admin_required
def bulk_import_confirm(request):
    """Confirm and process the bulk import."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    cache_key = request.session.get('bulk_import_cache_key', '')
    data = cache.get(cache_key) if cache_key else None
    if not data:
        return _upload_screen(request, 'Session expired. Please upload the file again.')

    try:
        rows = json.loads(data)
    except json.JSONDecodeError:
        return _upload_screen(request, 'Invalid session data. Please upload the file again.')

    created_count = 0
    accounts_created = 0
    errors = []        # unexpected failures that abort the whole batch (rare: DB/connection issues)
    skipped_rows = []  # individual rows excluded for a row-specific reason - the rest of the
                       # batch still goes through, instead of one bad row failing everyone

    # Re-validate admission numbers and emails against the current DB state. The
    # cached preview data can be up to 30 minutes old (cache TTL), so another
    # import or manual entry may have taken one of these in the meantime. Without
    # this, bulk_create/create_user below would hit a UNIQUE constraint and raise
    # inside the single outer transaction, rolling back the *entire* batch over
    # one stale row. Filtering here instead lets everything else through.
    admission_numbers = [row['admission_number'] for row in rows if row.get('admission_number')]
    taken_admission_numbers = set(
        Student.objects.filter(admission_number__in=admission_numbers).values_list('admission_number', flat=True)
    ) if admission_numbers else set()

    requested_emails = [row['student_email'] for row in rows if row.get('student_email')]
    taken_emails = set(
        User.objects.filter(email__in=requested_emails).values_list('email', flat=True)
    ) if requested_emails else set()

    fresh_rows = []
    for row in rows:
        row_num = row.get('row_num', '?')
        if row['admission_number'] in taken_admission_numbers:
            skipped_rows.append(
                f'Row {row_num}: admission number "{row["admission_number"]}" was taken by '
                'another entry after this file was uploaded'
            )
        elif row.get('student_email') and row['student_email'] in taken_emails:
            skipped_rows.append(
                f'Row {row_num}: email "{row["student_email"]}" was taken by another entry '
                'after this file was uploaded'
            )
        else:
            fresh_rows.append(row)
    rows = fresh_rows

    # Guardians: one per phone number. New ones are created here (deferred
    # from the preview); ones already in the system are linked as they are.
    guardian_phone_map = {}  # phone -> guardian pk
    for row in rows:
        for g in row.get('guardians', []):
            phone = g['phone']
            if g.get('pk'):
                guardian_phone_map.setdefault(phone, g['pk'])
            elif phone not in guardian_phone_map:
                guardian, _ = Guardian.objects.get_or_create(phone_number=phone, defaults={
                    'full_name': g['name'],
                    'email': g.get('email') or None,
                    'other_phones': (g.get('other_phones') or '')[:100],
                    'occupation': (g.get('occupation') or '')[:100],
                    'address': g.get('address') or '',
                })
                guardian_phone_map[phone] = guardian.pk
            g['pk'] = guardian_phone_map[phone]

    # Admission numbers left empty are given in the school's own style
    from students.import_reading import next_admission_numbers
    blanks = [row for row in rows if not row.get('admission_number')]
    for row, number in zip(blanks, next_admission_numbers(len(blanks))):
        row['admission_number'] = number

    # Collect all guardian, class, and house PKs for bulk fetching
    guardian_pks = [g['pk'] for row in rows for g in row.get('guardians', [])]
    class_pks = [row['class_pk'] for row in rows if row.get('class_pk')]
    house_pks = [row['house_pk'] for row in rows if row.get('house_pk')]

    # Bulk fetch guardians, classes, and houses
    guardians_dict = {
        g.pk: g for g in Guardian.objects.filter(pk__in=guardian_pks)
    }
    classes_dict = {
        c.pk: c for c in Class.objects.filter(pk__in=class_pks)
    }
    houses_dict = {
        h.pk: h for h in House.objects.filter(pk__in=house_pks)
    } if house_pks else {}

    # Get current academic year once
    current_year = AcademicYear.get_current()
    # Joining date left empty: the start of this school year
    default_joined = current_year.start_date if current_year else datetime.now().date()

    def as_date(text):
        return datetime.strptime(text, '%Y-%m-%d').date() if text else None

    students_to_create = []
    student_guardian_data = []  # Store (student_index, guardian_pk, relationship) for later
    student_account_data = []  # Store (student_index, email, first_name, last_name)

    for row in rows:
        # A class the preview step validated may have since been deleted -
        # skip and report rather than silently creating the student with no
        # class assigned.
        if row.get('class_pk') and row['class_pk'] not in classes_dict:
            skipped_rows.append(
                f'Row {row.get("row_num", "?")}: class "{row.get("class_name", "")}" no longer exists'
            )
            continue

        try:
            current_class = classes_dict.get(row['class_pk']) if row.get('class_pk') else None
            house = houses_dict.get(row.get('house_pk')) if row.get('house_pk') else None

            students_to_create.append(Student(
                first_name=row['first_name'],
                middle_name=row.get('middle_name', ''),
                last_name=row['last_name'],
                date_of_birth=as_date(row.get('date_of_birth')),
                gender=row['gender'],
                admission_number=row['admission_number'],
                admission_date=as_date(row.get('admission_date')) or default_joined,
                current_class=current_class,
                house=house,
                residence_type=row.get('residence_type', ''),
                blood_group=row.get('blood_group', ''),
                health_conditions=row.get('health_conditions', ''),
                ghana_card_number=row.get('ghana_card_number', ''),
                nhis_number=row.get('nhis_number', ''),
                mother_tongue=row.get('mother_tongue', ''),
                other_languages=row.get('other_languages', ''),
                status='active',
            ))
            # Index into students_to_create for this row - tracked separately
            # from the row's position in `rows` since rows skipped above (or
            # by a prep error below) mean the two no longer line up 1:1.
            student_idx = len(students_to_create) - 1

            # Guardians to link after the student exists; exactly one is primary
            for g in row.get('guardians', []):
                student_guardian_data.append((
                    student_idx, g['pk'], g.get('relationship') or Guardian.Relationship.GUARDIAN,
                    bool(g.get('primary')),
                ))

            # Store email for account creation
            if row.get('student_email'):
                student_account_data.append(
                    (student_idx, row['student_email'], row['first_name'], row['last_name'])
                )

        except Exception as e:
            skipped_rows.append(f"Row {row.get('row_num', '?')}: Error preparing data - {str(e)}")

    pending_credentials = []  # (student, user, temp_password) - emailed after commit, below

    if students_to_create:
        try:
            # Wrap all database operations in a transaction
            with transaction.atomic():
                # Bulk create students
                created_students = Student.objects.bulk_create(students_to_create)

                # Bulk create student-guardian relationships
                if student_guardian_data:
                    student_guardians_to_create = []
                    for idx, guardian_pk, relationship, primary in student_guardian_data:
                        guardian = guardians_dict.get(guardian_pk)
                        if guardian and idx < len(created_students):
                            student_guardians_to_create.append(StudentGuardian(
                                student=created_students[idx],
                                guardian=guardian,
                                relationship=relationship,
                                is_primary=primary,
                                is_emergency_contact=primary,
                            ))
                    if student_guardians_to_create:
                        StudentGuardian.objects.bulk_create(student_guardians_to_create)
                    _link_siblings(created_students, {sg.guardian_id for sg in student_guardians_to_create})

                # Bulk create enrollments for students with a class assigned
                if current_year:
                    # Into next year for a class whose promotion has started
                    # (see Enrollment.joining_year); looked up once per class.
                    # bulk_create skips Enrollment.save(), so every dated
                    # field is set here.
                    # Each starts on their admission date (within the year);
                    # which year is looked up once per class.
                    years = {}
                    starts = {}
                    for student in created_students:
                        class_obj = student.current_class
                        if not class_obj:
                            continue
                        if class_obj.pk not in years:
                            years[class_obj.pk] = Enrollment.joining_year(class_obj, current_year)
                        starts[student.pk] = default_entry_date(
                            class_obj, current_year, admitted=student.admission_date,
                            year=years[class_obj.pk],
                        )
                    enrollments_to_create = [
                        Enrollment(
                            student=student,
                            academic_year=starts[student.pk][0],
                            class_assigned=student.current_class,
                            class_name=student.current_class.name,
                            status=Enrollment.Status.ACTIVE,
                            entry_date=starts[student.pk][1],
                            entry_type=Enrollment.EntryType.NEW_ADMISSION,
                            created_by=request.user,
                        )
                        for student in created_students
                        if student.current_class
                    ]
                    if enrollments_to_create:
                        Enrollment.objects.bulk_create(enrollments_to_create)

                # Create user accounts for students with emails; their login
                # details are queued by email below.
                if student_account_data:
                    for idx, email, first_name, last_name in student_account_data:
                        if idx < len(created_students):
                            student = created_students[idx]
                            temp_password = generate_temp_password()
                            user = User.objects.create_user(
                                email=email,
                                password=temp_password,
                                first_name=first_name,
                                last_name=last_name,
                                is_student=True,
                                must_change_password=True,
                            )
                            student.user = user
                            student.save(update_fields=['user'])
                            accounts_created += 1
                            pending_credentials.append((student, user, temp_password))

                # Auto-enroll students in class subjects
                students_by_class = {}
                for student in created_students:
                    if student.current_class_id:
                        students_by_class.setdefault(student.current_class_id, []).append(student)

                for class_id, class_students in students_by_class.items():
                    class_subjects = list(ClassSubject.objects.filter(
                        class_assigned_id=class_id, auto_enroll=True,
                    ))
                    if class_subjects:
                        existing = set(
                            StudentSubjectEnrollment.objects.filter(
                                student__in=class_students, class_subject__in=class_subjects,
                            ).values_list('student_id', 'class_subject_id')
                        )
                        to_create = [
                            StudentSubjectEnrollment(
                                student=s, class_subject=cs, is_active=True,
                            )
                            for s in class_students
                            for cs in class_subjects
                            if (s.id, cs.id) not in existing
                        ]
                        if to_create:
                            StudentSubjectEnrollment.objects.bulk_create(
                                to_create, ignore_conflicts=True,
                            )

                created_count = len(created_students)
        except Exception as e:
            errors.append(f"Error during bulk creation: {str(e)}")
            pending_credentials = []  # nothing committed - don't email credentials for a rolled-back batch

    # Queue the login details by email. Each student's page shows whether it
    # went out, and Users & Access prints login slips for anyone it misses.
    for student, user, temp_password in pending_credentials:
        handover = password_handover(
            request, user, temp_password, name=student.full_name, phone=student.phone,
            login_id=student.admission_number,
        )
        queue_handover_email(handover, user.email, created_by=request.user)

    # Clear session
    cache_key = request.session.pop('bulk_import_cache_key', '')
    if cache_key:
        cache.delete(cache_key)

    if errors:
        messages.warning(request, f"Some errors occurred: {'; '.join(errors)}")
    else:
        msg = f"{created_count} student(s) imported successfully."
        if accounts_created:
            msg += (
                f" {accounts_created} user account(s) created and their login details emailed."
                " To give students without email a login, print slips from Users & Access."
            )
        messages.success(request, msg)

    if skipped_rows:
        messages.warning(
            request,
            f"{len(skipped_rows)} row(s) were skipped: {'; '.join(skipped_rows[:10])}"
        )

    if request.htmx:
        response = HttpResponse(status=200)
        response['HX-Refresh'] = 'true'
        return response

    return redirect('students:index')


@admin_required
def bulk_import_template(request):
    """
    Download the student form: a Students sheet and a Guardians sheet with
    this school's classes (and houses) in dropdowns (students.import_template).
    """
    from students.import_template import build_workbook

    school = get_school_context().get('school')
    shs_school = is_shs_school(school)
    content = build_workbook(
        classes=[c.name for c in sorted(
            Class.objects.filter(is_active=True),
            key=lambda c: (LEVEL_ORDER.get(c.level_type, 9), c.level_number or 0, c.name),
        )],
        houses=list(House.objects.order_by('name').values_list('name', flat=True)) if shs_school else [],
        relationships=[str(label) for _, label in Guardian.Relationship.choices],
        blood_groups=list(Student.BloodGroup.values),
        shs=shs_school,
        school_name=getattr(school, 'name', ''),
    )
    response = HttpResponse(content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="student_form.xlsx"'
    return response


@admin_required
def bulk_export(request):
    """Export students to Excel with current filters applied."""
    from django.db.models import Q, Prefetch

    # Get filter parameters (same as index view)
    search = request.GET.get('search', '').strip()
    class_filter = request.GET.get('class', '')
    status_filter = request.GET.get('status', '')

    # Build queryset with optimized prefetching
    students = Student.objects.select_related(
        'current_class', 'house', 'user'
    ).prefetch_related(
        Prefetch(
            'student_guardians',
            queryset=StudentGuardian.objects.filter(is_primary=True).select_related('guardian'),
            to_attr='primary_guardian_list'
        )
    )

    # Apply filters
    if search:
        students = students.filter(
            Q(first_name__icontains=search) |
            Q(last_name__icontains=search) |
            Q(middle_name__icontains=search) |
            Q(admission_number__icontains=search)
        )

    if class_filter:
        students = students.filter(current_class_id=class_filter)

    if status_filter:
        students = students.filter(status=status_filter)

    total_matching = students.count()
    students = students.order_by('last_name', 'first_name')[:MAX_EXPORT_ROWS]

    # Detect school type for conditional columns
    school_ctx = get_school_context()
    school = school_ctx.get('school')
    shs_school = is_shs_school(school)

    # Build export data
    export_data = []
    for student in students:
        # Get primary guardian info
        primary_guardian = None
        guardian_relationship = ''
        if hasattr(student, 'primary_guardian_list') and student.primary_guardian_list:
            sg = student.primary_guardian_list[0]
            primary_guardian = sg.guardian
            guardian_relationship = sg.get_relationship_display()

        row = {
            'Admission Number': student.admission_number,
            'First Name': student.first_name,
            'Middle Name': student.middle_name or '',
            'Last Name': student.last_name,
            'Date of Birth': student.date_of_birth.strftime('%Y-%m-%d') if student.date_of_birth else '',
            'Gender': student.get_gender_display() if student.gender else '',
            'Current Class': student.current_class.name if student.current_class else '',
            'Status': student.get_status_display(),
            'Admission Date': student.admission_date.strftime('%Y-%m-%d') if student.admission_date else '',
            'Guardian Name': primary_guardian.full_name if primary_guardian else '',
            'Guardian Phone': primary_guardian.phone_number if primary_guardian else '',
            'Guardian Email': primary_guardian.email or '' if primary_guardian else '',
            'Guardian Relationship': guardian_relationship,
            # Phone/Address are general Student fields, not SHS-specific
            # (previously only exported for SHS schools, dropping this data
            # for Basic-only schools even though every student can have one).
            'Phone': student.phone or '',
            'Address': student.address or '',
            'Blood Group': student.blood_group or '',
            'Health Conditions': student.health_conditions or '',
            'Ghana Card Number': student.ghana_card_number or '',
            'NHIS Number': student.nhis_number or '',
            'Mother Tongue': student.mother_tongue or '',
            'Other Languages': student.other_languages or '',
            'Student Email': (student.user.email or '') if student.user_id else '',
        }

        # SHS-specific columns
        if shs_school:
            row['House'] = student.house.name if student.house else ''
            row['Residence Type'] = student.get_residence_type_display() if student.residence_type else ''

        export_data.append(row)

    # Create Excel file
    df = pd.DataFrame(export_data)
    output = io.BytesIO()

    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='Students')

        # Auto-adjust column widths
        worksheet = writer.sheets['Students']
        for idx, col in enumerate(df.columns):
            max_length = max(
                df[col].astype(str).map(len).max() if len(df) > 0 else 0,
                len(col)
            ) + 2
            from openpyxl.utils import get_column_letter
            worksheet.column_dimensions[get_column_letter(idx + 1)].width = min(max_length, 50)

        # Flag truncation directly in the workbook - this is a file download,
        # not a page render, so there's no request/response cycle left to show
        # a Django message on; a notice sheet is the only way to tell whoever
        # opens the file that it isn't the complete result set.
        if total_matching > MAX_EXPORT_ROWS:
            notice_df = pd.DataFrame({
                'Notice': [
                    f'This export was limited to the first {MAX_EXPORT_ROWS:,} of '
                    f'{total_matching:,} matching students.',
                    'Narrow your search/class/status filters and export again to '
                    'reach the remaining students.',
                ]
            })
            notice_df.to_excel(writer, index=False, sheet_name='Notice')

    output.seek(0)

    # Generate filename with date
    filename = f"students_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"

    return FileResponse(
        output,
        as_attachment=True,
        filename=filename,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
