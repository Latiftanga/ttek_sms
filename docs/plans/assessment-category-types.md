# Plan: class score / exam category types, and report cards that don't change

Status: implemented 2026-12-09 (not yet deployed).

### As built
- `gradebook/migrations/0025_category_formative_summative.py` types `OTHER`
  categories and saved breakdowns and fills `class_score` / `exam_score`;
  `core/migrations/0031` adds `SchoolSettings.rc_score_layout` and sets
  schools that already exist to `per_category` (what their report cards
  showed, and first-term reports may be mid-distribution at deploy); new
  schools get `class_exam`.
- `AssessmentCategory.save()` fills a missing type from the name, so seed
  scripts and tests that don't say still get a valid type. The form requires it.
- `gradebook.utils.build_result_columns(grades, layout)` gives every report
  card, print, PDF, zip export, My Results and the ward page their columns
  (`ResultColumn`) and sets `grade.result_scores`, read by the
  `get_category_score` filter. `result_categories` and
  `attach_category_scores` are gone; `compute_report_category_scores*` are
  only the fallback for grades saved without a breakdown.
- `gradebook.utils.categories_counted(assignments)`: active categories plus
  retired ones the term's tests are in; used by Calculate grades, the
  score-change signal and `SubjectTermGrade.calculate_scores`.
- Calculating a locked term was already refused (`TermScope.change_refusal`),
  so step 5 needed no change there.
- The weight/type warning is shown at the top of the category edit form
  whenever the category has tests in earlier terms.
- Unused `AssessmentCategoryForm` removed.

## Why

Assessment categories belong to the whole school, not to a year. A school
that used CA (30) + EX (70) last year and moves to Class Test + Project Work
+ End of Term Exams this year changes the same table. Today that breaks last
year's report cards:

- The report card (screen, print, PDF, zip export) only shows categories
  that are **in use now**, and works each column out again from raw scores
  using **today's** weights (`gradebook/views/reports.py:109`,
  `gradebook/tasks.py:68`, `gradebook/tasks.py:582`). A retired category's
  column disappears; renaming a category or changing its weight changes old
  report cards.
- "Calculate grades" only counts active categories
  (`gradebook/views/calculations.py:84`, `gradebook/signals.py:143`) and runs
  on locked terms too, so recalculating an old term can wipe its totals,
  grades, positions and averages.

Ghana's report cards split marks into **Class Score** (formative: continuous
assessment / class work) and **Exam** (summative: the end-of-term exam).
If every category says which of the two it is, report cards from every year
can use the same two columns, whatever the categories were called.

## Decisions

- Every category is **Formative** (continuous assessment: class
  assignments, class tests, mid-term, group work, projects) or
  **Summative** (the end-of-term exam), the terms GES/NaCCA use. `OTHER` is
  removed. (A diagnostic type, for entrance or baseline tests that never
  count, was discussed and left for later. Entrance exams would belong in a
  future admissions feature.)
- Keep the stored values `CLASS_SCORE` / `EXAM` and only change the labels.
  Every saved grade breakdown (`SubjectTermGrade.category_scores`) already
  records `category_type`, so keeping the values means old data needs no
  rewrite apart from the `OTHER` cases.
- Report card layout is a school setting: **Class Score + Exam** (the
  default) or **a column per category**. The same setting applies to My
  Results and the parent's ward page. The transcript only shows term
  averages, so it isn't affected.
- Past terms show what was saved when their grades were calculated, not
  today's category settings.

## Production data (checked 2026-12-09)

One school has `OTHER` categories: `willi_gif` has Class Test 15, Project
Work 15 and End of Term Exams 40, all `OTHER`, all in use. The name rule below
types them correctly (two formative, one summative).

**Open:** those three add up to 70%. Check whether `willi_gif` has another
category; if it doesn't, their totals are out of 70. To check:

```bash
docker compose -f docker-compose.prod.yml exec -T web python manage.py shell <<'EOF'
from django_tenants.utils import schema_context
from gradebook.models import AssessmentCategory
with schema_context('willi_gif'):
    for c in AssessmentCategory.objects.order_by('order'):
        print(c.name, c.short_name, c.category_type, c.percentage, c.is_active)
EOF
```

## Steps

### 1. Category type: two choices, always set

- `gradebook/models.py` `AssessmentCategory.CATEGORY_TYPES`: only
  `CLASS_SCORE` labelled "Formative (class work / CA)" and `EXAM` labelled
  "Summative (end-of-term exam)".
  No default.
- Migration `gradebook/0025` (data, then field):
  - categories with type `OTHER`: `EXAM` if the name or short name contains
    "exam", otherwise `CLASS_SCORE`;
  - in each `SubjectTermGrade.category_scores` entry whose `category_type`
    is `OTHER`, write the new type, then fill `class_score` / `exam_score`
    from the entries. This uses saved numbers only: no grades are
    recalculated and `total_score` doesn't change;
  - then alter the field (choices, no default).
- Category form (`gradebook/views/setup.py` `_save_category`,
  `modal_category.html`): one required question, "Formative or summative?",
  with the two labels above as the choices. Shown as a Formative / Summative
  badge on the settings list. Report card columns keep the familiar names
  Class Score (formative) and Exam (summative).
