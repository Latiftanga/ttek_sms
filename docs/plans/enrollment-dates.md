# Plan: dated enrollments (step 1 of the enrollment redesign)

Status: release A implemented 2026-12-07 (decisions below confirmed as
recommended). Release B not started.

### Release A as built
- `schools/migrations/0013_btree_gist.py`: the extension, `SCHEMA public`.
  django-tenants also replays this migration in each tenant schema; the
  explicit schema makes that a no-op.
- `students/migrations/0027` (columns) and `0028` (backfill).
- `students/enrollment.py`: `move_up`, `graduate`, `close`, `reopen`,
  `leave_school`, `readmit`, `status_changed`, `default_entry_date`.
- `Enrollment.save()` keeps `status` and the dated fields in step for code
  not yet moved to the module (and extends `update_fields` to cover them).
  `bulk_create` skips `save()`, so bulk import sets the fields itself.
- Still one record per student per year until release B. So in release A
  a change of class *edits* the year's record (no `class_transfer` records
  yet), and re-admission within the same year *reopens* the record.
- `check_enrollments --pre-constraint` lists what would block release B.

## Goal

Make `students.Enrollment` the date-bounded record of "this student was in
this class from date A until date B, joined because X, left because Y", with
the database guaranteeing a student is never in two classes at once.

This is the base for the later steps:

- step 2: "End enrollment" and "Re-admit" on the student profile;
- step 3: the promotion page upgrades (leave actions, review step, audit log),
  and switching attendance and invoices from `current_class` to
  "who was in the class on that date";
- step 4: storing the class on report cards and invoices.

Step 1 changes the model and every place that writes enrollments, and keeps
what users see almost the same. Its main user-visible changes are fixing the
withdrawn and re-admitted students bug and showing proper dates in class history.

## Decisions (with the reason for each)

