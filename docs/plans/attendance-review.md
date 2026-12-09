# Attendance review (Dec 2026)

Status: done (Steps A, B and C).

Found by using the registers as a teacher (phone) and an admin (laptop).

## Step A: don't lose a register (done)

- **A copy on the device.** Every tap is copied to localStorage
  (`static/js/attendance-take.js`, key: the form's post URL + date). Opening
  the register again brings an unsaved copy back, with a note above Save and
  "Discard it". If the school's copy changed since, the note says so.
- **No connection.** Save keeps the copy and says so above the Save button
  (`academics/includes/attendance_sync_note.html`). It is sent by itself on
  the browser's `online` event, or every 30 s while the phone thinks it's
  online but the send failed (dead signal). Saving is a whole-register
  upsert, so sending twice is harmless.
- **"Saved" means saved.** `save_attendance_records` adds the
  `X-Attendance-Saved` header; only that drops the copy. A refusal
  (`blocked_redirect`, a 204) and unrelated requests no longer count.
- **Leaving unsaved.** Asked in `htmx:confirm` (back arrow, Cancel, another
  date, the menu); `beforeunload` for full page loads. Mobile browsers often
  skip `beforeunload`, which is why the copy is the real safety net.
- **Nothing over Save.** The "term ended / not a school day, showing X"
  note is on the page (`date_notice`), not a toast. The register's form has
  `data-handles-offline`, so base.html's offline/timeout/error pop-ups leave
  it alone.

Research: offline attendance apps write to the device first, queue, send
when back online, and say what's pending (Clappia, Kaymbu, Google's
offline & sync guidelines); MDN: `beforeunload` is unreliable on mobile.

## Step B: clear for non-tech teachers (done)

- Status buttons in words, Present / Late / Absent / Excused
  (`academics/includes/attendance_status_buttons.html`, both registers).
  Everyone starts as Present; the teacher taps the exceptions.
- "Everyone present", with late / absent / excused for the whole class
  behind "Mark all as…"; those ask first ("Mark all 20 students
  absent?"), since one tap used to mark a whole class absent.
  The count so far in words: "19 present · 0 late · 1 absent · 0 excused"
  (`academics/includes/attendance_bulk_bar.html`).
- "Saved" says what was saved: "Attendance saved for B1: 19 present,
  1 absent." (`register_summary`; it used to give rows written, "(1 records)"
  after changing one student).
- My Attendance: a subject teacher is told why there's no register ("Each
  class's daily register is taken by its class teacher…") instead of
  "No Classes Assigned" under "11 Classes"; tiles count registers to take;
  tabs in words on phones (date / Summary / History); "Class teacher" not
  "Homeroom"/"HR"; "Not done" not "Pending"; "registers" not "sessions";
  "19 present" not "19P"; "–" rather than a red 0% before anything is taken.
- A teacher who takes no register on any day (not a class teacher of an
  active class, no lesson in a per-lesson class:
  `academics.utils.teacher_takes_registers`) has no Attendance menu link
  (`user_requires: 'takes_registers'`). By an old link, My Attendance only
  says why: no tabs, summary, history, date menu, catch-up note or tips.
  Their Summary only repeated their class teachers' registers, which the
  admin's attendance pages show anyway.
- For one who does, the catch-up note shows only when that day has a
  register; a lesson teacher with no lesson that day reads "Nothing to take
  on this day", not "you aren't class teacher".
- My Classes: "Class teacher" rather than "Homeroom" there too.
- Admin attendance list: "0 of 23 days taken" (it read as students next to
  "20 students").
- "Everyone present" no longer stretches across a laptop screen (its
  `md:` classes weren't in the built CSS).

## Step C: one register (done)

- `academics/includes/attendance_register.html` is the register: header
  (Back, class, date menu, Taken), notes, bulk bar, students, Save bar,
  script. The teacher's (`core/teacher/partials/take_attendance_content.html`)
  and the admin's (`academics/partials/modal_attendance_take.html`: own
  page, class Attendance tab, changing a saved day, a lesson) are wrappers
  that say only where it saves, where Back goes and where the date menu
  leads (`register_*`, listed at the top of the include).
- One look everywhere: the teacher's card. The admin's edge-to-edge
  negative margins for each place it opened, and its colour strip, are gone.
- Back/Cancel that isn't htmx calls `attendanceBack()`: closes the pop-up
  it's in (asking first if unsaved), else follows the link.
- A class with no students says so instead of an empty register.
- `class_attendance_history` opened by its address goes to the class's
  Attendance tab (it's only a pop-up's content). Nothing links to that
  pop-up any more; it could be removed.
- Fits a 360px phone: "Everyone present" drops its icon there.
