"""
The student form schools fill in to bring their students in: an Excel
workbook built for each school (students.views.bulk_import serves it, and
students.import_reading reads it back).

Built for owners with little IT, after what schools' own sheets got wrong
(several facts in one cell, parents retyped on every sibling's row, fixed
Father/Mother columns, free-typed classes, phones losing their 0):

- "How to fill this in": plain steps and one example family. Examples are
  never in the data sheets, so they can't be imported by mistake.
- "Students": one row per child; surname and other names apart; class,
  gender and blood group from dropdowns.
- "Guardians": one row per guardian of a child, as many as the school
  wants, each with a relationship and whether they're the primary one (the
  number the school communicates with). The student is picked from a
  dropdown fed by the Students sheet. A parent of three children has three
  rows with the same phone number; the import keeps them as one guardian.
- "Lists" (hidden): what the dropdowns offer.
"""
import io
from dataclasses import dataclass

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

STUDENTS_SHEET = 'Students'
GUARDIANS_SHEET = 'Guardians'
HELP_SHEET = 'How to fill this in'
LISTS_SHEET = 'Lists'
ROWS = 500  # rows made ready (formats, dropdowns) in each data sheet

GENDERS = ('Boy', 'Girl')
YES_NO = ('Yes', 'No')
RESIDENCE = ('Day', 'Boarding')


@dataclass(frozen=True)
class Column:
    key: str
    heading: str
    required: bool = False
    note: str = ''
    width: int = 16
    kind: str = 'text'       # text | date | phone | list
    choices: str = ''        # for kind 'list': which list on the Lists sheet
    shs_only: bool = False


STUDENT_COLUMNS = (
    Column('surname', 'Surname', True, 'Family name, e.g. Mensah', 16),
    Column('first_name', 'First name', True, 'e.g. Ama', 16),
    Column('other_names', 'Other names', False, 'Middle names, if any', 16),
    Column('gender', 'Boy or girl', True, 'Choose from the list', 12, 'list', 'gender'),
    Column('date_of_birth', 'Date of birth', False, 'Day/month/year, e.g. 15/03/2019. Leave empty if you don\'t know it yet.', 14, 'date'),
    Column('class_name', 'Class', True, 'Choose from the list of your classes', 14, 'list', 'class'),
    Column('admission_date', 'Date joined the school', False, 'Their first day. Leave empty for the start of this school year.', 16, 'date'),
    Column('admission_number', 'Admission number', False, 'Leave empty and the system gives one', 16),
    Column('blood_group', 'Blood group', False, 'If known', 11, 'list', 'blood'),
    Column('health_conditions', 'Health conditions or allergies', False, 'e.g. Asthma, peanut allergy', 24),
    Column('nhis_number', 'NHIS number', False, '', 14),
    Column('ghana_card_number', 'Ghana Card number', False, '', 16),
    Column('mother_tongue', 'Mother tongue', False, 'e.g. Twi, Ga, Ewe', 13),
    Column('other_languages', 'Other languages', False, '', 15),
    Column('house_name', 'House', False, 'Choose from the list', 14, 'list', 'house', True),
    Column('residence_type', 'Day or boarding', False, 'Choose from the list', 13, 'list', 'residence', True),
)
# Filled by a formula: the name the Guardians sheet picks the student by
STUDENT_LABEL_HEADING = 'Student (for the Guardians sheet)'

GUARDIAN_COLUMNS = (
    Column('student', 'Student', True, 'Choose the child from the list (it comes from the Students sheet)', 30, 'list', 'student'),
    Column('full_name', "Guardian's full name", True, 'e.g. Akosua Mensah', 24),
    Column('relationship', 'Relationship', True, 'How they are related to the child', 14, 'list', 'relationship'),
    Column('phone', 'Phone', True, 'Their main number, e.g. 0244123456', 14, 'phone'),
    Column('other_phones', 'Other phone numbers', False, 'Any more numbers. No messages are sent to these.', 18, 'phone'),
    Column('occupation', 'Occupation', False, 'e.g. Trader, Nurse', 16),
    Column('address', 'Address', False, 'Where they live', 22),
    Column('email', 'Email', False, '', 22),
    Column('primary', 'Primary?', False, 'Yes for the one guardian the school communicates with. If you choose none, the first one listed for the child is used.', 10, 'list', 'yes_no'),
)


