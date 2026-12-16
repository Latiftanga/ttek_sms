"""
Reading back the student form (students.import_template): the Students and
Guardians sheets, checked row by row, problems in plain words.

check_form() turns the sheets into the rows students.views.bulk_import keeps
for its confirm step: one per student, each with its list of guardians and
exactly one of them primary.
"""
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime

from openpyxl import load_workbook
from openpyxl.utils.datetime import from_excel

from .import_template import (
    GUARDIAN_COLUMNS, GUARDIANS_SHEET, STUDENTS_SHEET, STUDENT_COLUMNS, student_label,
)


class FormError(ValueError):
    """The file isn't a student form we can read; the message says why, plainly."""


def is_student_form(sheet_names):
    names = {n.strip().lower() for n in sheet_names}
    return STUDENTS_SHEET.lower() in names and GUARDIANS_SHEET.lower() in names


def _sheet(wb, title):
    for ws in wb.worksheets:
        if ws.title.strip().lower() == title.lower():
            return ws
    raise FormError(f'The file has no "{title}" sheet.')


def _key(heading):
    return re.sub(r'\s+', ' ', str(heading or '')).strip().lower()


def _rows(ws, columns):
    """[(excel row number, {key: value})] for rows with something typed in them."""
    by_heading = {_key(c.heading): c.key for c in columns}
    rows = ws.iter_rows(values_only=True)
    try:
        headings = next(rows)
    except StopIteration:
        return []
    positions = {i: by_heading[_key(h)] for i, h in enumerate(headings) if _key(h) in by_heading}
    missing = [c.heading for c in columns if c.required and c.key not in positions.values()]
    if missing:
        raise FormError(f'The "{ws.title}" sheet is missing the column{"s" if len(missing) > 1 else ""}: '
                        + ', '.join(f'"{m}"' for m in missing) + '. Download a new form and copy your rows into it.')
    out = []
    for number, values in enumerate(rows, 2):
        row = {key: values[i] if i < len(values) else None for i, key in positions.items()}
        if any(_text(v) for v in row.values()):
            out.append((number, row))
    return out


def read_form(file):
    """The (students, guardians) rows of an uploaded student form."""
    try:
        wb = load_workbook(file, data_only=True, read_only=True)
    except Exception as exc:
        raise FormError("This file can't be opened as an Excel file.") from exc
    return _rows(_sheet(wb, STUDENTS_SHEET), STUDENT_COLUMNS), _rows(_sheet(wb, GUARDIANS_SHEET), GUARDIAN_COLUMNS)


# --- cleaning cell values ---------------------------------------------------

def _text(value):
    """A cell as tidy text: no stray spaces, whole numbers without '.0'."""
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return re.sub(r'\s+', ' ', str(value)).strip()


def tidy_name(value):
    """Names typed all in capitals or all small get Capital Letters; mixed case is kept as typed."""
    text = _text(value)
    if text and (text.isupper() or text.islower()):
        text = text.title()
    return text


def parse_gender(value):
    return {'boy': 'M', 'male': 'M', 'm': 'M', 'girl': 'F', 'female': 'F', 'f': 'F'}.get(_text(value).lower(), '')


def parse_any_date(value):
    """A date cell, an Excel day number, or typed text (15/03/2019, 2019-03-15...). None if not a date."""
    from students.views.utils import parse_date

    if value in (None, ''):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)):
        try:
            return from_excel(value).date()
        except (ValueError, OverflowError, TypeError):
            return None
    return parse_date(_text(value))


def phone_text(value):
    """A phone cell as text: digits typed into a number cell come back without a decimal point."""
    return _text(value)


# --- checking ---------------------------------------------------------------

def _day(d):
    return f'{d.day} {d:%b %Y}'


def _name_key(first, last):
    return (' '.join(_text(first).split()).lower(), ' '.join(_text(last).split()).lower())


def _same_child(born, class_pk, other_born, other_class_pk):
    """As students.views.students.likely_duplicates: same birthday, or same class when one isn't known."""
    if born and other_born:
        return born == other_born
    return class_pk is not None and class_pk == other_class_pk


