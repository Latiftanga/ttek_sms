# Plan: score entry that works on a phone

Status: done 2026-12-09. Steps 1-3 as planned; steps 4-5 replaced by
"One page, two tabs" below, after a review of the three view modes.

### One page, two tabs (replaces steps 4-5)
Three icon-only modes (Mark a test, Table, Student) were one too many for
teachers who aren't at ease with computers, and they looked and spoke
differently. Now:
- Two tabs in words: **Enter marks** (Mark a test) and **All marks** (the
  table). `gradebook/includes/score_tabs.html`, on the teacher's page and
  the admin's. Phones open on Enter marks, computers on All marks; the
  last tab picked is remembered (score_layout cookie).
- One student's card is no longer a mode: tap a name in All marks.
  `gradebook/includes/student_marks.html` (+ `student_card_context()`)
  replaces the teacher's inline Student View and the admin's
  score_form_student.html copy: "← All marks", Previous/Next, swipe, a jump
  list, "Student 2 of 8", "2 of 3 tests marked". The per-test comment box
  the admin's copy had is gone: comments were saved but shown nowhere.
- Menu in words, the same everywhere: History of changes, Write report
  card remarks, Download marks (Excel), Upload marks from Excel. No CSV
  download (uploading a CSV still works).
- Same words throughout: "test", "marks", "Marks save as you type, even
  offline"; "· full" is "Test limit reached".
- Kept: the term line above the title. The top bar's term only shows the
  term; this line is how a teacher reaches an earlier term.
- Not done: moving between students in the card still loads from the
  server (not offline), as before.
- The admin's score page (gradebook:score_entry) matches: header "Marks"
  with the lock in a ⋮ term menu (confirmation kept), class and subject
  side by side, then the same tabs (with the class's menu on their row)
  and the same card. Opening /gradebook/scores/<class>/<subject>/ (or a
  student's card) directly, or refreshing it, shows the whole page with
  the class and subject picked (`_render_score_area`); picking puts that
  address in the browser.
- `gradebook/includes/mark_boxes.html`: what Enter marks and the card
  share (big box look, bottom error message, score-entry.js set-up).
  score-entry.js keeps one `callbacks` object for the visit: its page-wide
  handlers are attached once, so a fresh object per view left them calling
  a view that was gone (a mark the server refused showed no message after
  switching tabs).
- "Assessment", not "test", for what teachers record (a test reads as a
  class test or the exam only). The form's date is "Date given": the day
  the class did it; when it was entered is created_at, filled in itself.
- The term line is a plain bordered select. The see-through (ghost) one
  let the page show through its open list: DaisyUI's list takes the
  select's background.

### Step 3 as built
- `gradebook/includes/mark_test.html`, used by the teacher's page
  (`core:enter_scores`) and the admin's (`gradebook:score_entry_form`).
  Test list grouped by category with live "n/m marked"; per test a sticky
  header (all tests, name: tap to change or delete, progress, previous/next),
  find box focused on open, "Only blank marks" on by default, and a
  "Name: mark · Tap to change" line for the mark just entered.
- Find matches every word typed against first name, surname and admission
  number. Enter goes to the mark box only when one student is left (or the
  box is empty: the first in the list). Enter on the mark saves it and goes
  back to the find box, cleared; a wrong mark (over the maximum) stays put.
- Every test's rows are on the page (`sheet['by_test']` from
  `build_score_sheet`), one shown at a time; mark boxes are ordinary
  `.score-input`s, so saving, offline and validation are score-entry.js.
  The last test opened is remembered per class and subject (localStorage).
- Layout: `score_layout()` in gradebook/views/scores.py. `?view=` picks;
  else the `score_layout` cookie (set when the teacher switches); else
  phones (User-Agent "Mobi" or Sec-CH-UA-Mobile) get Mark a test and other
  screens the table. A cookie rather than localStorage so the server sends
  the right layout first time. The teacher's page has a three-button
  switcher (Mark a test · Table · Student); the admin's page a menu item.


### Step 2 as built
- `{% gradebook_term_bar compact=True %}` on the teacher's entry page and
  the admin score entry page: one slim term picker while on the current
  term; an earlier term still gets the full bar (view-only, catch-up and
  lock notes matter there).
- Removed the "Student View is easier on a phone" tip and the admin page's
  automatic switch to Student View on narrow screens (`?view=mobile` still
  works for old links). The teacher page's subtitle no longer repeats the
  term.
- Students in the score sheet show as "Mensah, Yusuf" with the admission
  number on every screen size (phones showed "Mensah, Y.", and the demo
  class has two Yusuf Mensahs).
- On a 393 x 727 phone viewport the first mark box moved from 462 px to
  323 px down. The rest is the table's two header rows, which step 3
  replaces on phones.

### Step 1 as built
- Mark boxes: `w-20 px-1` in the table (was 56 px), `w-24 px-2` in Student
  View. Classes already in the built CSS (the committed
  `theme/static/css/dist/styles.css` isn't rebuilt on deploy, so new
  arbitrary classes would need a rebuild). On a 393 px phone no value is
  cut off (was 13 of 16).
- `score-entry.js`: `enterkeyhint` next / done; Enter and the arrow keys
  scroll the next box into view; up / down never change a mark (number
  boxes otherwise add or take 1); left / right move to the neighbouring
  test only while the mark is still all selected; scrolling the page over
  a mark being typed takes the cursor out of it, so the wheel can't change
  it.

## Why

Teachers type marks every day, mostly on phones. They mark one test for
the whole class from a pile of scripts or exercise books, then enter that
test's marks one book at a time. The books are in no particular order, so
for each one the teacher has to find the student, not go down the list. Checked on a 393 px phone (demo school, B1 English):

- **Marks are cut off**: 13 of 16 boxes clip their value (18.85 shows as
  "18.8"). The boxes are 56 px wide.
- **The phone is steered the wrong way**: a "Student View is easier on a
  phone" banner (teacher portal) and an automatic switch to Student View
  (admin gradebook). Student View is one student, all tests, so entering
  one test for 40 students takes 40 page loads, which fails offline.
- **Little room for marks**: the first mark box starts 462 px down an
  851 px screen (term card, title, banner). With the keyboard open, 2-3
  students are visible.
- **Too wide**: even 2 tests make the table 602 px in a 325 px space.
- **No "Next" on the keypad**: Enter already moves down, but without
  `enterkeyhint` phones show a plain return key.
- **The same screen three times**: Student View is in
  `gradebook/partials/score_form_student.html` and again inside
  `core/teacher/partials/enter_scores_content.html`; the table is shared
  (`gradebook/includes/score_sheet.html`).

Phone grading elsewhere works per assignment: open one, enter each
student's grade (Google Classroom's app; bulk grading is on computers).