- Starting setups (`CATEGORY_PRESETS`): give each entry its type (exam rows
  summative, the rest formative). Update `seed_grading_data` and
  `_demo_helpers` to match.
- Remove the leftover `category_type` field from `gradebook/forms.py` if that
  form is unused, otherwise limit its choices.

### 2. One way to read a term's categories

Add helpers in `gradebook/utils.py` and use them everywhere a report or
result is built, instead of `AssessmentCategory.objects.filter(is_active=True)`:

- `term_categories(grades)`: the columns for a set of grades, taken from
  their saved breakdowns (name, short name, weight, type, order). It also
  includes active categories, so a column shows as blank rather than
  missing. This extends the existing `result_categories()`.
- `grade_breakdown(grade)`: per-category score, Class Score and Exam for one
  grade, read from `category_scores`. Older grades with an empty breakdown
  fall back to working it out from the scores (today's behaviour).
- **Blank vs zero:** `calculate_category_scores()` saves `0.0` for a category
  that has tests but nothing marked for the student, and the screen then
  shows a real 0 where it should show "-". Fix it to save `None` there. For
  breakdowns already saved, "-" is shown when the student has no marked
  score in that category for the term (checked against Score rows in the
  same one-query fetch).

### 3. Report cards read the saved breakdown

- `gradebook/views/reports.py` (`_get_student_report_data`, the print view),
  `gradebook/tasks.py` (`generate_report_pdf`, `export_class_reports_zip`):
  columns from `term_categories()`, numbers from `grade_breakdown()`.
  `compute_report_category_scores*` become the fallback for empty breakdowns
  only.
- Templates `partials/report_card.html`, `report_card_print.html`,
  `report_card_pdf.html`: two layouts.
  - Class Score + Exam: header shows each column's share (for example
    "Class Score (30)" and "Exam (70)"), taken from the term's own weights,
    so last year prints 30/70 even if this year is 40/60.
  - Per category: one column per category, as now.
- `core/views.py` My Results (`:4458`) and ward page (`:4873`) plus their
  templates: same setting, same helpers.

### 4. Report card setting

- `core/models.py` `SchoolSettings`: `rc_score_layout`, choices
  `class_exam` (default) / `per_category`. Core migration.
- Report card settings form (`report_card_config_update`, settings
  template): a choice with a one-line example of each layout.

### 5. Past terms stay as they were

- `calculate_grades` and `calculate_class_grades`
  (`gradebook/views/calculations.py:516`, `:550`): refuse on a locked term
  ("Grades are locked for <term>. Unlock them to recalculate.").
- `gradebook/views/calculations.py:84` and `gradebook/signals.py:143`: use
  the categories the term's tests belong to (active or not), not only the
  active ones. A retired category still counts for the terms that used it.
- Category settings: when a category has tests in an earlier term, editing
  its weight or type shows a warning: "This changes results for <terms> if
  they are recalculated. Lock those terms first, or make a new category."
  This is a warning, not a block. Retiring the category (turning off "in
  use") is the recommended way to move to a new setup.

### 6. Tests (`gradebook/tests.py`, `core/tests.py`)

- Migration: `OTHER` → type by name; breakdown entries retyped;
  `class_score` / `exam_score` filled; `total_score` unchanged.
- Year change: grade a term with CA 30 / EX 70, lock it, retire both, add
  three new categories with other weights. The old report card (screen,
  PDF context, zip context, My Results, ward page) still shows CA/EX with
  the same numbers, total, grade and position, in both layouts.
- Renaming or reweighting a category doesn't change a locked term's report.
- Calculating a locked term is refused; calculating an unlocked past term
  still counts its retired categories.
- Class Score + Exam always add up to the total.
- Blank vs zero: nothing marked shows "-"; a marked 0 shows 0.
- Category form requires a type; presets set it.

## Changing categories between terms

Example: Term 1 uses CA (formative) + EX (summative); Term 2 uses Class
Assignments, Mid-term, Group Work (formative) + End of Term (summative). Each
term's report card shows its own categories, because each test belongs to a
category and each term's grades save their own breakdown:

| Layout | Term 1 | Term 2 |
|---|---|---|
| Class Score + Exam | Class Score (CA) · Exam (EX) | Class Score (Class Assignments + Mid-term + Group Work) · Exam (End of Term) |
| Per category | CA · EX | Class Assignments · Mid-term · Group Work · End of Term |

What the school should do, also shown as a short note on the category
settings page:

1. Finish Term 1: calculate grades and lock the term.
2. Retire CA and EX (turn off "in use"); don't rename or edit them. Retiring
   also frees their share, since active categories can't add up past 100.
3. Create the new categories, choosing formative or summative for each
   (mid-term is usually formative).
4. Don't switch in the middle of a term: tests already in CA stay in CA, so
   that term would show both sets.

Year average, position, promotion and transcript use each term's total, so
they're unaffected.

## Rollout

1. Deploy. The migration runs on deploy and types `willi_gif`'s categories.
2. Tell schools to **lock last year's terms** before changing categories, and
   to retire old categories rather than rename them.
3. Spot-check one past report card per school in both layouts.

## Not in this change

- Diagnostic / non-counting categories.
- Entrance exams (needs an admissions feature).
- A per-test "doesn't count" switch.