def student_columns(shs):
    return [c for c in STUDENT_COLUMNS if shs or not c.shs_only]


def student_label(first, other, surname, class_name):
    """How a student is named on the Guardians sheet: "Ama Akosua Mensah - KG1"."""
    name = ' '.join(p for p in (first, other, surname) if p)
    return f'{name} - {class_name}' if class_name else name


REQUIRED_FILL = PatternFill('solid', fgColor='4F46E5')
OPTIONAL_FILL = PatternFill('solid', fgColor='E0E7FF')
LABEL_FILL = PatternFill('solid', fgColor='E5E7EB')
REQUIRED_FONT = Font(bold=True, color='FFFFFF')
OPTIONAL_FONT = Font(bold=True, color='1E1B4B')


def _heading(ws, col, column):
    cell = ws.cell(row=1, column=col, value=column.heading)
    cell.fill = REQUIRED_FILL if column.required else OPTIONAL_FILL
    cell.font = REQUIRED_FONT if column.required else OPTIONAL_FONT
    cell.alignment = Alignment(wrap_text=True, vertical='center')
    if column.note:
        cell.comment = Comment(column.note, 'School')
    ws.column_dimensions[get_column_letter(col)].width = column.width


def _list_range(lists, key):
    return lists[key]


def _add_validation(ws, col, column, lists):
    letter = get_column_letter(col)
    cells = f'{letter}2:{letter}{ROWS + 1}'
    if column.kind == 'list':
        dv = DataValidation(type='list', formula1=_list_range(lists, column.choices), allow_blank=True)
        dv.error = 'Choose from the list'
        dv.errorTitle = column.heading
        dv.prompt = column.note
    elif column.kind == 'date':
        dv = DataValidation(type='date', operator='greaterThan', formula1='DATE(1950,1,1)', allow_blank=True)
        dv.error = 'Enter a date like 15/03/2019'
        dv.errorTitle = column.heading
    else:
        return
    dv.showErrorMessage = True
    ws.add_data_validation(dv)
    dv.add(cells)


def _format_cells(ws, col, column):
    if column.kind not in ('date', 'phone'):
        return
    number_format = 'DD/MM/YYYY' if column.kind == 'date' else '@'  # '@' is text: keeps the 0
    for row in range(2, ROWS + 2):
        ws.cell(row=row, column=col).number_format = number_format