@dataclass
class StudentChecks:
    """
    What Add Student checks, for every import: an admission date that's a
    slip of the year, a child who starts later, and a child who may already
    be here (or twice in the file).
    """
    today: date
    latest_admission: date = None      # end of the last school year set up
    known: dict = field(default_factory=dict)   # (first, last) lower case -> [{'born', 'class_pk', 'text'}]
    seen: dict = field(default_factory=dict)    # the same, for rows already read from the file

    @classmethod
    def load(cls):
        from django.utils import timezone

        from students.enrollment import latest_admission_date
        from students.models import IN_SCHOOL_STATUSES, Student

        checks = cls(today=timezone.localdate(), latest_admission=latest_admission_date())
        for student in Student.objects.select_related('current_class').only(
            'first_name', 'last_name', 'date_of_birth', 'admission_number', 'status',
            'current_class__name', 'current_class__level_type', 'current_class__level_number',
            'current_class__section',
        ):
            text = f'{student.first_name} {student.last_name}'
            details = [student.current_class.name] if student.current_class else []
            if student.date_of_birth:
                details.append(f'born {_day(student.date_of_birth)}')
            details.append(student.admission_number)
            if student.status not in IN_SCHOOL_STATUSES:
                details.append(f'{student.get_status_display().lower()}')
            checks.known.setdefault(_name_key(student.first_name, student.last_name), []).append({
                'born': student.date_of_birth, 'class_pk': student.current_class_id,
                'text': f'{text} ({", ".join(details)})',
            })
        return checks

    def admission_error(self, joined):
        """Why ``joined`` can't be an admission date, or None (as StudentForm.clean_admission_date)."""
        if joined and self.latest_admission and joined > self.latest_admission:
            return (f'Date joined {_day(joined)} is after the last school year set up ends '
                    f'({_day(self.latest_admission)}). Check the year')
        return None

    def warnings(self, *, row, first, last, born, joined, class_pk, class_name):
        """What to check before adding this child; remembers them for later rows."""
        found = []
        if joined and joined > self.today:
            found.append(f'Starts on {_day(joined)}: not on the {class_name} class list until then')
        key = _name_key(first, last)
        already = [k['text'] for k in self.known.get(key, ()) if _same_child(born, class_pk, k['born'], k['class_pk'])]
        if already:
            found.append('May already be in the school: ' + '; '.join(already)
                         + '. If it\'s the same child, remove this row')
        earlier = [k['text'] for k in self.seen.get(key, ()) if _same_child(born, class_pk, k['born'], k['class_pk'])]
        if earlier:
            found.append(f'May be the same child as {", ".join(earlier)}')
        self.seen.setdefault(key, []).append({'born': born, 'class_pk': class_pk, 'text': row})
        return found


@dataclass
class Lookups:
    """What the school already has, for checking rows against."""
    classes: dict                      # class name -> {'pk', 'level_type'}
    relationships: dict                # label or value, lower case -> value
    blood_groups: set
    existing_admissions: set
    existing_guardians: dict           # phone -> (pk, full name)
    houses: dict = field(default_factory=dict)   # house name, lower case -> pk
    shs: bool = False
    # Students already here, as labels ("ama akosua mensah - kg1"): uploading
    # the same file again after fixing a row mustn't add them twice
    existing_students: set = field(default_factory=set)
    # Admission dates and possible duplicates (None: not checked)
    student_checks: StudentChecks = None


@dataclass
class Checked:
    ready: list = field(default_factory=list)       # rows for the confirm step
    problems: list = field(default_factory=list)    # {'row': 'Students row 4', 'errors': [...]}
    notes: list = field(default_factory=list)       # things done for them, to tell them
    warnings: list = field(default_factory=list)    # {'row', 'messages'}: added, but worth a look first
    guardian_count: int = 0                         # different guardians (by phone) in the ready rows


def label_key(text):
    return re.sub(r'\s+', ' ', re.sub(r'[–—]', '-', _text(text))).strip().lower()


