/**
 * Shared score entry module for table and student views.
 * Uses native HTMX for saving — inputs carry hx-post/hx-trigger/hx-swap="none".
 * Base.html provides: CSRF header, showToast event handler, error/retry toasts.
 *
 * API: ScoreEntry.validateScore(value, max)
 *      ScoreEntry.setupInputs(container)
 *      ScoreEntry.callbacks  — overwritten by each partial's inline script
 */
window.ScoreEntry = (function() {
    'use strict';

    function validateScore(value, max) {
        if (value === '') return { valid: true };
        var num = parseFloat(value);
        if (isNaN(num)) return { valid: false, message: 'Enter a valid number', hint: 'Use digits only (e.g., 85 or 85.5)' };
        if (num < 0) return { valid: false, message: 'Cannot be negative', hint: 'Scores must be 0 or higher' };
        if (num > max) return { valid: false, message: 'Maximum is ' + max, hint: 'Enter a value between 0 and ' + max };
        var decimalPart = value.split('.')[1];
        if (decimalPart && decimalPart.length > 2) {
            return { valid: false, message: 'Max 2 decimal places', hint: 'Use at most 2 decimal places (e.g., 85.75)' };
        }
        return { valid: true };
    }

    // View-specific callbacks — each partial overwrites these. One object for
    // the whole visit: this file runs again with every view swapped in, but
    // the page-wide handlers below are attached only the first time and keep
    // the object they first saw, so a new one would leave them calling the
    // previous view's (gone) error box.
    var callbacks = (window.ScoreEntry && window.ScoreEntry.callbacks) || {
        showErrorTooltip: function() {},
        hideErrorTooltip: function() {},
        markInputError: function() {},
        clearInputError: function() {}
    };

    function markInputError(input, message, hint) {
        input.classList.add('input-error', 'has-error');
        input.dataset.errorMessage = message;
        input.dataset.errorHint = hint || '';
        callbacks.markInputError(input, message, hint);
    }

    function clearInputError(input) {
        input.classList.remove('input-error', 'has-error');
        delete input.dataset.errorMessage;
        delete input.dataset.errorHint;
        callbacks.clearInputError(input);
    }

    // --- Results and totals on the grouped score sheet ---
    // Worked out like grade calculation (gradebook/utils.calculate_category_scores):
    // inside a category the marks are added up over the tests marked so far,
    // giving a share of the category's weight; the total adds the categories.
    function fmt(value) { return value === null ? '\u2013' : value.toFixed(1); }

    function average(values) {
        if (!values.length) return null;
        return values.reduce(function(a, b) { return a + b; }, 0) / values.length;
    }

    function recalcRow(row) {
        var total = null;
        row.querySelectorAll('[data-result]').forEach(function(cell) {
            var earned = 0, possible = 0;
            var category = '[data-category="' + cell.dataset.category + '"]';
            row.querySelectorAll('.score-input' + category + ', .score-input-mobile' + category).forEach(function(input) {
                var value = parseFloat(input.value);
                if (input.value.trim() === '' || isNaN(value)) return;
                earned += value;
                possible += parseFloat(input.dataset.max);
            });
            var result = possible > 0 ? earned / possible * parseFloat(cell.dataset.weight) : null;
            cell.textContent = fmt(result);
            if (result !== null) total = (total || 0) + result;
        });
        var totalCell = row.querySelector('[data-total]');
        if (totalCell) totalCell.textContent = fmt(total);
    }

    function recalcAverages(table) {
        var rows = table.querySelectorAll('tr[data-sheet-row]');
        function numbers(selector) {
            var out = [];
            rows.forEach(function(row) {
                var el = row.querySelector(selector);
                if (!el) return;
                var text = el.tagName === 'INPUT' ? el.value : el.textContent;
                var value = parseFloat(text);
                if (text.trim() !== '' && !isNaN(value)) out.push(value);
            });
            return out;
        }
        table.querySelectorAll('[data-average-for]').forEach(function(cell) {
            cell.textContent = fmt(average(numbers('.score-input[data-assignment="' + cell.dataset.averageFor + '"]')));
        });
        table.querySelectorAll('[data-average-result]').forEach(function(cell) {
            cell.textContent = fmt(average(numbers('[data-result][data-category="' + cell.dataset.averageResult + '"]')));
        });
        var totalCell = table.querySelector('[data-average-total]');
        if (totalCell) totalCell.textContent = fmt(average(numbers('[data-total]')));
    }

    function recalc(input) {
        // A row of the sheet, or the one-student view's card
        var row = input.closest('[data-sheet-row]');
        if (!row) return;
        recalcRow(row);
        var table = row.closest('table');
        if (table) recalcAverages(table);
        // Lets the sheet's category tabs update their "N missing"
        document.dispatchEvent(new CustomEvent('score-sheet-changed'));
    }

    // --- Global handlers (attached once) ---
    var SCORE_SELECTOR = '.score-input, .score-input-mobile';

    if (!window._scoreEntryInitialized) {
        window._scoreEntryInitialized = true;

        // Pre-request: validate, skip-if-unchanged, offline queue
        document.body.addEventListener('htmx:beforeRequest', function(e) {
            var input = e.detail.elt;
            if (!input.matches || !input.matches(SCORE_SELECTOR)) return;

            var value = input.value.trim();

            if (value === (input.dataset.originalValue || '') && !input.classList.contains('not-saved')) {
                e.preventDefault();
                return;
            }

            var max = parseFloat(input.dataset.max);
            var validation = validateScore(value, max);
            if (!validation.valid) {
                e.preventDefault();
                markInputError(input, validation.message, validation.hint);
                callbacks.showErrorTooltip(input, validation.message, validation.hint);
                return;
            }

            // Offline: queue to IndexedDB instead of blocking
            if (!navigator.onLine) {
                e.preventDefault();
                if (typeof OfflineScores !== 'undefined') {
                    var csrfToken = document.querySelector('[hx-headers]');
                    var token = '';
                    if (csrfToken) {
                        try { token = JSON.parse(csrfToken.getAttribute('hx-headers'))['X-CSRFToken']; } catch(ex) {}
                    }
                    OfflineScores.enqueue(
                        input.dataset.student,
                        input.dataset.assignment,
                        value,
                        token
                    ).then(function() {
                        input.dataset.originalValue = value;
                        recalc(input);
                        input.classList.add('input-warning');
                        setTimeout(function() { input.classList.remove('input-warning'); }, 600);
                        clearInputError(input);
                    });
                } else {
                    markInputError(input, 'Offline', 'Score will not save until you reconnect');
                }
                return;
            }

            clearInputError(input);
            input.classList.remove('input-success');
        });

        // Post-request: success flash or error handling
        document.body.addEventListener('htmx:afterRequest', function(e) {
            var input = e.detail.elt;
            if (!input.matches || !input.matches(SCORE_SELECTOR)) return;

            var xhr = e.detail.xhr;
            if (e.detail.successful && xhr) {
                var triggerHeader = xhr.getResponseHeader('HX-Trigger');
                var triggerData = null;
                if (triggerHeader) {
                    try { triggerData = JSON.parse(triggerHeader); } catch(ex) {}
                }

                if (triggerData && triggerData.revertScore) {
                    input.value = triggerData.revertScore.value;
                    input.dataset.originalValue = triggerData.revertScore.value;
                }

                if (triggerData && triggerData.scoreError) {
                    var err = triggerData.scoreError;
                    markInputError(input, err.message, err.hint);
                    callbacks.showErrorTooltip(input, err.message, err.hint);
                    // Re-show toast — base.html afterRequest may have hidden it
                    if (triggerData.showToast && typeof NetworkManager !== 'undefined') {
                        NetworkManager.showToast(
                            triggerData.showToast.type || 'error', '',
                            triggerData.showToast.message
                        );
                    }
                } else {
                    input.dataset.originalValue = input.value.trim();
                    recalc(input);
                    input.classList.add('input-success');
                    setTimeout(function() { input.classList.remove('input-success'); }, 600);
                    clearInputError(input);
                }
            } else if (!e.detail.successful) {
                // Not saved (server error, too many saves, connection dropped):
                // keep the box marked until it saves - the typed number is
                // still showing, and must not look saved. originalValue is
                // left as it was, so leaving the box again retries.
                var status = xhr ? xhr.status : 0;
                var message = status === 429 ? 'Not saved: too many saves' : 'Not saved';
                var hint = status === 429
                    ? 'Wait a minute, then click the box and click away to save it again'
                    : 'Click the box and click away to try again';
                input.classList.add('not-saved');
                markInputError(input, message, hint);
                callbacks.showErrorTooltip(input, message, hint);
            }
            if (e.detail.successful) input.classList.remove('not-saved');
        });

        // Don't let a teacher leave with scores that didn't save.
        window.addEventListener('beforeunload', function(e) {
            if (document.querySelector('.score-input.not-saved, .score-input-mobile.not-saved')) {
                e.preventDefault();
                e.returnValue = '';
            }
        });

        // Offline banner toggle
        function updateOfflineBanners(offline) {
            ['offline-banner', 'offline-banner-mobile'].forEach(function(id) {
                var el = document.getElementById(id);
                if (!el) return;
                if (offline) {
                    el.classList.remove('hidden');
                } else if (typeof OfflineScores !== 'undefined') {
                    // Stay visible briefly if there are queued items (sync indicator takes over)
                    OfflineScores.pendingCount().then(function(count) {
                        if (count === 0) el.classList.add('hidden');
                    });
                } else {
                    el.classList.add('hidden');
                }
            });
        }

        window.addEventListener('online', function() { updateOfflineBanners(false); });
        window.addEventListener('offline', function() { updateOfflineBanners(true); });
        updateOfflineBanners(!navigator.onLine);
    }

    // --- Per-container setup (called by each partial) ---
    function setupInputs(container) {
        if (!container) return;

        var inputSelector = '.score-input:not([disabled]), .score-input-mobile:not([disabled])';
        var typingDebounceTimer = null;

        // Store original values
        container.querySelectorAll(inputSelector).forEach(function(input) {
            input.dataset.originalValue = input.value;
        });

        // Real-time validation while typing
        container.addEventListener('input', function(e) {
            if (!e.target.matches(inputSelector)) return;
            var input = e.target;
            var value = input.value.trim();
            var max = parseFloat(input.dataset.max);
            var validation = validateScore(value, max);

            if (typingDebounceTimer) clearTimeout(typingDebounceTimer);

            if (!validation.valid && value !== '') {
                input.classList.add('input-error');
                typingDebounceTimer = setTimeout(function() {
                    callbacks.showErrorTooltip(input, validation.message, validation.hint);
                }, 150);
            } else {
                input.classList.remove('input-error');
                callbacks.hideErrorTooltip();
                if (input.classList.contains('has-error') && validation.valid) {
                    clearInputError(input);
                }
            }
        });

        // Show tooltip on focus if has error
        container.addEventListener('focusin', function(e) {
            if (!e.target.matches(inputSelector)) return;
            var input = e.target;
            if (input.classList.contains('has-error') && input.dataset.errorMessage) {
                callbacks.showErrorTooltip(input, input.dataset.errorMessage, input.dataset.errorHint);
            }
        });

        // Hide tooltip on blur
        container.addEventListener('focusout', function(e) {
            if (!e.target.matches(inputSelector)) return;
            callbacks.hideErrorTooltip();
        });

        // --- Moving between marks ---
        // Score sheet: Enter / down go to the next student, same test (teachers
        // mark one test for the whole class at a time); up to the one before;
        // left / right to the neighbouring test. One-student view: the marks in
        // page order.
        function enabled() {
            return Array.prototype.slice.call(container.querySelectorAll(inputSelector));
        }

        function inColumn(input, step) {
            var row = input.closest('tr[data-sheet-row]');
            var other = step > 0 ? row.nextElementSibling : row.previousElementSibling;
            while (other) {
                var found = other.querySelector('.score-input[data-assignment="' + input.dataset.assignment + '"]:not([disabled])');
                if (found) return found;
                other = step > 0 ? other.nextElementSibling : other.previousElementSibling;
            }
            return null;
        }

        function inRow(input, step) {
            // Only marks on show (a big sheet shows one category at a time)
            var row = input.closest('tr[data-sheet-row]');
            var marks = Array.prototype.slice.call(row.querySelectorAll(inputSelector))
                .filter(function(el) { return el.offsetParent !== null; });
            return marks[marks.indexOf(input) + step] || null;
        }

        function neighbour(input, step) {
            if (input.closest('tr[data-sheet-row]')) return inColumn(input, step);
            var section = input.closest('[data-test-section]');
            if (section) {
                // Mark a test: the students on show for this test
                var rows = Array.prototype.slice.call(section.querySelectorAll(inputSelector))
                    .filter(function(el) { return el.offsetParent !== null; });
                return rows[rows.indexOf(input) + step] || null;
            }
            var all = enabled();
            return all[all.indexOf(input) + step] || null;
        }

        function moveTo(target) {
            if (!target) return;
            target.focus();
            target.select();
            // Keep it clear of the on-screen keyboard
            target.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'smooth' });
        }

        // Phone keypads label the key "Next", or "Done" on the last mark
        enabled().forEach(function(input) {
            // Mark a test goes back to finding the next student: always Done
            if (input.closest('[data-test-section]')) return;
            input.setAttribute('enterkeyhint', neighbour(input, 1) ? 'next' : 'done');
        });

        // A freshly reached mark is all selected, so left / right may leave
        // it; once the teacher types, they move the cursor instead.
        container.addEventListener('focusin', function(e) {
            if (e.target.matches(inputSelector)) e.target.dataset.fresh = '1';
        });
        container.addEventListener('input', function(e) {
            if (e.target.matches(inputSelector)) delete e.target.dataset.fresh;
        });

        // Scrolling the page over a mark being typed must not change it
        container.addEventListener('wheel', function(e) {
            if (e.target.matches(inputSelector) && document.activeElement === e.target) e.target.blur();
        }, { passive: true });

        container.addEventListener('keydown', function(e) {
            if (!e.target.matches(inputSelector)) return;
            var input = e.target;

            if (e.key === 'Enter' && input.closest('[data-test-section]')) {
                // Mark a test: save, then back to the find box for the next
                // book (unless the mark is wrong: stay to fix it)
                e.preventDefault();
                input.dispatchEvent(new Event('change', { bubbles: true }));
                if (validateScore(input.value.trim(), parseFloat(input.dataset.max)).valid) {
                    input.dispatchEvent(new CustomEvent('mark-entered', { bubbles: true, detail: { input: input } }));
                }
            } else if (e.key === 'Enter') {
                e.preventDefault();
                input.dispatchEvent(new Event('change', { bubbles: true }));
                var next = neighbour(input, 1);
                if (next) {
                    setTimeout(function() { moveTo(next); }, 100);
                } else {
                    input.blur();  // the last one: close the keyboard
                }
            } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                // Number boxes would otherwise add or take 1 from the mark
                e.preventDefault();
                moveTo(neighbour(input, e.key === 'ArrowDown' ? 1 : -1));
            } else if ((e.key === 'ArrowRight' || e.key === 'ArrowLeft')
                       && (input.dataset.fresh || input.value === '')
                       && input.closest('tr[data-sheet-row]')) {
                var side = inRow(input, e.key === 'ArrowRight' ? 1 : -1);
                if (side) {
                    e.preventDefault();
                    moveTo(side);
                }
            } else if (e.key === 'Escape') {
                callbacks.hideErrorTooltip();
            }
        });
    }

    return {
        validateScore: validateScore,
        setupInputs: setupInputs,
        callbacks: callbacks
    };
})();