def build_workbook(*, classes, houses=(), relationships, blood_groups, shs=False, school_name=''):
    """The student form as bytes. ``classes`` and ``houses`` are names; ``relationships`` labels."""
    wb = Workbook()
    help_ws = wb.active
    help_ws.title = HELP_SHEET
    students = wb.create_sheet(STUDENTS_SHEET)
    guardians = wb.create_sheet(GUARDIANS_SHEET)
    lists_ws = wb.create_sheet(LISTS_SHEET)

    # Dropdown choices live in cells (a typed-in list is limited to 255 characters)
    columns = student_columns(shs)
    label_col = len(columns) + 1
    label_letter = get_column_letter(label_col)
    choice_lists = {
        'gender': GENDERS, 'class': classes, 'blood': blood_groups, 'house': houses,
        'residence': RESIDENCE, 'relationship': relationships, 'yes_no': YES_NO,
    }
    lists = {'student': f"'{STUDENTS_SHEET}'!${label_letter}$2:${label_letter}${ROWS + 1}"}
    for col, (key, values) in enumerate(choice_lists.items(), 1):
        letter = get_column_letter(col)
        lists_ws.cell(row=1, column=col, value=key)
        for row, value in enumerate(values, 2):
            lists_ws.cell(row=row, column=col, value=value)
        last = max(len(values), 1) + 1
        lists[key] = f"'{LISTS_SHEET}'!${letter}$2:${letter}${last}"
    lists_ws.sheet_state = 'hidden'

    # Students
    for col, column in enumerate(columns, 1):
        _heading(students, col, column)
        _add_validation(students, col, column, lists)
        _format_cells(students, col, column)
    label = students.cell(row=1, column=label_col, value=STUDENT_LABEL_HEADING)
    label.fill = LABEL_FILL
    label.font = Font(bold=True, color='4B5563')
    label.alignment = Alignment(wrap_text=True, vertical='center')
    label.comment = Comment('Filled in by itself. Nothing to type here.', 'School')
    students.column_dimensions[label_letter].width = 32
    key_col = {c.key: get_column_letter(i) for i, c in enumerate(columns, 1)}
    s, f, o, k = (key_col['surname'], key_col['first_name'], key_col['other_names'], key_col['class_name'])
    for row in range(2, ROWS + 2):
        cell = students.cell(row=row, column=label_col)
        # Same wording as student_label(): "First Other Surname - Class"
        cell.value = (
            f'=IF({f}{row}="","",TRIM({f}{row}&" "&{o}{row}&" "&{s}{row})'
            f'&IF({k}{row}="",""," - "&{k}{row}))'
        )
        cell.fill = LABEL_FILL
    students.freeze_panes = 'A2'
    students.row_dimensions[1].height = 32

    # Guardians
    for col, column in enumerate(GUARDIAN_COLUMNS, 1):
        _heading(guardians, col, column)
        _add_validation(guardians, col, column, lists)
        _format_cells(guardians, col, column)
    guardians.freeze_panes = 'A2'
    guardians.row_dimensions[1].height = 32

    _write_help(help_ws, school_name)

    output = io.BytesIO()
    wb.save(output)
    return output.getvalue()


def _write_help(ws, school_name):
    ws.column_dimensions['A'].width = 4
    ws.column_dimensions['B'].width = 110
    title = ws.cell(row=1, column=2, value=f'Student form{" - " + school_name if school_name else ""}')
    title.font = Font(bold=True, size=14, color='4F46E5')
    lines = [
        ('How to fill this in', True),
        ('1. On the "Students" sheet, write one row for each child: surname and first name apart, and choose their class from the list.', False),
        ('2. On the "Guardians" sheet, write one row for each person responsible for a child: father, mother, aunt, grandmother, guarantor... as many as you like.', False),
        ('    Choose the child from the list in the first column. The list fills itself from the Students sheet, so fill that in first.', False),
        ('3. A parent with three children here gets three rows on the Guardians sheet, with the same phone number. The system keeps them as one person.', False),
        ('4. For each child, choose "Yes" under "Primary?" for the one guardian the school will communicate with.', False),
        ('5. Save the file and upload it on the Students page: Import students.', False),
        ('', False),
        ('Colours', True),
        ('Dark headings must be filled in. Light headings are optional: leave them empty if you don\'t have the information yet.', False),
        ('Point at a heading to see a short note about it.', False),
        ('', False),
        ('Example family (an example only: don\'t copy it into the other sheets)', True),
        ('Students:   Mensah | Ama | Akosua | Girl | 15/03/2019 | KG1', False),
        ('            Mensah | Kofi |  | Boy | 02/07/2016 | B3', False),
        ('Guardians:  Ama Akosua Mensah - KG1 | Akosua Mensah | Mother | 0244123456 |  | Trader | Madina | | Yes', False),
        ('            Kofi Mensah - B3 | Akosua Mensah | Mother | 0244123456 |  | Trader | Madina | | Yes', False),
        ('            Ama Akosua Mensah - KG1 | Yaw Mensah | Father | 0201234567 | 0554321098 | Driver | Madina | | No', False),
        ('            Kofi Mensah - B3 | Esi Boateng | Guarantor | 0277654321 |  |  |  | | No', False),
    ]
    for row, (text, bold) in enumerate(lines, 3):
        cell = ws.cell(row=row, column=2, value=text)
        cell.alignment = Alignment(wrap_text=True)
        if bold:
            cell.font = Font(bold=True, size=12)