1. **Half-open date ranges: `[entry_date, exit_date)`.** `exit_date` is the
   first day the student is no longer in the class; `NULL` means still open.
   This is the OneRoster convention, and it lets one record end on the same
   day the next starts (the NC PowerSchool rule: "exit date and entry date
   must be the same").
2. **No overlaps, enforced by Postgres.** An exclusion constraint:
   `EXCLUDE USING gist (student_id WITH =, daterange(entry_date, exit_date, '[)') WITH &&)`.
   It also guarantees at most one open record per student, because two
   open-ended ranges always overlap. This replaces
   `unique_together = ['student', 'academic_year']`, which stops a student from
   having two records in one year (needed for class changes).
3. **Keep `academic_year` on every record**, and require the entry date to fall
   inside that year. Year-based queries ("2025/2026 enrollments") stay
   simple, and the promotion page still works per year.
4. **Replace `status` with `exit_type`.** Today `status` mixes "still open"
   (`active`) with "how it ended" (`promoted`, `graduated`...). After this change:
   - open = `exit_type IS NULL`;
   - a decision has been made = `exit_type` is set (the `exit_date` may still
     be in the future: a promoted student's current-year record ends on the
     first day of next year).

   No two columns that could drift apart. A read-only `status` property
   stays for one release so templates don't break.
5. **One fixed list of entry and exit types**, not editable per school (state
   guidance warns that custom codes break reports):
   - entry: `new_admission`, `promoted`, `repeated`, `class_transfer`,
     `readmitted`, `transferred_in`;
   - exit: `promoted`, `repeated`, `graduated`, `class_transfer`,
     `transferred_out`, `withdrawn`, `dropped_out`.
6. **A class change is "close, then open" on the same date**, with type
   `class_transfer` on both sides, so the history is never overwritten.
   *Exception:* a change on the record's own entry date edits the record in
   place. That is a correction (wrong class picked at admission), not a move,
   and shouldn't leave a one-day record behind.
7. **Year-end dates:**
   - promoted or repeated: the current record's `exit_date` = the next year's
     `start_date`, and the new record's `entry_date` is the same day, so there
     is no gap;
   - graduated: `exit_date` = `end_date + 1 day` of the year.
8. **`Student.current_class` keeps its current meaning in step 1:** the class
   of the student's latest record (the next-year one once promoted). It
   becomes a cached value written only by the enrollment functions
   below. Moving its 38 consumer files to date-based queries is step 3,
   which is where the attendance and invoice mixing (#6) gets fixed.
9. **All writes go through one module**, `students/enrollment.py`. Nothing
   else creates, closes or edits `Enrollment` rows or sets `current_class`.
   That one place enforces the rules and keeps `current_class` in step.
10. **Gradebook term roster:** a student belongs to class C for term T if a
    record in C overlaps the term. If they moved during the term, they count
    in the class they were in **on the term's last day** (or the last record
    that overlaps the term), so each student has exactly one report card per term.

## Schema

`students.Enrollment`, after step 1:

| field | type | notes |
|---|---|---|
| `entry_date` | `DateField` | required; inside `academic_year` |
| `exit_date` | `DateField`, null | exclusive; null = open |
| `entry_type` | `CharField(choices)` | required |
| `exit_type` | `CharField(choices)`, null | null exactly when `exit_date` is null |
| `exit_reason` | `TextField`, blank | free text, e.g. "family relocated" |
| `created_by`, `closed_by` | FK `User`, null | who opened and who closed it (the full audit log is step 3) |
| `academic_year`, `class_assigned`, `class_name`, `promoted_from`, `remarks` | unchanged | |
| `status`, `enrolled_on` | removed (release B) | `status` becomes a property; `enrolled_on` is replaced by `entry_date` |

Constraints:
- the exclusion constraint above (`btree_gist`);
- `CHECK (exit_date IS NULL OR exit_date > entry_date)`;
- `CHECK ((exit_date IS NULL) = (exit_type IS NULL))`.

Indexes: `(class_assigned, academic_year)`, `(student, entry_date)`, and a
partial index on `(class_assigned)` where `exit_type IS NULL`.

**`btree_gist` under django-tenants:** the extension must be created once, in
the `public` schema (`CREATE EXTENSION IF NOT EXISTS btree_gist SCHEMA public`),
from a migration of a shared app. Tenant schemas find it through
`search_path` (tenant, public). If it were created inside the first tenant's
schema, other tenants couldn't see it. It works the same after the move to
shared tenancy.

## The enrollment module: `students/enrollment.py`

Each function runs in a transaction, locks the student's records
(`select_for_update`), checks the rules, and updates `current_class`.

```python
admit(student, class_obj, *, entry_date=None, entry_type='new_admission', by=None)
change_class(student, new_class, *, on=None, by=None)        # decision 6
close(enrollment, exit_type, *, on, reason='', by=None)      # withdraw, transfer out, dropout, graduate
readmit(student, class_obj, *, entry_date=None, by=None)
promote(enrollment, target_class, next_year, *, repeat=False, by=None)
undo_promotion(enrollment, *, by=None)                       # reopens; deletes the follow-on record
```

Queries, on a custom QuerySet:
- `.open()`
- `.undecided()`: `exit_type` is null; this replaces `status='active'`;
- `.on(date)`: records covering that date;
- `.in_class(class_obj, on=date)`;
- `.for_year(year)`.

`entry_date=None` defaults to today if today falls inside the current year.
Otherwise, or when `Enrollment.joining_year()` says the class has moved on,
it defaults to the next year's `start_date`. This keeps today's fix #2, but
as a date.

## Changes to existing code

| where | change |
|---|---|
| `students/models.py` | new fields and constraints; QuerySet; `status` property; remove `sync_with_current_class` (replaced by `admit` / `change_class`); `unfinished_enrollments` uses `.undecided()` |
| `students/views/promotion.py` | process and revert call `promote` / `close` / `undo_promotion`; filters use `exit_type`; the IntegrityError branch now catches overlap violations; "moved elsewhere" and "follow moves" stay only for old records made before class changes closed the record |
| `students/views/students.py` (create/edit) | create: `admit`. Edit: a class change calls `change_class`. A status change to Withdrawn, Transferred or Graduated calls `close(on=today)`; back to Active from those calls `readmit`. **This fixes the withdrawn-record bug now**; step 2 replaces it with proper actions that take a date and reason |
| `students/views/bulk_import.py` | `admit` per student (still bulk where possible: one query per class for the default date) |
| `academics/views/classes.py:822`, `core/views.py:4220` | `admit` / `change_class` |
| `gradebook/term_scope.py` | rosters and `class_of` by overlap with the term's dates (decision 10); replaces the "arrived" / "joining later" special cases |
| `students/management/commands/check_enrollments.py` | new checks: open records from past years, entry dates outside their year, `current_class` ≠ latest record's class, students marked as left with an open record |
| `core/views.py` dashboard, `gradebook/views/reports.py:194` | `.undecided()` / `.for_year()` instead of `status` |
| student detail, the student PDF, the student delete check | show entry and exit dates and types; the delete check uses `exit_type` |
| `schools/management/commands/_demo_helpers.py` | `admit` |

## Data migration: two releases

The exclusion constraint can't be added while existing data breaks it, and
django-tenants migrates school by school. A failure halfway through would
leave schools on different schema versions. So:

**Release A: add and backfill, nothing enforced yet.**
1. Create `btree_gist` in `public`.
2. Add the new columns, nullable.
3. Backfill each school:
   - `entry_date`:
     - promoted from an earlier record: the year's `start_date`;
     - otherwise: `admission_date`, limited to the year's start and end dates.
   - `entry_type`:
     - `repeated` if the record it came from is `REPEATED`;
     - `promoted` if it came from another record;
     - otherwise `new_admission`.
   - `status` = promoted, repeated or graduated: `exit_type` = the same value.
     `exit_date` = the following record's `entry_date` (or the year's
     `end_date + 1` for graduates).
   - `status = active`, and the student is Withdrawn or Transferred (the
     current bug): `exit_type` = withdrawn or transferred_out. `exit_date` =
     the date of `student.updated_at` if it falls inside the year, otherwise
     the year's `end_date + 1`. Add `remarks` "exit date estimated
     (migration)".
   - `status = active`, and the student is in school: leave it open.
