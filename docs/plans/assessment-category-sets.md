# Plan: assessment categories by class level (category sets)

Status: built 2026-12-16 (not yet committed or deployed). Grade scales by
level are left for later (see the end).

### As built
- Migrations: `0026_category_sets` (tables, nullable link),
  `0027_categories_into_default_set` (data), `0028_category_set_required`
  (link required, names unique within a set). Three, not one: PostgreSQL
  refuses to alter a table in the transaction that just updated its rows,
  which broke undoing the migration. Checked forward, back to 0025 and
  forward again on the demo school.
- `gradebook/categories.py`: `set_for_level`, `set_for`, `categories_for`,
  `category_set_summaries`, `describe_levels` ("Creche 1–2, Basic 1–6"),
  and for calculations `in_one_set` and `set_of_marked`.
- **Calculations (found while building, not in the plan):** Calculate
  grades, the recalculation after a mark changes, and
  `SubjectTermGrade.calculate_scores` all take a subject's assessments in
  the term from *every* class (so a student's marks from a stream they left
  still count). With two sets that put the other set's categories in a
  grade's breakdown (an empty Exam column on Creche report cards) and made
  `categories_counted`'s "over 100" check drop retired categories
  school-wide. Each now counts one set: the class's, or for one student the
  set of the assessments they're marked in.
- `AssessmentCategory.save()` puts a category made without a set in the
  default set, so seed scripts, demo data and old tests needed no change.
- Settings: with one set the page looks as before, plus "Use different
  categories for some classes"; with more, a block per set with its levels.
  A level moved while its classes have assessments this term gets a toast
  naming the classes that keep their categories to the end of the term.
