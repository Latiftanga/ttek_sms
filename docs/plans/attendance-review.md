# Attendance review (Dec 2026)

Status: Step A done; B and C to do.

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

## Step B: clear for non-tech teachers (to do)

- A teacher who isn't a class teacher sees "No Classes Assigned" under
  "11 Classes": say only class teachers take the daily register.
- P / L / A / E and "All L / All A / All E" in words; ask before marking
  the whole class absent.
- "Homeroom" → "Class teacher"; "Rate (30d)"; "(20 records)" → students;
  "0/23 marked" → days.
- Date picker wraps on a phone; icon-only tabs on My Attendance.

## Step C: one register (to do)

- `core/teacher/partials/take_attendance_content.html` and
  `academics/partials/modal_attendance_take.html` are two copies of the same
  register (they already share the script).
- `class_attendance_history` opened by its address renders unstyled (it's
  a modal fragment).