4. `check_enrollments --pre-constraint` lists, for each school, everything
   that would block release B:
   - overlapping ranges;
   - more than one open record;
   - open records from past years (the "stranded" students);
   - entry dates outside their year.

   With `--fix`, it fixes only the cases with a single right answer.

Release A ships with the new code writing both `status` and the new fields,
so nothing breaks if B is delayed.

**Between releases:** run the check on production. Fix stranded students by
switching back to their year and promoting them, or by closing them as
withdrawn.

**Release B: enforce.** Make the columns `NOT NULL` where required, add the
constraints, drop `unique_together`, `status` and `enrolled_on`. The migration
first checks for violations and stops with that school's list *before*
changing anything, so a school with bad data fails cleanly instead of halfway.

## Tests

- Constraint: two overlapping records raise `IntegrityError`; records meeting
  on the same day (one exits on the day the other enters) are fine; two open
  records raise.
- `change_class`: a move on a later date closes and opens; a move on the
  entry date edits in place; history shows both classes.
- `close` / `readmit`: a student withdrawn in term 2 isn't on the term 3
  roster; re-admitting in a later year gives a new record with entry type
  `readmitted` and the same student record and admission number; nothing is
  left "stranded".
- Promotion and Undo: every existing promotion test passes with the new
  fields. Undo reopens the record (`exit_*` cleared) and deletes the
  follow-on record.
- Term roster: a student moved in the middle of a term appears once, in
  the class they were in at term end; a student admitted for next year
  doesn't appear.
- The backfill migration against a fixture of every legacy shape:
  promoted, repeated, graduated, withdrawn-with-open-record, stranded,
  missing record.
- The release B pre-check stops on bad data without changing the schema.

## Risks

- **38 files read `current_class`.** Step 1 deliberately leaves them alone
  (decision 8). The risk is the module and `current_class` disagreeing.
  `check_enrollments` reports any mismatch, and a test asserts the module is
  the only writer (grep for `current_class =` outside it).
- **Estimated exit dates** for students already withdrawn are guesses, and
  are marked as such in `remarks`. Attendance and billing don't use them
  until step 3.
- **Deploy order across schools:** release B's pre-check must pass for every
  school before deploying. Run `check_enrollments --pre-constraint` on all
  schools first.
- **Shared-tenancy move:** nothing here depends on django-tenants except where
  `btree_gist` is installed. The constraint stays per student, and student
  ids are unique per school.

## Decisions to confirm before coding

1. Replace `status` with `exit_type` (recommended), or keep both columns?
2. A class change on the entry date edits the record in place (recommended)?
3. Students who moved mid-term count in the class they were in at term end
   (recommended), or the class they spent longest in?
4. Withdrawn students' existing records get an estimated exit date marked
   "estimated" (recommended), or are left open until someone enters the
   real date?

## Out of scope for step 1

- profile actions with a date and reason (step 2; step 1 only closes records
  from the existing status field);
- the promotion audit log, leave actions on the promotion page, and the
  review step (step 3);
- attendance and invoices reading enrollments by date (step 3);
- storing the class on report cards and invoices (step 4).