- **Not built:** making another set the default (the plan's step 4). The
  default set can be renamed but stays the default.
- Tests: `gradebook/test_category_sets.py`.

## Why

A school in production says one set of assessment categories doesn't fit
every class: Creche should have its own categories, and upper primary its
own. Today categories belong to the whole school:

- Every active category applies to every class, and their weights must add
  up to at most 100 across the school (`AssessmentCategory.clean`,
  `gradebook/views/setup.py` `_others_total`).
- Category names are unique school-wide (`unique_together = ['name']`), so
  Creche and Primary can't both have "Class Work".
- About 20 places read "the active categories" with no class in mind (list
  below).

## What already keeps past records safe

From the category-types work (`docs/plans/assessment-category-types.md`):

- Every `SubjectTermGrade` saves its breakdown when calculated
  (`category_scores`: name, short name, weight, type, order per category),
  and report cards are built from that (`build_result_columns`), not from
  today's settings.
- The Class Score + Exam layout groups categories by type (formative /
  summative), not by name, so classes with different categories still give
  report cards the same shape. A group with no categories is left out, so a
  set with no exam shows no Exam column.
- Each assessment (`Assignment`) points at its own category; categories are
  retired (`is_active=False`), never deleted, once used.
- Recalculating a locked term is refused (`TermScope.change_refusal`).

So past records don't depend on which categories a class uses today. What's
missing is the link between a class and its categories.

## Decisions

- **Category sets.** A set is a named group of categories whose active
  weights add up to at most 100 (e.g. "Early years": Class Work 40 +
  Observation 20 + End of Term 40; "Primary": CA 30 + Exam 70). Every
  category belongs to exactly one set.
- **By class level, not per class.** Each level (Creche 1, Nursery 2, KG 1,
  Basic 4, SHS 2, ...: `Class.level_type` + `level_number`) uses one set.
  All streams of a level use the same set, and a new class gets its level's
  set with nothing to set up. One set is the **default**: levels not given
  to another set use it.
- **Nothing changes on deploy.** The migration puts every existing category
  in one default set ("All classes"). A school that never makes a second set
  sees the settings page as today, plus a "Use different categories for some
  classes" link.
- **A class's categories for a term come from its marks.** Once a class has
  a mark in a term, that term uses the set its marked assessments'
  categories belong to, whatever its level uses now. Before its first mark,
  it uses its level's set. So:
  - moving a level to another set mid-term changes nothing for its classes
    that already have marks this term; the new set applies to them from
    next term, and at once to classes with no marks yet;
  - *changed after launch (Willi-Gif, Dec 2026):* this first went by
    assessments, not marks. Schools set up their categories after teachers
    have created the term's assessments, so a class with only empty
    assessments was stuck on the old set and the only way out was deleting
    them. Now empty assessments left in the old set are shown apart on the
    score sheet ("not this class's · move or delete"), take no marks (score
    entry and both imports refuse them) and don't count, until an admin
    moves each into the class's categories or deletes it
    (`gradebook.categories.outside_set`);
  - recalculating an earlier term (admin catch-up) uses that term's own
    categories, not today's;
  - no new table records which set a term used: the assessments already say.
- **Assessments only in the class's categories.** Creating or moving an assessment is
  refused if its category isn't in the class's set for that term, and marks
  can't go into one left in another set, so one class-term's marks never
  mix two sets (which is what makes the rule above sound).
- **A grade counts only the student's own assessments**: their class's
  that term, and any they have a mark in (they changed class). Calculations
  fetch a subject's assessments school-wide, and before this another
  class's assessment put an empty "–" column for its category on report
  cards (`class_id` in `gradebook.utils.calculate_category_scores`).
- **Names unique within a set**, not school-wide.
- **Grade scales stay as they are** (`GradingSystem`, Basic / SHS) for now.

## Steps

### 1. Models and migration (`gradebook`)

- New `AssessmentCategorySet`: `id` (UUID), `name` (unique), `is_default`
  (exactly one: a partial unique constraint on `is_default=True`), `order`,
  timestamps.
- New `CategorySetLevel`: `category_set` (FK, cascade), `level_type`,
  `level_number`; unique on (`level_type`, `level_number`), so a level is in
  at most one set. Levels with no row use the default set.
- `AssessmentCategory.category_set`: FK, `PROTECT` (a set with categories
  can't be deleted).
- Migration `0026_category_sets`:
  1. create the two tables and the FK as nullable;
  2. data: create the set "All classes" with `is_default=True` and put
     every category in it (active and retired). Reverse: delete the sets;
  3. make the FK non-null; replace `unique_together = ['name']` with a
     unique constraint on (`category_set`, `name`).
  No `Assignment`, `Score` or `SubjectTermGrade` row is touched.
- `AssessmentCategory.clean`: the weight total is over the category's own
  set, not the school.

### 2. One helper for "which categories does this class use"

In `gradebook/categories.py` (new, so `utils.py` doesn't grow):

- `set_for_level(level_type, level_number)`: the level's set, else the
  default.
- `set_for(class_obj, term)`: the set of the class's assessments in `term` if it
  has any, else `set_for_level(class_obj.level_type, class_obj.level_number)`.
- `categories_for(class_obj, term, *, include=())`: the active categories of
  `set_for(...)`, plus retired ones the term's assessments still use (what
  `categories_counted` does today, limited to the set), plus `include`
  (e.g. the category of an assessment being moved).
- `categories_counted(assignments)` keeps its contract but limits itself to
  the set of the given assessments, so a category from another set with assessments
  elsewhere can't push totals over 100.

Fold `gradebook/utils.py` `get_active_categories` (cached, no callers left)
into this or delete it.

### 3. Use it everywhere

Every place that reads categories school-wide:

| Where | What it's for | Change |
|---|---|---|
| `gradebook/sheet.py:51` | mark sheet columns | `categories_for(class, term)` |
| `gradebook/utils.py:439` `categories_counted` | what totals count | limit to the assessments' set (step 2) |
| `gradebook/views/calculations.py:89`, `gradebook/signals.py:149`, `SubjectTermGrade.calculate_scores` | Calculate grades, score-change recalculation | already go through `categories_counted` |
| `gradebook/utils.py:627` `get_all_categories_assessment_status` | assessment counts per category (min/max) | `categories_for(class, term)` |
| `gradebook/views/scores.py:692` `_category_options` | category choices when adding/moving an assessment | `categories_for(class, term, include=[moving's category])` |
| `gradebook/views/scores.py:847` `assignment_create`, `:916` `assignment_edit` | the category posted | refuse unless in `categories_for(class, term)` (keep `select_for_update`) |
| `gradebook/views/main.py:50` | gradebook home: "CA 30% + Exam 70%" line | one line per set in use, with the levels it covers |
| `core/views.py:3314` `my_grading` | teacher's grading page: assessments per category | group by each class's set |
| `gradebook/views/setup.py` (53, 152, 187, 425, 522, 571, 580, 593) | settings page, add/edit/reorder, presets | per set (step 4) |
| `gradebook/utils.py:521` `build_result_columns` | report card columns | no change: reads saved breakdowns and looks categories up by id |
| `seed_grading_data`, `schools/management/commands/_demo_helpers.py` | demo / seed data | create the default set first |

Before starting, grep again for `AssessmentCategory.objects`,
`assessment_category__is_active` and templates that loop over
`categories`, in case something was added since.

### 4. Settings page (`gradebook/views/setup.py`, category templates)

- With one set: as today, plus the "Use different categories for some
  classes" link, which creates a second set (named by the admin, starting
  empty or from a preset) and opens it.
- With two or more: one card per set, with its levels ("Creche 1, Nursery
  1-2, KG 1-2"), its categories and its total. The default set says "All
  other classes".
- Choosing levels for a set: a checklist of the levels the school has
  classes at, each showing the set it uses now. Moving a level that has
  classes with assessments this term says: "Creche 1 already has assessments this
  term in the current categories. It keeps them until the end of this term and
  uses Early years from next term." (Classes with no assessments yet switch at
  once.)
- A set's weights are checked on their own (at most 100; the existing
  "under 100" warning per set).