def check_form(student_rows, guardian_rows, lookups):
    from students.views.utils import normalize_phone_number

    checked = Checked()
    by_label = {}
    label_rows = defaultdict(list)
    admissions_seen = set()

    for number, row in student_rows:
        errors = []
        surname, first = tidy_name(row.get('surname')), tidy_name(row.get('first_name'))
        other = tidy_name(row.get('other_names'))
        if not surname:
            errors.append('Surname is empty')
        if not first:
            errors.append('First name is empty')
        gender = parse_gender(row.get('gender'))
        if not gender:
            errors.append('Choose Boy or Girl')
        born = parse_any_date(row.get('date_of_birth'))
        if _text(row.get('date_of_birth')) and born is None:
            errors.append(f'Date of birth "{_text(row.get("date_of_birth"))}" isn\'t a date (write it like 15/03/2019)')
        joined = parse_any_date(row.get('admission_date'))
        if _text(row.get('admission_date')) and joined is None:
            errors.append(f'Date joined "{_text(row.get("admission_date"))}" isn\'t a date (write it like 15/09/2024)')
        elif lookups.student_checks and lookups.student_checks.admission_error(joined):
            errors.append(lookups.student_checks.admission_error(joined))
        class_name = _text(row.get('class_name'))
        class_info = lookups.classes.get(class_name) or next(
            (info for name, info in lookups.classes.items() if name.lower() == class_name.lower()), None)
        if not class_name:
            errors.append('Choose a class')
        elif class_info is None:
            errors.append(f'There is no class "{class_name}": choose one from the list')
        admission_number = _text(row.get('admission_number'))
        if admission_number and (admission_number in lookups.existing_admissions or admission_number in admissions_seen):
            errors.append(f'Admission number {admission_number} is already used')
        blood = _text(row.get('blood_group')).upper()
        if blood and blood not in lookups.blood_groups:
            errors.append(f'Blood group "{blood}" isn\'t one of the choices')
        house_pk, residence = None, ''
        is_shs = bool(class_info and class_info['level_type'] == 'shs')
        if lookups.shs and is_shs:
            house = _text(row.get('house_name'))
            if house:
                house_pk = lookups.houses.get(house.lower())
                if house_pk is None:
                    errors.append(f'There is no house "{house}"')
            residence = {'day': 'day', 'boarding': 'boarding'}.get(_text(row.get('residence_type')).lower(), '')

        label = label_key(student_label(_text(row.get('first_name')), _text(row.get('other_names')),
                                         _text(row.get('surname')), class_name))
        label_rows[label].append(number)
        if not errors and label in lookups.existing_students:
            errors.append(f'{first} {surname} is already in {class_name}. If it\'s the same child, delete this '
                          'row; if it\'s another child, add an Other name')
        if errors:
            checked.problems.append({'row': f'Students row {number}', 'errors': errors})
            by_label.setdefault(label, None)
            continue
        if admission_number:
            admissions_seen.add(admission_number)
        if lookups.student_checks:
            look = lookups.student_checks.warnings(
                row=f'Students row {number}', first=first, last=surname, born=born, joined=joined,
                class_pk=class_info['pk'], class_name=class_info.get('name', class_name),
            )
            if look:
                checked.warnings.append({'row': f'Students row {number}: {first} {surname}', 'messages': look})
        student = {
            'row_num': f'Students row {number}',
            'first_name': first, 'middle_name': other, 'last_name': surname,
            'date_of_birth': born.isoformat() if born else '',
            'gender': gender,
            'admission_number': admission_number,
            'admission_date': joined.isoformat() if joined else '',
            'class_name': class_name, 'class_pk': class_info['pk'],
            'blood_group': blood,
            'health_conditions': _text(row.get('health_conditions')),
            'ghana_card_number': _text(row.get('ghana_card_number')),
            'nhis_number': _text(row.get('nhis_number')),
            'mother_tongue': _text(row.get('mother_tongue')),
            'other_languages': _text(row.get('other_languages')),
            'student_email': '',
            'guardians': [],
        }
        if is_shs:
            student['house_pk'] = house_pk
            student['residence_type'] = residence
        by_label[label] = student

    # Two children the Guardians sheet can't tell apart
    for label, numbers in label_rows.items():
        if len(numbers) > 1:
            by_label[label] = None
            checked.problems.append({
                'row': 'Students rows ' + ', '.join(map(str, numbers)),
                'errors': ['These children have the same name and class, so the Guardians sheet can\'t tell '
                           'them apart: add an Other name to one of them'],
            })

    asked_primary = defaultdict(int)
    for number, row in guardian_rows:
        errors = []
        label = label_key(row.get('student'))
        if not label:
            errors.append('Choose the child in the Student column')
        elif label not in by_label:
            errors.append(f'There is no "{_text(row.get("student"))}" on the Students sheet')
        name = tidy_name(row.get('full_name'))
        if not name:
            errors.append("Guardian's name is empty")
        relationship = lookups.relationships.get(_text(row.get('relationship')).lower())
        if not relationship:
            errors.append('Choose how they are related to the child')
        ok, phone, why = normalize_phone_number(phone_text(row.get('phone')))
        if not phone_text(row.get('phone')):
            errors.append('Phone is empty')
        elif not ok:
            errors.append(f'Phone {phone_text(row.get("phone"))}: {why}')
        email = _text(row.get('email')).lower()
        if email and '@' not in email:
            errors.append(f'Email "{email}" doesn\'t look right')
        if errors:
            checked.problems.append({'row': f'Guardians row {number}', 'errors': errors})
            continue
        student = by_label[label]
        if student is None:
            continue  # the child's own row has a problem, already listed
        if any(g['phone'] == phone for g in student['guardians']):
            continue  # the same person listed twice for one child
        primary = _text(row.get('primary')).lower() in ('yes', 'y')
        if primary:
            asked_primary[id(student)] += 1
        existing = lookups.existing_guardians.get(phone)
        student['guardians'].append({
            'pk': existing[0] if existing else None,
            'existing_name': existing[1] if existing else '',
            'name': name, 'phone': phone, 'relationship': relationship,
            'other_phones': _text(row.get('other_phones')),
            'occupation': _text(row.get('occupation')),
            'address': _text(row.get('address')),
            'email': email,
            'primary': primary,
        })

    no_guardian = 0
    for student in (s for s in by_label.values() if s):
        guardians = student['guardians']
        if not guardians:
            no_guardian += 1
        else:
            first_yes = next((g for g in guardians if g['primary']), guardians[0])
            for g in guardians:
                g['primary'] = g is first_yes
            if asked_primary[id(student)] > 1:
                checked.notes.append(f'{student["first_name"]} {student["last_name"]}: more than one guardian '
                                     f'was marked primary, so {first_yes["name"]} is used')
        checked.ready.append(student)
    if no_guardian:
        checked.notes.append(f'{no_guardian} student{"s have" if no_guardian != 1 else " has"} no guardian yet: '
                             'add them later on the student\'s page')
    shared = Counter(g['phone'] for s in checked.ready for g in s['guardians'])
    existing_linked = {g['phone'] for s in checked.ready for g in s['guardians'] if g['pk']}
    if existing_linked:
        checked.notes.append(f'{len(existing_linked)} guardian{"s are" if len(existing_linked) != 1 else " is"} '
                             'already in the system and will be linked, not added again')
    checked.guardian_count = len(shared)
    return checked


