# Plan: students who leave mid-term, report cards, and deleting a student

Status: planned and built 2026-12-16 (see "As built" at the end).

## Why

An admin recorded a student as transferred part-way through the term. The
student still appeared on that term's report cards, was ranked with the
class, and their printed report card had marks in some subjects. Trying to
delete them was refused with a message that pointed to a screen that no
longer does what it said.

- **Report cards come from the term's class list.** Since 2026-12-11 a
  student who leaves mid-term stays on that term's lists (gradebook, and
  the register up to their last day): the marks and days are theirs
  (`students/rosters.py`, `TermScope.students`). Report cards, positions and
  "out of" use the same list, and nothing treats leaving as a reason to
  leave them off.
- **The delete refusal is out of date** (`students/views/students.py`
  `student_delete`): it says to set the status to Withdrawn or Transferred
  "(Edit Student)", but the edit form no longer allows that; leaving is
  **Record leaving** (`students/views/leaving.py`, since 2026-12-08). It
  also only names the first thing that blocks the delete.
- **Record leaving is hard to find**: only in the ⋮ menu on the student
  page. The edit form says "use Record leaving on the student page" without
  a way there.
- **Marks after the last day**: nothing stops or flags a mark entered for a
  leaver on an assessment given after they left, which is likely how the
  printed report card got marks.

## Decisions (2026-12-16)

- A student who **left during a term** gets **no report card for that term
  and no position**, and doesn't count in "out of", unless the admin ticks
  **"Give a report card for this term"** (e.g. they left in the last week,
  after the exams). Unticked by default.
- They **stay on that term's score sheets and register** for the days they
  were there, shown as "Left 12 Nov": their marks are kept, and their
  subject results are still calculated (they're theirs, e.g. for a
  transfer letter or transcript). This keeps the 2026-12-11 rule; only
  report cards and ranking change.
- A student who left **after the term ended** (between terms) keeps that
  term's report card.
- It applies to students who have **already left**: the transferred
  student drops off this term's report cards at once, and out of the
  positions when the class is next calculated.
- Leaving stays on **Record leaving**, not a status choice on the edit
  form: leaving needs a last day and closes the class record on it, and
  re-admitting reopens it. It is made easy to find instead.
- "Graduated" stays something only promotion sets.

### Who "left during the term" is