- Deleting a set: only with no categories that have assessments; its levels go
  back to the default. The default set can't be deleted; another set can be
  made the default.
- Presets (`CATEGORY_PRESETS`) apply to one set.

### 5. Report cards and results: check, don't change

`build_result_columns` gets its columns from the grades passed in. Check
each caller passes grades from one class and term, so a set's columns don't
mix with another's:

- report card (screen, print, PDF), class ZIP export, distribution;
- My Results (student) and the ward page (parent): if either shows several
  terms on one table, a student who moved from Creche to Basic 1 would get
  both sets' columns, mostly blank. In the per-category layout, build
  columns per term.

Class Score + Exam (the default layout) is unaffected.

### 6. Tests

- Migration: every category ends up in "All classes"; marks, totals and
  report card columns for an existing term are the same before and after.
- Two sets: Creche and Basic 4 classes see only their set's categories on
  the mark sheet, in Add assessment and on My Grading; Calculate grades totals
  each out of its own weights.
- An assessment in another set's category is refused (create and move).
- Weights: 100 in each of two sets is allowed; over 100 in one set isn't.
- Same category name in two sets is allowed; twice in one set isn't.
- Moving a level mid-term: a class with assessments keeps its set this term and
  gets the new one next term; a class with no assessments switches at once.
- Recalculating an earlier term after a level moved gives the same totals.
- A new class at a level uses that level's set; a level with no set uses
  the default.
- Report cards: a Creche set with no summative category shows no Exam
  column in Class Score + Exam layout.

## Rollout

1. Deploy with the migration: every school gets "All classes", no visible
   change.
2. For the school that asked: before term 2's first assessments, create "Early
   years" (Creche, Nursery, KG) and set its categories; leave the rest on
   "All classes" or split Primary / JHS as they want.
3. Term 1's report cards and any recalculation of term 1 keep using the
   categories term 1's assessments were in.

## Open questions

- Does the school want a separate set for JHS as well as Primary, or only
  Early years vs the rest? (Affects only their setup, not the build.)
- For Early years with no exam: is "Class Score" still the right report card
  heading, or should the early-years card say something else (e.g.
  "Assessment")? Today the heading is the same for every class.

## Later: grade scales by level

Creche report cards often use descriptive grades ("Excellent",
"Developing") rather than the Basic scale. `GradingSystem.level` only has
Basic and SHS, and the system is picked by that (`gradebook/signals.py:53`,
`gradebook/tasks.py:151`). The same level-to-set approach can give grade
scales per level later; not part of this plan.
