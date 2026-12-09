// Shared by academics/templates/academics/partials/modal_attendance_take.html
// and core/templates/core/teacher/partials/take_attendance_content.html - both
// pages save the same session/student/status shape and share this markup
// contract on #attendance-form:
//   - .student-row[data-name][data-adm], each containing input[type=radio]
//     status buttons (values P/L/A/E; academics/includes/
//     attendance_status_buttons.html) and buttons calling markAll(status)
//     (academics/includes/attendance_bulk_bar.html)
//   - #present-count / #late-count / #absent-count / #excused-count
//   - #student-search (calls filterStudents(value)) and #search-scope-hint
//   - optional #progress-present/-late/-absent/-excused (only the modal has
//     these; updateSummary() no-ops that part when they're absent)
//   - #attendance-sync-note (academics/includes/attendance_sync_note.html),
//     where what hasn't reached the school yet is said; the server marks a
//     save that went through with the X-Attendance-Saved header
//
// Wrapped in an IIFE: this script is re-fetched every time its owning
// partial is swapped back in (e.g. changing the date), and top-level
// const/function declarations would otherwise collide with the previous
// injection's on a second load.
(function () {
    const form = document.getElementById('attendance-form');
    if (!form) return;

    const totalStudents = document.querySelectorAll('.student-row').length;
    const hasProgressStrip = !!document.getElementById('progress-present');

    function updateSummary() {
        let present = 0, late = 0, absent = 0, excused = 0;
        form.querySelectorAll('input[type="radio"]:checked').forEach(r => {
            if (r.value === 'P') present++;
            else if (r.value === 'L') late++;
            else if (r.value === 'A') absent++;
            else if (r.value === 'E') excused++;
        });
        document.getElementById('present-count').textContent = present;
        document.getElementById('late-count').textContent = late;
        document.getElementById('absent-count').textContent = absent;
        document.getElementById('excused-count').textContent = excused;

        if (hasProgressStrip) {
            const pct = n => totalStudents > 0 ? (n / totalStudents * 100) + '%' : '0%';
            document.getElementById('progress-present').style.width = pct(present);
            document.getElementById('progress-late').style.width = pct(late);
            document.getElementById('progress-absent').style.width = pct(absent);
            document.getElementById('progress-excused').style.width = pct(excused);
        }
    }

    function updateRowBackground(radio) {
        const row = radio.closest('.student-row');
        if (!row) return;
        row.classList.remove('bg-success/10', 'bg-warning/10', 'bg-error/10', 'bg-info/10');
        if (radio.value === 'P') row.classList.add('bg-success/10');
        else if (radio.value === 'L') row.classList.add('bg-warning/10');
        else if (radio.value === 'A') row.classList.add('bg-error/10');
        else if (radio.value === 'E') row.classList.add('bg-info/10');
    }

    // Lives on window, not a per-injection closure variable - this script
    // re-runs every time its partial is swapped back in (e.g. changing the
    // date, per the file header above), and the window-level listeners
    // registered below are only ever attached once (guarded further down).
    window.attendanceFormDirty = false;

    // --- A copy of the register on this device until the school has it ---
    // Every tap is copied to localStorage, so a lost connection, a closed
    // tab or a flat battery doesn't lose the marking: it comes back next
    // time the register is opened. Saving is a whole-register upsert, so
    // sending the same copy twice is harmless - which is what makes
    // sending it again by itself when the connection returns safe.
    const DRAFT_PREFIX = 'attendance-draft:';
    const DRAFT_MAX_AGE = 14 * 24 * 3600 * 1000;
    const dateInput = form.querySelector('input[name="date"]');
    const draftKey = DRAFT_PREFIX + (form.getAttribute('hx-post') || location.pathname) + '|' + (dateInput ? dateInput.value : '');
    const note = document.getElementById('attendance-sync-note');
    // "phone" says it best to most teachers; "computer" on a mouse
    const DEVICE = window.matchMedia && matchMedia('(pointer: coarse)').matches ? 'phone' : 'computer';

    function readStatuses() {
        const out = {};
        form.querySelectorAll('input[type="radio"]:checked').forEach(r => { out[r.name] = r.value; });
        return out;
    }
    function applyStatuses(statuses) {
        Object.keys(statuses).forEach(name => {
            const radio = form.querySelector(`input[type="radio"][name="${CSS.escape(name)}"][value="${statuses[name]}"]`);
            if (!radio) return;
            radio.checked = true;
            updateRowBackground(radio);
        });
        updateSummary();
    }
    function loadDraft() {
        try { return JSON.parse(localStorage.getItem(draftKey) || 'null'); } catch (e) { return null; }
    }
    function storeDraft(pending) {
        try {
            const old = loadDraft();
            localStorage.setItem(draftKey, JSON.stringify({
                statuses: readStatuses(),
                base: old ? old.base : serverState,
                at: Date.now(),
                pending: pending === undefined ? !!(old && old.pending) : pending,
            }));
        } catch (e) { /* storage full or blocked: the register still saves normally */ }
    }
    function clearDraft() {
        try { localStorage.removeItem(draftKey); } catch (e) { /* ignore */ }
    }
    // Copies left from long ago (a register never saved) aren't kept for ever
    try {
        Object.keys(localStorage).forEach(k => {
            if (!k.startsWith(DRAFT_PREFIX)) return;
            const d = JSON.parse(localStorage.getItem(k) || 'null');
            if (!d || Date.now() - d.at > DRAFT_MAX_AGE) localStorage.removeItem(k);
        });
    } catch (e) { /* ignore */ }

    function when(at) {
        const d = new Date(at);
        const time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
        return d.toDateString() === new Date().toDateString()
            ? time : d.toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' }) + ', ' + time;
    }
    const NOTE_STYLES = ['bg-warning/20', 'bg-error/10', 'text-error', 'bg-info/10'];
    function showNote(kind, text, withDiscard) {
        if (!note) return;
        note.classList.remove('hidden', ...NOTE_STYLES);
        note.classList.add(...({ kept: ['bg-warning/20'], offline: ['bg-error/10', 'text-error'], sending: ['bg-info/10'] }[kind]));
        const span = note.querySelector('[data-text]');
        span.textContent = text;
        if (withDiscard) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'link font-semibold ml-1';
            btn.textContent = 'Discard it';
            btn.addEventListener('click', () => {
                if (!confirm(`Discard the marking kept on this ${DEVICE} and go back to what the school has?`)) return;
                clearDraft();
                applyStatuses(JSON.parse(serverState));
                window.attendanceFormDirty = false;
                hideNote();
            });
            span.appendChild(document.createTextNode(' '));
            span.appendChild(btn);
        }
    }
    function hideNote() { if (note) note.classList.add('hidden'); }

    // What the school has for this day, as the page arrived
    const serverState = JSON.stringify(readStatuses());

    // A copy left from before: put it back and say so
    const draft = loadDraft();
    if (draft && JSON.stringify(draft.statuses) === serverState) {
        clearDraft();  // the school already has exactly this
    } else if (draft) {
        applyStatuses(draft.statuses);
        window.attendanceFormDirty = true;
        let text = `Not saved yet: your marking from ${when(draft.at)} was kept on this ${DEVICE} and is back. Check it and tap Save Attendance.`;
        if (draft.base !== serverState) {
            text += ' Someone has saved this day since, so check carefully.';
        }
        showNote('kept', text, true);
    }

    form.addEventListener('change', () => {
        window.attendanceFormDirty = true;
        storeDraft();
    });

    // Saving: Save is pressed -> the copy is marked to send. No connection
    // -> say so and send it when the connection comes back. Only the
    // server's "saved" (X-Attendance-Saved) drops the copy.
    const OFFLINE_TEXT = `No connection, so the attendance isn't saved yet. It's kept on this ${DEVICE} and will be sent when you're back online.`;
    form.addEventListener('htmx:beforeRequest', e => {
        if (e.detail.elt !== form) return;
        storeDraft(true);
        if (!navigator.onLine) {
            e.preventDefault();
            showNote('offline', OFFLINE_TEXT);
        }
    });
    // The phone can think it's online on a dead signal, and then no
    // 'online' event ever comes: try again every 30 seconds while it's
    // waiting, for as long as this register is on the page.
    let retryTimer = null;
    function retryLater() {
        clearTimeout(retryTimer);
        retryTimer = setTimeout(() => {
            if (!document.body.contains(form)) return;
            if (navigator.onLine) form.dispatchEvent(new CustomEvent('attendance:online'));
            else retryLater();
        }, 30000);
    }
    form.addEventListener('htmx:sendError', e => {
        if (e.detail.elt !== form) return;
        showNote('offline', OFFLINE_TEXT);
        retryLater();
    });
    const RETRY_TEXT = `Couldn't save just now. Your marking is kept on this ${DEVICE}; tap Save Attendance to try again.`;
    form.addEventListener('htmx:timeout', e => { if (e.detail.elt === form) showNote('offline', RETRY_TEXT); });
    form.addEventListener('htmx:responseError', e => { if (e.detail.elt === form) showNote('offline', RETRY_TEXT); });
    form.addEventListener('htmx:beforeOnLoad', e => {
        if (e.detail.elt !== form) return;
        if (e.detail.xhr && e.detail.xhr.getResponseHeader('X-Attendance-Saved')) {
            clearDraft();
            clearTimeout(retryTimer);
            window.attendanceFormDirty = false;
            hideNote();
        }
    });
    // Sent by the one window 'online' listener below
    form.addEventListener('attendance:online', () => {
        const d = loadDraft();
        if (!d || !d.pending || !window.htmx) return;
        showNote('sending', 'Back online: sending the attendance…');
        htmx.trigger(form, 'submit');
    });

    // Called from inline onclick/oninput attributes, so must stay global.
    window.filterStudents = function (query) {
        const q = query.toLowerCase().trim();
        let visible = 0;
        document.querySelectorAll('.student-row').forEach(row => {
            const name = row.dataset.name || '';
            const adm = row.dataset.adm || '';
            const show = !q || name.includes(q) || adm.includes(q);
            row.style.display = show ? '' : 'none';
            if (show) visible++;
        });
        const hint = document.getElementById('search-scope-hint');
        if (!hint) return;
        if (q) {
            hint.textContent = `"Everyone present" and "Mark all as…" apply only to the ${visible} student${visible === 1 ? '' : 's'} shown.`;
            hint.classList.remove('hidden');
        } else {
            hint.classList.add('hidden');
        }
    };

    // Only touches rows currently visible under the search filter - a
    // teacher who searched down to one student to fix a mistake shouldn't
    // have "All Present" silently re-mark the whole class.
    window.markAll = function (status) {
        const rows = Array.from(document.querySelectorAll('.student-row'))
            .filter(row => row.style.display !== 'none');
        if (!rows.length) return;
        // Present is how a register starts, so undoing it costs nothing;
        // the others change a whole class with one tap, so ask first
        const word = { L: 'late', A: 'absent', E: 'excused' }[status];
        if (word) {
            const who = rows.length === document.querySelectorAll('.student-row').length
                ? `all ${rows.length} students` : `the ${rows.length} student${rows.length === 1 ? '' : 's'} shown`;
            if (!confirm(`Mark ${who} ${word}?`)) return;
        }
        rows.forEach(row => {
            const radio = row.querySelector(`input[type="radio"][value="${status}"]`);
            if (!radio) return;
            radio.checked = true;
            updateRowBackground(radio);
        });
        window.attendanceFormDirty = true;
        updateSummary();
        storeDraft();
        if (navigator.vibrate) navigator.vibrate(50);
    };

    form.querySelectorAll('input[type="radio"]').forEach(r => {
        r.addEventListener('change', function () {
            updateRowBackground(this);
            updateSummary();
            if (navigator.vibrate) navigator.vibrate(20);
        });
    });
    updateSummary();

    // These are window/document.body-level listeners, which - unlike the
    // per-form listeners above - are never torn down when this partial gets
    // swapped out for a new date, since window and body themselves are
    // never replaced. Attached once; they act on whichever register is on
    // the page now.
    if (!window._attendanceFormHandlersAttached) {
        window._attendanceFormHandlersAttached = true;
        const LEAVE = "This attendance isn't saved yet. Leave anyway?\n\nYour marking is kept here for when you come back.";
        // A full page load (closing the tab, typing an address)
        window.addEventListener('beforeunload', e => { if (window.attendanceFormDirty) e.preventDefault(); });
        // The back arrow, Cancel, another date, the menu: htmx swaps the
        // page in place, so beforeunload never fires for these. Asked in
        // htmx:confirm, before the request starts: by htmx:beforeRequest
        // the page's loading cover (base.html) is already up, and stays
        // up over everything if the request is then called off.
        document.body.addEventListener('htmx:confirm', e => {
            const current = document.getElementById('attendance-form');
            if (!current || !window.attendanceFormDirty) return;
            const elt = e.detail.elt;
            if (elt === current || current.contains(elt)) return;
            const target = e.detail.target;
            if (!target || !target.contains(current)) return;  // e.g. a background refresh elsewhere
            e.preventDefault();
            if (confirm(LEAVE)) {
                window.attendanceFormDirty = false;
                e.detail.issueRequest(true);
            } else {
                window._navClickPending = false;  // base.html's "a menu link was tapped"
            }
        });
        window.addEventListener('popstate', () => {
            if (window.attendanceFormDirty && !confirm(LEAVE)) {
                history.pushState(null, '', location.href);
            }
        });
        window.addEventListener('online', () => {
            const current = document.getElementById('attendance-form');
            if (current) current.dispatchEvent(new CustomEvent('attendance:online'));
        });
    }
})();