A student left during term T, for class C, when their class record in C
ended because they left the school (`exit_type` in
`records.LEFT_SCHOOL_EXITS`: transferred out, withdrawn, dropped out) and
`T.start_date < exit_date <= T.end_date`. (`exit_date` is the first day
they're gone, the day after their last day.) Ended after `T.end_date`:
they finished the term. Ended on or before `T.start_date`: they aren't on
T's list at all, as today.

## Steps

### 1. Record the choice

- `Enrollment.report_on_leaving` (bool, default False): give a report card
  for the term this record ended in. Migration `students/00xx`: add the
  field; nothing else changes.
- `students/enrollment.py` `record_leaving(..., report_card=False)`: sets
  it on the records it closes. Re-admitting (`readmit`, `reopen`) clears it.
- Record leaving form (`students/partials/student_leave.html`): the box
  "Give a report card for this term", with one line under it: "Leave it
  unticked if they left before the end-of-term exams: they won't get this
  term's report card or a position, but their marks are kept." Shown only
  when the last day falls inside the current term.
- Changing it afterwards: on the student page's leaving details ("Left 12
  Nov 2026: moved to another school"), "No report card for First Term ·
  Give one" (or "Report card for First Term · Don't give one"), a small
  admin-only POST view.
- Recording leaving, and changing the choice, mark the class's term as
  changed (`gradebook.staleness.mark_changed`) so reports say positions are
  out of date until recalculated.

### 2. One helper: who gets a report card

In `students/rosters.py`:

- `left_during(class_obj, term)`: ids of students whose record in the
  class ended as above.
- `report_card_students(class_obj, term)`: `students_in_term` minus
  `left_during` whose record has `report_on_leaving` False.

`TermScope.report_students(class_obj)` (and a
`report_students_taking_subjects` like `students_taking_subjects`) wrap it.
`TermScope.students` is unchanged: score sheets, the register, exports and
imports keep everyone who was there.

### 3. Report cards and ranking use it

| Where | Change |
|---|---|
| `gradebook/views/calculations.py` (overall and subject positions, `out_of`, `_calculate_term_reports`) | subject results still calculated for everyone; only `report_students` get a TermReport worked on, a position and count in `out_of`; a leaver's subject position and TermReport position are cleared. Existing TermReports are kept (they hold remarks), just not shown |
| `gradebook/views/reports.py:192` report card list, `:955` bulk approve | `report_students` |
| `gradebook/views/reports.py:103` `_get_student_report_data` (one student's report card) | a leaver with none: "No report card for First Term: left on 12 Nov 2026" and, for an admin, "Give one" |
| `gradebook/views/reports.py:357` `report_remarks_edit` | refuse remarks for a leaver with no report card |
| `gradebook/tasks.py:548` class ZIP, `:117` one PDF, `:733` / `:813` distribution (SMS / email to parents) | `report_students` (never send one to a leaver's parents unless given) |
| `gradebook/views/remarks.py` (44, 207, 256) bulk remarks | `report_students` |
| `gradebook/views/analytics.py:171` class performance | `report_students` (a leaver's partial term doesn't pull averages down) |

Before starting, grep again for `scope.students(`, `students_in_term(`
and `TermReport.objects.filter(` in case something was added since.

### 4. Score sheets: marks after the last day

- Score sheet rows (`gradebook/sheet.py`, both teacher and admin sheets):
  a leaver shows "Left 12 Nov"; cells for assessments given after their
  last day are greyed, and not counted as missing marks (sheet `missing`,
  `marks_overview` in `gradebook/utils.py`).
- Saving a mark (`score_save` and import, `gradebook/views/scores.py`,
  `core/views.py` `import_scores`, `gradebook/views/import_export.py`):
  refused for a leaver on an assessment given after their last day: "Esi
  left on 12 Nov; this assessment was given on 20 Nov."
- Marks already entered like that are flagged on the sheet ("entered
  after they left") so an admin can clear them; nothing is cleared
  automatically.

### 5. Deleting a student: say why, and what to do

- `_student_delete_blocker` returns **every** reason, with counts: "5 marks
  in 3 subjects", "12 days on attendance registers", "1 invoice", "report
  cards for 2 terms", "class records from earlier years".
- The refusal is a dialog, not a toast (it has buttons):
  - **Still at the school**: "If they have left, use Record leaving: they
    come off class lists after their last day and off this term's report
    cards, and their records are kept." Button: **Record leaving**.
  - **Already left**: "They have already left: they are off class lists
    after their last day[, and won't get this term's report card]."
    Nothing more to do.
  - Always: "Only a student added by mistake or twice can be deleted.
    Clear their marks and attendance first, or ask for the two records to
    be merged."

### 6. Record leaving, easy to find

- Student page: **Record leaving** (or **Re-admit**) as a visible button
  beside Edit, not only in the ⋮ menu.
- Edit page, under Status: a **Record leaving** button opening the same
  form (the status field stays Active / Suspended only).

### 7. Tests

- Left mid-term, unticked: not on the report card list, ZIP, distribution
  or bulk remarks; no position; `out_of` one less; still on the score
  sheet and register up to the last day; subject results calculated.
- Ticked: on all of them, ranked.
- Left after the term ended: keeps that term's report card.
- Left before the term: on neither (as today).
- Already-left student with a TermReport from before: drops off the list
  at once; position cleared on recalculation; remarks kept; ticking "Give
  one" brings it back.
- Mark for a leaver on an assessment given after their last day: refused
  (sheet and import); one given before: saved; existing ones flagged.
- Missing-marks counts skip a leaver's assessments after their last day.
- Delete refusal lists every reason, offers Record leaving for a student
  at school, and says nothing more is needed for one who has left.
- Re-admit clears the choice.
- Record leaving button on the student and edit pages.

## Rollout

Deploy, then recalculate the classes with students who left this term so
positions and "out of" leave them out (reports say they're out of date
until then). Before deploying, list them with a read-only check: students
whose class record ended during the current term.

## Open questions

- A leaver's **subject results**: they're still calculated (step 3). Should
  they show anywhere besides the score sheet, e.g. a printable "record of
  marks so far" for the transfer letter? Not planned.
- **Suspended** students aren't leavers: they stay on report cards. Right?

## As built (2026-12-16)

Differences from the steps above:

- **The choice is stored on the term's report card**, not the class record:
  `TermReport.report_card_on_leaving` (migration `gradebook/0029`). It sits
  with that term's remarks, which is where every report card list looks.
  `records.set_report_card_on_leaving` creates the TermReport if needed and
  marks the class's results out of date; `readmit` clears it.
- Helpers: `students.rosters.left_during` / `last_days`;
  `gradebook.term_scope.without_report_card`, `report_card_students`,
  `left_without_report_card`, `after_leaving_refusal`, and
  `TermScope.report_students` / `report_students_taking_subjects`.
- Calculation: subject results are still worked out for a leaver, but
  their subject positions are cleared, they get no TermReport worked on,
  and an existing one has its position and "out of" cleared (remarks kept).
- The report cards page lists "Left this term: no report card (n)" under
  the class, with "Give one" for admins. A leaver's report card page says
  why there is none; PDF download and sending refuse.
- Distribution (page and task) keeps its status filter and also leaves out
  leavers without a report card; the class ZIP uses `report_card_students`.
  Grade-drop alerts already only go to active students: unchanged.
- Imports skip, and count, marks for tests given after a student's last
  day rather than refusing the whole file.
- Delete opens a dialog (GET `student_delete`): either every reason with
  counts and what to do, or a confirmation; the old toast is gone.
- Not built: a printable "marks so far" for a transfer letter (open
  question above).

Tests: `gradebook/test_leavers.py`, and `StudentDeleteTests` in
`students/tests.py`.
