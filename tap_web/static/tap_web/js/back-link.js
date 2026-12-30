/**
 * back-link.js — a "Back" link that goes one step back in the browser's history.
 *
 * A link marked data-tap-back goes back on click. Its href is the landing page, so it still leads
 * somewhere when there is no history to go back to or no script. This replaces
 * href="javascript:history.back()", which the content security policy refuses (req-tap-serving-csp-4).
 */
document.addEventListener("click", function (event) {
    var link = event.target instanceof Element ? event.target.closest("[data-tap-back]") : null;
    if (!link || window.history.length < 2) return;
    event.preventDefault();
    window.history.back();
});