## Decisions

- On phones the entry page opens in **Mark a test**: pick a test, then one
  box per student. The table stays the default on wider screens; either
  can be picked from the page and the choice is remembered per device.
- While marking, the screen shows only the mark being entered (no running
  results). Results, totals and averages are in the table and the
  Overview tab.
- Student View stays, for one student's late script, as one shared copy.

## Steps

### 1. Quick fixes (table and Student View)

- Mark boxes wide enough for "100.25" (about 5 characters plus padding):
  `score_sheet.html` and both Student View copies.
- `enterkeyhint="next"` on every mark box, `"done"` on the last one in the
  column / card.
- After Enter, scroll the next box into view above the keyboard
  (`scrollIntoView({block: 'center'})`) as well as focusing it.
- Desktop table: arrow keys move between cells (up/down: same test, next
  or previous student; left/right: neighbouring test). Not while a value
  is half-typed in a way that arrow keys edit (left/right only when the
  cursor is at the start or end of the value).

### 2. Less chrome above the marks

- `gradebook_term_bar`: a compact form for entry pages (one line: "First
  Term 2026/27 ▾", catch-up and view-only notes as a small badge) used on
  the teacher's entry page and the admin score entry page. Other pages
  keep the full card.
- Remove the "Student View is easier on a phone" banner, and the admin
  page's automatic switch to Student View on narrow screens.
- Target: first mark box in the top third of a 393 x 851 screen.

### 3. Mark a test (phone default): find, enter, repeat

New include `gradebook/includes/mark_test.html`, rendered instead of the
table when the layout is `test` (`?layout=test`, chosen by the page from
the remembered choice or the screen width; links keep it).

- **Test list** (first screen): tests grouped by category, each with "out
  of", date and progress ("12/40 marked"), and "+ Add a test" (the
  existing add form).
- **One test**: a header that stays at the top while scrolling: test name,
  "out of 20", progress bar, ‹ › to the previous / next test, back to the
  list, and a **Find student** box, focused when the test opens.
- **Find, enter, repeat** (books come in any order):
  1. Typing narrows the list to students whose first name, surname (any
     order) or admission number matches ("kof" shows Kofi Mensah and Kofi
     Boateng).
  2. Enter, when exactly one student matches, or tapping a name, moves to
     that student's mark box (number keypad). With two or more matches
     Enter does nothing, so a mark never lands on the wrong student.
  3. Typing the mark and pressing Done saves it and returns to the find
     box, cleared, for the next book.
  4. "Show only blanks" is on by default, so marked students drop out of
     the list and the remaining names show whose books are missing. Off,
     every student is listed, to correct a mark (the change history keeps
     the old one).
- Names show as "Kofi Mensah" (as written on exercise books); the find box
  matches either order.
- All tests' rows are in the page and shown one test at a time (Alpine),
  so moving between tests is instant and works offline. Each mark box
  appears once on the page, with the same class and data attributes as the
  table's, so saving, offline queueing, validation and error messages are
  the existing `score-entry.js` code.
- Change or delete a test from its header (the existing edit form).
- The last test viewed is remembered per class and subject, like the
  table's category tab.
- The keypad Next and arrow keys (step 1) stay for the table and for books
  that do come in class-list order.

### 4. One Student View

- One include used by both the admin and teacher pages.
- Previous / Next switch students in the page (all students' cards
  rendered, one shown) instead of loading a page, so it works offline.
  With very large classes (over 60), keep loading per student.

### 5. Layout switcher

- One control on the entry page: Mark a test · Table · Student. Remembered
  in localStorage per device; phones default to Mark a test, wider screens
  to Table. (Done in step 3, remembered in a cookie; what's left is the
  admin page's Student View joining the same switcher, with step 4.)

## Tests

- View tests: `?layout=test` renders one row per student per test, one
  box per score; the table renders as before; Student View renders from
  one include on both pages.
- Marks render unclipped values (box width class) and carry
  `enterkeyhint`.
- Saving from Mark a test uses the same endpoint (an existing save test,
  posted from the new layout's markup).
- Find box (Playwright): "kof" narrows to the Kofis; Enter with two
  matches doesn't move; with one it focuses that student's box; Done saves
  and returns to a cleared find box; the marked student leaves the list.
- Screenshots on a 393 px phone before and after (Playwright, local), with
  the first box's position measured.

## Not in this change

- Absent / excused marks (blank and 0 stay as they are).
- Feedback per mark in Mark a test (Student View keeps it).