# --- admission numbers ------------------------------------------------------

def next_admission_numbers(count, *, existing=None, year=None):
    """
    ``count`` free admission numbers in the school's own style: after
    ADM-0041 comes ADM-0042. With no students yet, year/number: 2026/0001.
    """
    from students.models import Student

    if count <= 0:
        return []
    numbers = list(existing if existing is not None else Student.objects.values_list('admission_number', flat=True))
    taken = {n.lower() for n in numbers if n}
    pattern = re.compile(r'^(.*?)(\d+)$')
    prefixes = {}
    for number in numbers:
        m = pattern.match(number or '')
        if m:
            prefix, digits = m.groups()
            seen, highest, width = prefixes.get(prefix, (0, 0, 0))
            prefixes[prefix] = (seen + 1, max(highest, int(digits)), max(width, len(digits)))
    best = max(prefixes.items(), key=lambda kv: kv[1][0]) if prefixes else None
    # A style only counts if at least half the numbers use it: numbers with
    # the class in them (ADM-KG1-004, ADM-B5-008) have no one style to follow
    if best and best[1][0] * 2 >= sum(seen for seen, _, _ in prefixes.values()):
        prefix, (_, highest, width) = best
    else:
        prefix, highest, width = f'{year or date.today().year}/', 0, 4
    out, n = [], highest
    while len(out) < count:
        n += 1
        candidate = f'{prefix}{n:0{width}d}'
        if candidate.lower() not in taken:
            out.append(candidate)
            taken.add(candidate.lower())
    return out
