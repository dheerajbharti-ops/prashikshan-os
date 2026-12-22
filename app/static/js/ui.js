/* Prashikshan OS — ui.js
   Small vanilla helpers for the design kit. No dependencies, no inline code,
   safe under a strict Content-Security-Policy (script-src 'self').

   Load it in <head> WITHOUT defer so the saved theme applies before first paint:
     <script src="{% static 'js/ui.js' %}"></script>

   Declarative hooks:
     data-set-theme, data-set-mode, select[data-theme-select|data-mode-select]
     data-pct, data-left, data-width          sizes set through CSSOM
     data-dialog-open="id", data-dialog-close, dialog[data-open-on-load]
     data-confirm="question"                  confirm before a risky action
     .tabs > .tab[aria-controls]              in-page tabs
     .chips > .chip[aria-pressed]             toggle / filter chips
     data-reveal                              reveal on scroll
     data-tour-start="#json-id"               start the walkthrough
     data-toast="text" [data-toast-kind]       show a toast on click
     data-print                               print the page
   Script API: window.UI = { toast, confirm, tour, setTheme, setMode, refresh, labels }
*/
(function () {
  'use strict';

  var doc = document;
  var root = doc.documentElement;
  var THEMES = ['aurora', 'ledger', 'slate'];
  var MODES = ['light', 'dark', 'auto'];
  var KEY_THEME = 'pos.theme';
  var KEY_MODE = 'pos.mode';
  var KEY_TOUR = 'pos.tour';

  var labels = {
    back: 'Back',
    next: 'Next',
    understood: 'I’ve understood',
    step: 'Step {n} of {total}',
    closeTour: 'Close the tour (you can start it again from Help)',
    resumeTour: 'Resume tour',
    endTour: 'End the tour',
    dismiss: 'Dismiss',
    cancel: 'Cancel',
    confirm: 'Continue',
    confirmTitle: 'Check before you continue'
  };

  /* ---------------------------------------------------------------- */
  /* Storage that never throws (private windows, file pages)           */
  /* ---------------------------------------------------------------- */
  function read(area, key) {
    try { return window[area].getItem(key); } catch (e) { return null; }
  }
  function write(area, key, value) {
    try {
      if (value === null) { window[area].removeItem(key); } else { window[area].setItem(key, value); }
    } catch (e) { /* storage unavailable: carry on without it */ }
  }

  function reducedMotion() {
    return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  }

  function each(list, fn) {
    Array.prototype.forEach.call(list, fn);
  }

  function el(tag, className, text) {
    var node = doc.createElement(tag);
    if (className) { node.className = className; }
    if (text !== undefined && text !== null) { node.textContent = text; }
    return node;
  }

  function clamp(n, lo, hi) {
    return Math.min(hi, Math.max(lo, n));
  }

  function emit(target, name, detail) {
    var ev;
    try {
      ev = new CustomEvent(name, { bubbles: true, cancelable: true, detail: detail || {} });
    } catch (e) {
      ev = doc.createEvent('CustomEvent');
      ev.initCustomEvent(name, true, true, detail || {});
    }
    return target.dispatchEvent(ev);
  }

  /* ---------------------------------------------------------------- */
  /* Theme and mode. Runs at once, before the body exists.             */
  /* ---------------------------------------------------------------- */
  function setTheme(theme, persist) {
    if (THEMES.indexOf(theme) === -1) { return; }
    root.setAttribute('data-theme', theme);
    if (persist !== false) { write('localStorage', KEY_THEME, theme); }
    syncSwitches();
    emit(doc, 'ui:themechange', { theme: theme, mode: root.getAttribute('data-mode') });
  }

  function setMode(mode, persist) {
    if (MODES.indexOf(mode) === -1) { return; }
    root.setAttribute('data-mode', mode);
    if (persist !== false) { write('localStorage', KEY_MODE, mode); }
    syncSwitches();
    emit(doc, 'ui:themechange', { theme: root.getAttribute('data-theme'), mode: mode });
  }

  function syncSwitches() {
    if (!doc.body) { return; }
    var theme = root.getAttribute('data-theme');
    var mode = root.getAttribute('data-mode');
    each(doc.querySelectorAll('[data-set-theme]'), function (b) {
      b.setAttribute('aria-pressed', String(b.getAttribute('data-set-theme') === theme));
    });
    each(doc.querySelectorAll('[data-set-mode]'), function (b) {
      b.setAttribute('aria-pressed', String(b.getAttribute('data-set-mode') === mode));
    });
    each(doc.querySelectorAll('select[data-theme-select]'), function (s) { s.value = theme; });
    each(doc.querySelectorAll('select[data-mode-select]'), function (s) { s.value = mode; });
  }

  (function applySaved() {
    var theme = read('localStorage', KEY_THEME);
    var mode = read('localStorage', KEY_MODE);
    // data-theme-lock on <html> keeps the site's theme whatever was saved here.
    if (theme && THEMES.indexOf(theme) !== -1 && !root.hasAttribute('data-theme-lock')) {
      root.setAttribute('data-theme', theme);
    } else if (!root.getAttribute('data-theme')) {
      root.setAttribute('data-theme', 'aurora');
    }
    // data-mode-server on <html>: the mode comes with the person's account (My account), so a
    // choice saved earlier on this device does not override it.
    if (mode && MODES.indexOf(mode) !== -1 && !root.hasAttribute('data-mode-server')) {
      root.setAttribute('data-mode', mode);
    } else if (!root.getAttribute('data-mode')) {
      root.setAttribute('data-mode', 'auto');
    }
    // Reveal-on-scroll only hides things once we know this script is running.
    if (!reducedMotion() && 'IntersectionObserver' in window) {
      root.classList.add('js-reveal');
    }
  })();

  /* ---------------------------------------------------------------- */
  /* Sizes from data attributes (inline style is not allowed by CSP)   */
  /* ---------------------------------------------------------------- */
  function pct(value) {
    var n = parseFloat(value);
    return isNaN(n) ? null : clamp(n, 0, 100) + '%';
  }

  function applySizes(scope) {
    each(scope.querySelectorAll('[data-pct]'), function (node) {
      var w = pct(node.getAttribute('data-pct'));
      if (w !== null) { node.style.width = w; }
    });
    each(scope.querySelectorAll('[data-left]'), function (node) {
      var l = pct(node.getAttribute('data-left'));
      if (l !== null) { node.style.left = l; }
    });
    each(scope.querySelectorAll('[data-width]'), function (node) {
      var w = pct(node.getAttribute('data-width'));
      if (w !== null) { node.style.width = w; }
    });
  }

  /* ---------------------------------------------------------------- */
  /* Reveal on scroll                                                  */
  /* ---------------------------------------------------------------- */
  var revealObserver = null;

  function revealAll(scope) {
    each(scope.querySelectorAll('[data-reveal]'), function (node) { node.classList.add('is-revealed'); });
  }

  function setupReveal(scope) {
    if (!root.classList.contains('js-reveal')) { revealAll(scope); return; }
    if (!revealObserver) {
      revealObserver = new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting) {
            entry.target.classList.add('is-revealed');
            revealObserver.unobserve(entry.target);
          }
        });
      }, { rootMargin: '0px 0px -6% 0px', threshold: 0.05 });
    }
    // Children of a [data-reveal-stagger] parent come in one after another.
    each(scope.querySelectorAll('[data-reveal-stagger]'), function (parent) {
      var i = 0;
      each(parent.children, function (child) {
        if (child.hasAttribute('data-reveal')) {
          child.style.transitionDelay = Math.min(i, 8) * 70 + 'ms';
          i += 1;
        }
      });
    });
    each(scope.querySelectorAll('[data-reveal]:not(.is-revealed)'), function (node) {
      revealObserver.observe(node);
    });
    // Safety net: never leave content hidden.
    window.setTimeout(function () {
      each(scope.querySelectorAll('[data-reveal]:not(.is-revealed)'), function (node) {
        var r = node.getBoundingClientRect();
        if (r.top < window.innerHeight && r.bottom > 0) { node.classList.add('is-revealed'); }
      });
    }, 1200);
  }

  /* ---------------------------------------------------------------- */
  /* Dialogs (native <dialog class="dialog">)                          */
  /* ---------------------------------------------------------------- */
  /* `trigger` (optional) is the control that opened it: the dialog grows from there
     and shrinks back to it. With no trigger it grows from its own centre. */
  function openDialog(dialog, trigger) {
    if (!dialog || dialog.open) { return; }
    // The page behind steps back around the middle of what is in view, not of the whole page.
    var shell = doc.querySelector('.shell');
    if (shell) {
      shell.style.transformOrigin = '50% ' + Math.round(window.scrollY - shell.offsetTop + window.innerHeight / 2) + 'px';
    }
    dialog.style.transformOrigin = '';
    if (typeof dialog.showModal === 'function') {
      dialog.showModal();
    } else {
      dialog.setAttribute('open', '');
    }
    if (trigger && trigger.getBoundingClientRect && !reducedMotion()) {
      var from = trigger.getBoundingClientRect();
      var box = dialog.getBoundingClientRect();
      if (from.width && box.width) {
        // The box is measured while it is still small; work the point out in its own full size.
        var w = dialog.offsetWidth;
        var h = dialog.offsetHeight;
        var cx = box.left + box.width / 2;
        var cy = box.top + box.height / 2;
        dialog.style.transformOrigin =
          Math.round(from.left + from.width / 2 - (cx - w / 2)) + 'px ' +
          Math.round(from.top + from.height / 2 - (cy - h / 2)) + 'px';
      }
    }
  }

  function closeDialog(dialog, value) {
    if (!dialog) { return; }
    if (typeof dialog.close === 'function') {
      dialog.close(value || '');
    } else {
      dialog.removeAttribute('open');
    }
  }

  /* ---------------------------------------------------------------- */
  /* Confirm before a risky action                                     */
  /* ---------------------------------------------------------------- */
  var confirmDialog = null;
  var confirmAction = null;

  function buildConfirm() {
    var d = el('dialog', 'dialog');
    d.setAttribute('aria-labelledby', 'ui-confirm-title');
    var title = el('h2', null, labels.confirmTitle);
    title.id = 'ui-confirm-title';
    var body = el('p');
    var actions = el('div', 'dialog-actions');
    var no = el('button', 'btn', labels.cancel);
    no.type = 'button';
    var yes = el('button', 'btn btn-primary', labels.confirm);
    yes.type = 'button';
    actions.appendChild(no);
    actions.appendChild(yes);
    d.appendChild(title);
    d.appendChild(body);
    d.appendChild(actions);
    no.addEventListener('click', function () { closeDialog(d); });
    yes.addEventListener('click', function () {
      var run = confirmAction;
      confirmAction = null;
      closeDialog(d);
      if (run) { run(); }
    });
    d.addEventListener('close', function () { confirmAction = null; });
    doc.body.appendChild(d);
    return { dialog: d, title: title, body: body, yes: yes, no: no };
  }

  /* options: { title, yes, danger } */
  function confirm(question, onYes, options) {
    options = options || {};
    if (!confirmDialog) { confirmDialog = buildConfirm(); }
    confirmDialog.title.textContent = options.title || labels.confirmTitle;
    confirmDialog.body.textContent = question;
    confirmDialog.yes.textContent = options.yes || labels.confirm;
    confirmDialog.no.textContent = labels.cancel;
    confirmDialog.yes.className = options.danger === false ? 'btn btn-primary' : 'btn btn-danger';
    confirmAction = onYes;
    openDialog(confirmDialog.dialog, options.trigger);
    confirmDialog.no.focus();
  }

  function handleConfirmClick(ev, trigger) {
    if (trigger.__uiConfirmed) { trigger.__uiConfirmed = false; return false; }
    ev.preventDefault();
    var source = trigger.tagName === 'FORM' ? ev.submitter : trigger;
    var pressed = source ? (source.textContent || source.value || '').replace(/\s+/g, ' ').trim() : '';
    if (pressed.length > 40) { pressed = ''; }
    confirm(trigger.getAttribute('data-confirm'), function () {
      if (!emit(trigger, 'ui:confirmed')) { return; }
      var form = trigger.form || (trigger.tagName === 'FORM' ? trigger : null);
      if (trigger.tagName === 'A' && trigger.href) {
        window.location.assign(trigger.href);
      } else if (form && (trigger.type === 'submit' || trigger.tagName === 'FORM')) {
        if (typeof form.requestSubmit === 'function') {
          if (trigger.tagName === 'FORM') {
            form.__uiConfirmed = true;
            form.requestSubmit();
          } else {
            form.requestSubmit(trigger);
          }
        } else {
          if (trigger.name) {
            var hidden = el('input');
            hidden.type = 'hidden';
            hidden.name = trigger.name;
            hidden.value = trigger.value;
            form.appendChild(hidden);
          }
          form.submit();
        }
      } else {
        trigger.__uiConfirmed = true;
        trigger.click();
      }
    }, {
      // The button that says yes carries the same words as the control that was pressed.
      title: trigger.getAttribute('data-confirm-title') || (pressed ? pressed + '?' : ''),
      yes: trigger.getAttribute('data-confirm-yes') || pressed,
      danger: trigger.getAttribute('data-confirm-kind') !== 'plain',
      trigger: trigger.tagName === 'FORM' ? null : trigger
    });
    return true;
  }

  /* ---------------------------------------------------------------- */
  /* Toasts                                                            */
  /* ---------------------------------------------------------------- */
  function toastRegion() {
    var region = doc.querySelector('.toast-region');
    if (!region) {
      region = el('div', 'toast-region');
      doc.body.appendChild(region);
    }
    if (!region.hasAttribute('role')) {
      region.setAttribute('role', 'status');
      region.setAttribute('aria-live', 'polite');
    }
    return region;
  }

  function armToast(node) {
    if (node.__uiArmed) { return; }
    node.__uiArmed = true;
    if (!node.querySelector('.toast-close')) {
      var close = el('button', 'toast-close', labels.dismiss);
      close.type = 'button';
      node.appendChild(close);
    }
    // Problems stay until dismissed; everything else leaves after a few seconds.
    if (!node.classList.contains('is-danger') && !node.classList.contains('is-warn')) {
      var timer = window.setTimeout(function () { removeToast(node); }, 6000);
      node.addEventListener('mouseenter', function () { window.clearTimeout(timer); });
      node.addEventListener('focusin', function () { window.clearTimeout(timer); });
    }
  }

  /* Take a node away the way it came: fade it (CSS .is-leaving), then remove it.
     Under reduced motion, or when asked to, it goes at once. */
  function leave(node, now) {
    if (!node || !node.parentNode) { return; }
    if (now || reducedMotion() || node.__uiLeaving) {
      if (node.parentNode) { node.parentNode.removeChild(node); }
      return;
    }
    node.__uiLeaving = true;
    node.classList.add('is-leaving');
    window.setTimeout(function () {
      if (node.parentNode) { node.parentNode.removeChild(node); }
    }, 220);
  }

  function removeToast(node) {
    leave(node);
  }

  /* kind: 'ok' | 'info' | 'warn' | 'danger' */
  function toast(text, kind) {
    var region = toastRegion();
    var node = el('div', 'toast is-' + (kind || 'ok'));
    node.appendChild(el('span', 'toast-text', text));
    region.appendChild(node);
    armToast(node);
    return node;
  }

  /* ---------------------------------------------------------------- */
  /* Tabs (only for in-page tabs: buttons with aria-controls)          */
  /* ---------------------------------------------------------------- */
  function selectTab(tab, focus) {
    var list = tab.closest('.tabs');
    if (!list) { return; }
    each(list.querySelectorAll('.tab[aria-controls]'), function (other) {
      var on = other === tab;
      other.setAttribute('aria-selected', String(on));
      other.tabIndex = on ? 0 : -1;
      var panel = doc.getElementById(other.getAttribute('aria-controls'));
      if (panel) { panel.hidden = !on; }
    });
    if (focus) { tab.focus(); }
    emit(tab, 'ui:tab', { id: tab.getAttribute('aria-controls') });
  }

  function setupTabs(scope) {
    each(scope.querySelectorAll('.tabs'), function (list) {
      var tabs = list.querySelectorAll('.tab[aria-controls]');
      if (!tabs.length) { return; }
      if (!list.hasAttribute('role')) { list.setAttribute('role', 'tablist'); }
      var current = null;
      each(tabs, function (tab) {
        if (!tab.hasAttribute('role')) { tab.setAttribute('role', 'tab'); }
        var panel = doc.getElementById(tab.getAttribute('aria-controls'));
        if (panel) {
          if (!panel.hasAttribute('role')) { panel.setAttribute('role', 'tabpanel'); }
          if (tab.id && !panel.hasAttribute('aria-labelledby')) { panel.setAttribute('aria-labelledby', tab.id); }
        }
        if (tab.getAttribute('aria-selected') === 'true' && !current) { current = tab; }
      });
      selectTab(current || tabs[0], false);
    });
  }

  function tabKeys(ev) {
    var tab = ev.target.closest && ev.target.closest('.tab[aria-controls]');
    if (!tab) { return; }
    var tabs = Array.prototype.slice.call(tab.closest('.tabs').querySelectorAll('.tab[aria-controls]'));
    var i = tabs.indexOf(tab);
    var next = null;
    if (ev.key === 'ArrowRight') { next = tabs[(i + 1) % tabs.length]; }
    else if (ev.key === 'ArrowLeft') { next = tabs[(i - 1 + tabs.length) % tabs.length]; }
    else if (ev.key === 'Home') { next = tabs[0]; }
    else if (ev.key === 'End') { next = tabs[tabs.length - 1]; }
    if (next) { ev.preventDefault(); selectTab(next, true); }
  }

  /* ---------------------------------------------------------------- */
  /* Chips                                                             */
  /* .chips[data-single]      one at a time (like radio buttons)       */
  /* .chips[data-filter="css"] show only matching elements whose       */
  /*                          data-tags holds a pressed chip's value   */
  /* .chips[data-input="id"]  write pressed values, comma-joined       */
  /* ---------------------------------------------------------------- */
  function chipValues(group) {
    var values = [];
    each(group.querySelectorAll('.chip[aria-pressed="true"]'), function (chip) {
      var v = chip.getAttribute('data-value');
      if (v) { values.push(v); }
    });
    return values;
  }

  function applyChips(group) {
    var values = chipValues(group);
    var inputId = group.getAttribute('data-input');
    if (inputId) {
      var input = doc.getElementById(inputId);
      if (input) { input.value = values.join(','); }
    }
    var selector = group.getAttribute('data-filter');
    if (selector) {
      each(doc.querySelectorAll(selector), function (item) {
        var tags = (item.getAttribute('data-tags') || '').split(/\s+/);
        var show = !values.length || values.some(function (v) { return tags.indexOf(v) !== -1; });
        item.hidden = !show;
      });
    }
    emit(group, 'ui:chips', { values: values });
  }

  function toggleChip(chip) {
    var group = chip.closest('.chips');
    var on = chip.getAttribute('aria-pressed') === 'true';
    if (group && group.hasAttribute('data-single')) {
      if (on) { return; }
      each(group.querySelectorAll('.chip[aria-pressed]'), function (other) {
        other.setAttribute('aria-pressed', 'false');
      });
      chip.setAttribute('aria-pressed', 'true');
    } else {
      chip.setAttribute('aria-pressed', String(!on));
    }
    if (group) { applyChips(group); }
  }

  /* ---------------------------------------------------------------- */
  /* Tour engine                                                       */
  /* steps: [{ target, title, body, url, free }]                       */
  /* options: { ackUrl, index }                                        */
  /* State lives in sessionStorage so the tour carries across pages.   */
  /* The spotlit control stays usable: the backdrop that blocks the    */
  /* rest of the page has a hole cut over it. If the person ends up on */
  /* a page that is not the step's page, the card is not shown there:  */
  /* a small "Resume tour" chip is offered instead.                    */
  /* A step is shown only when its control is on the page. Before the  */
  /* tour starts every step is checked (this page directly, the other  */
  /* pages by reading them) and steps with no control are left out, so */
  /* "Step 1 of 2" counts only steps that will be shown. A step that   */
  /* still finds no control when its turn comes is dropped then. Only  */
  /* a step marked free (or with no target at all) is shown without a  */
  /* spotlight, with the card in the middle.                           */
  /* ---------------------------------------------------------------- */
  var tour = {
    state: null,      // { steps, i, ackUrl, hop, home }
    nodes: null,      // { backdrop, spot, card, step, title, body, back, next, done, close }
    chip: null,       // the "Resume tour" chip while the tour is parked
    target: null,
    checking: null,   // a tour whose steps are being checked before it starts
    opener: null,
    frame: 0
  };

  function herePath() {
    return window.location.pathname + window.location.search;
  }

  /* The page a step belongs to: its own url, else the nearest earlier */
  /* step's, else the page the tour was started on.                    */
  function stepPage(s, index) {
    for (var k = index; k >= 0; k -= 1) {
      if (s.steps[k] && s.steps[k].url) { return s.steps[k].url; }
    }
    return s.home || '';
  }

  function onStepPage(s, index) {
    var page = stepPage(s, index);
    return !page || samePage(page);
  }

  function tourSave() {
    write('sessionStorage', KEY_TOUR, tour.state ? JSON.stringify(tour.state) : null);
  }

  function tourLoad() {
    var raw = read('sessionStorage', KEY_TOUR);
    if (!raw) { return null; }
    try {
      var s = JSON.parse(raw);
      if (s && Array.isArray(s.steps) && s.steps.length && typeof s.i === 'number') { return s; }
    } catch (e) { /* fall through */ }
    write('sessionStorage', KEY_TOUR, null);
    return null;
  }

  function samePage(url) {
    var a = doc.createElement('a');
    a.href = url;
    var strip = function (p) { return p.replace(/\/+$/, ''); };
    if (strip(a.pathname) !== strip(window.location.pathname)) { return false; }
    return !a.search || a.search === window.location.search;
  }

  function cleanSteps(steps) {
    var out = [];
    (steps || []).forEach(function (s) {
      if (!s || typeof s !== 'object') { return; }
      out.push({
        target: s.target ? String(s.target) : '',
        title: s.title ? String(s.title) : '',
        body: s.body ? String(s.body) : '',
        url: s.url ? String(s.url) : '',
        free: !!s.free
      });
    });
    return out;
  }

  function tourBuild() {
    if (tour.nodes) { return tour.nodes; }
    var n = {};
    n.backdrop = el('div', 'tour-backdrop');
    n.spot = el('div', 'tour-spot');
    n.card = el('div', 'tour-card');
    n.card.setAttribute('role', 'dialog');
    n.card.setAttribute('aria-modal', 'true');
    n.card.setAttribute('aria-labelledby', 'ui-tour-title');
    n.card.setAttribute('aria-describedby', 'ui-tour-body');
    n.card.tabIndex = -1;
    n.step = el('p', 'tour-step');
    n.title = el('h2', 'tour-title');
    n.title.id = 'ui-tour-title';
    n.body = el('p', 'tour-body');
    n.body.id = 'ui-tour-body';
    var actions = el('div', 'tour-actions');
    n.close = el('button', 'tour-close', '\u00d7');
    n.close.type = 'button';
    n.close.setAttribute('aria-label', labels.closeTour);
    n.close.title = labels.closeTour;
    n.card.appendChild(n.close);
    n.done = el('button', 'btn btn-quiet tour-done', labels.understood);
    n.back = el('button', 'btn tour-back', labels.back);
    n.next = el('button', 'btn btn-primary tour-next', labels.next);
    n.done.type = n.back.type = n.next.type = 'button';
    actions.appendChild(n.done);
    actions.appendChild(n.back);
    actions.appendChild(n.next);
    n.card.appendChild(n.step);
    n.card.appendChild(n.title);
    n.card.appendChild(n.body);
    n.card.appendChild(actions);

    n.back.addEventListener('click', function () { tourGo(tour.state.i - 1); });
    n.next.addEventListener('click', function () { tourGo(tour.state.i + 1); });
    n.done.addEventListener('click', function () { tourEnd(true); });
    n.close.addEventListener('click', function () { tourEnd(false); });
    n.card.addEventListener('keydown', tourKeys);
    doc.addEventListener('keydown', tourTargetKeys, true);
    n.backdrop.addEventListener('click', function () { n.card.focus(); });

    doc.body.appendChild(n.backdrop);
    doc.body.appendChild(n.spot);
    doc.body.appendChild(n.card);
    window.addEventListener('resize', tourSchedule);
    window.addEventListener('scroll', tourSchedule, true);
    tour.nodes = n;
    return n;
  }

  function tourKeys(ev) {
    if (ev.key === 'Escape') {
      ev.preventDefault();
      tourEnd(false);
      return;
    }
    if (ev.key === 'ArrowRight' && tour.state.i < tour.state.steps.length - 1) {
      ev.preventDefault();
      tourGo(tour.state.i + 1);
      return;
    }
    if (ev.key === 'ArrowLeft' && tour.state.i > 0) {
      ev.preventDefault();
      tourGo(tour.state.i - 1);
      return;
    }
    if (ev.key === 'Tab') {
      // Keep the keyboard inside the card while the page is dimmed.
      var stops = Array.prototype.filter.call(tour.nodes.card.querySelectorAll('button'), function (b) {
        return !b.hidden && !b.disabled;
      });
      if (!stops.length) { ev.preventDefault(); return; }
      var first = stops[0];
      var last = stops[stops.length - 1];
      var active = doc.activeElement;
      // The spotlit control is part of the round: it can be reached and pressed by keyboard.
      var spot = focusable(tour.target) ? tour.target : null;
      if (ev.shiftKey && (active === first || active === tour.nodes.card)) {
        ev.preventDefault();
        (spot || last).focus();
      } else if (!ev.shiftKey && active === last) {
        ev.preventDefault();
        (spot || first).focus();
      }
    }
  }

  function focusable(node) {
    if (!node || node.disabled) { return false; }
    return /^(A|BUTTON|INPUT|SELECT|TEXTAREA|SUMMARY)$/.test(node.tagName) || node.hasAttribute('tabindex');
  }

  /* While the spotlit control has the keyboard: Tab goes back into the card, Escape closes. */
  function tourTargetKeys(ev) {
    if (!tour.state || !tour.nodes || !tour.target || doc.activeElement !== tour.target) { return; }
    if (ev.key === 'Escape') {
      ev.preventDefault();
      tourEnd(false);
    } else if (ev.key === 'Tab') {
      ev.preventDefault();
      var stops = Array.prototype.filter.call(tour.nodes.card.querySelectorAll('button'), function (b) {
        return !b.hidden && !b.disabled;
      });
      if (stops.length) { stops[ev.shiftKey ? stops.length - 1 : 0].focus(); }
    }
  }

  function visible(node) {
    if (!node) { return false; }
    var r = node.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }

  function findTarget(name) {
    if (!name) { return null; }
    var found = null;
    each(doc.querySelectorAll('[data-tour]'), function (node) {
      if (!found && node.getAttribute('data-tour') === name && visible(node)) { found = node; }
    });
    return found;
  }

  /* Does this step have to point at a control to be worth showing? */
  function needsTarget(step) {
    return !!step.target && !step.free;
  }

  function hasTarget(page, name) {
    var hit = false;
    each(page.querySelectorAll('[data-tour]'), function (node) {
      if (node.getAttribute('data-tour') === name) { hit = true; }
    });
    return hit;
  }

  /* Before a tour starts: mark the steps whose control is missing, then */
  /* call done(). Steps on this page are checked here; for the others    */
  /* the page is read (same origin, as the signed-in person) and looked  */
  /* through. A page that cannot be read in time is left for the check   */
  /* made when the step is reached.                                      */
  function tourCheck(s, done) {
    var pages = {};
    var waiting = 0;
    var finished = false;
    function finish() {
      if (finished) { return; }
      finished = true;
      s.steps = s.steps.filter(function (step) { return !step.gone; });
      s.steps.forEach(function (step) { delete step.gone; });
      done();
    }
    s.steps.forEach(function (step, k) {
      var page = stepPage(s, k);
      step.url = page;  // each step keeps its own page, so dropping a step never moves another
      if (!needsTarget(step)) { return; }
      if (!page || samePage(page)) {
        step.gone = !findTarget(step.target);
      } else {
        (pages[page] = pages[page] || []).push(step);
      }
    });
    var urls = Object.keys(pages);
    if (!urls.length || !window.fetch || !window.DOMParser) { finish(); return; }
    waiting = urls.length;
    window.setTimeout(finish, 4000);
    urls.forEach(function (url) {
      var settle = function () { waiting -= 1; if (waiting <= 0) { finish(); } };
      try {
        window.fetch(url, { credentials: 'same-origin' })
          .then(function (response) {
            if (!response.ok) {
              // The page cannot be opened by this person: its steps have nothing to show.
              pages[url].forEach(function (step) { step.gone = true; });
              return null;
            }
            return response.text();
          })
          .then(function (html) {
            if (html === null || finished) { return; }
            var parsed = new window.DOMParser().parseFromString(html, 'text/html');
            pages[url].forEach(function (step) { step.gone = !hasTarget(parsed, step.target); });
          })
          .catch(function () { /* unknown: checked again when the step is reached */ })
          .then(settle);
      } catch (e) { settle(); }
    });
  }

  function tourSchedule() {
    if (!tour.state || tour.frame) { return; }
    tour.frame = window.requestAnimationFrame(function () {
      tour.frame = 0;
      tourPlace();
    });
  }

  function tourPlace() {
    if (!tour.state || !tour.nodes) { return; }
    var n = tour.nodes;
    var vw = root.clientWidth;
    var vh = window.innerHeight;
    var margin = 16;
    var cw = n.card.offsetWidth;
    var ch = n.card.offsetHeight;
    var top;
    var left;
    var origin = 'center';

    var r = tour.target && visible(tour.target) ? tour.target.getBoundingClientRect() : null;
    if (r && (r.bottom < 8 || r.top > vh - 8 || r.right < 8 || r.left > vw - 8)) { r = null; }

    if (!r) {
      // Nothing to point at (or it is scrolled out of sight): dim everything
      // and centre the card.
      n.spot.hidden = true;
      n.backdrop.classList.add('is-dim');
      n.backdrop.style.clipPath = '';
      top = Math.max(margin, (vh - ch) / 2);
      left = Math.max(margin, (vw - cw) / 2);
    } else {
      var pad = 6;
      var st = clamp(r.top - pad, 4, vh - 4);
      var sl = clamp(r.left - pad, 4, vw - 4);
      var sb = clamp(r.bottom + pad, 4, vh - 4);
      var sr = clamp(r.right + pad, 4, vw - 4);
      n.spot.hidden = false;
      n.backdrop.classList.remove('is-dim');
      n.spot.style.top = st + 'px';
      n.spot.style.left = sl + 'px';
      n.spot.style.width = Math.max(0, sr - sl) + 'px';
      n.spot.style.height = Math.max(0, sb - st) + 'px';
      // Cut a hole in the click-blocking backdrop over the spotlit control, so the control
      // the words point at can really be pressed (the rest of the page stays blocked).
      n.backdrop.style.clipPath = 'polygon(evenodd, 0 0, 100% 0, 100% 100%, 0 100%, 0 0, ' +
        sl + 'px ' + st + 'px, ' + sl + 'px ' + sb + 'px, ' + sr + 'px ' + sb + 'px, ' +
        sr + 'px ' + st + 'px, ' + sl + 'px ' + st + 'px)';

      var gap = 16;
      if (vw < 560) {
        // Small screens: dock the card to whichever edge is further from the target.
        left = margin;
        top = (st + sb) / 2 > vh / 2 ? margin : vh - ch - margin;
        origin = (st + sb) / 2 > vh / 2 ? 'center bottom' : 'center top';
      } else if (sb + gap + ch <= vh - margin) {
        top = sb + gap;
        left = clamp(sl, margin, vw - cw - margin);
        origin = 'left top';
      } else if (st - gap - ch >= margin) {
        top = st - gap - ch;
        left = clamp(sl, margin, vw - cw - margin);
        origin = 'left bottom';
      } else if (sr + gap + cw <= vw - margin) {
        left = sr + gap;
        top = clamp(st, margin, vh - ch - margin);
        origin = 'left top';
      } else if (sl - gap - cw >= margin) {
        left = sl - gap - cw;
        top = clamp(st, margin, vh - ch - margin);
        origin = 'right top';
      } else {
        left = vw - cw - margin;
        top = vh - ch - margin;
        origin = 'right bottom';
      }
    }
    // Moved with a transform (two custom properties the stylesheet reads), so a change of
    // step glides from wherever the card is. It grows from the side facing its control.
    n.card.style.transformOrigin = origin;
    n.card.style.setProperty('--tour-x', Math.round(Math.max(margin, left)) + 'px');
    n.card.style.setProperty('--tour-y', Math.round(Math.max(margin, top)) + 'px');
  }

  function tourShow() {
    var s = tour.state;
    var step = s.steps[s.i];
    if (needsTarget(step) && !findTarget(step.target)) {
      // The control this step points at is not on the page: leave the step out and carry on.
      s.steps.splice(s.i, 1);
      if (!s.steps.length) { tourEnd(false); return; }
      tourGo(Math.min(s.i, s.steps.length - 1));
      return;
    }
    var n = tourBuild();
    var total = s.steps.length;
    var last = s.i === total - 1;

    n.step.textContent = labels.step.replace('{n}', s.i + 1).replace('{total}', total);
    n.title.textContent = step.title;
    n.body.textContent = step.body;
    n.back.textContent = labels.back;
    n.next.textContent = labels.next;
    n.done.textContent = labels.understood;
    n.back.hidden = s.i === 0;
    n.next.hidden = last;
    // On the last step the only way forward is "I've understood".
    n.done.className = last ? 'btn btn-primary tour-done' : 'btn btn-quiet tour-done';

    tour.target = findTarget(step.target);
    if (tour.target && typeof tour.target.scrollIntoView === 'function') {
      try {
        tour.target.scrollIntoView({ block: 'center', inline: 'center', behavior: reducedMotion() ? 'auto' : 'smooth' });
      } catch (e) {
        tour.target.scrollIntoView();
      }
    }
    tourPlace();
    // Smooth scrolling moves the target after this; follow it.
    window.setTimeout(tourSchedule, 350);
    window.setTimeout(tourSchedule, 900);
    n.card.focus({ preventScroll: true });
    emit(doc, 'ui:tour-step', { index: s.i, step: step });
  }

  function tourGo(index) {
    var s = tour.state;
    if (!s || index < 0 || index >= s.steps.length) { return; }
    s.i = index;
    var page = stepPage(s, index);
    if (page && !samePage(page) && s.hop !== index) {
      // The step lives on another page: remember where we are and go there.
      s.hop = index;
      tourSave();
      window.location.assign(page);
      return;
    }
    s.hop = null;
    tourSave();
    tourUnpark();
    tourShow();
  }

  /* A page has just loaded with a tour in progress: carry on, or step aside. */
  function tourArrive() {
    var s = tour.state;
    if (!s) { return; }
    if (s.hop === s.i) {
      // The tour itself brought us here. If the address was redirected, this is the step's page.
      if (!onStepPage(s, s.i)) { s.steps[s.i].url = herePath(); }
      s.hop = null;
      tourSave();
      tourShow();
    } else if (onStepPage(s, s.i)) {
      tourShow();
    } else if (s.i + 1 < s.steps.length && s.steps[s.i + 1].url && samePage(s.steps[s.i + 1].url)) {
      // The person pressed the spotlit control and it led to the next step's page.
      s.i += 1;
      tourSave();
      tourShow();
    } else {
      // Somewhere else entirely: keep out of the way and offer to pick the tour up again.
      tourPark();
    }
  }

  function tourPark() {
    if (tour.chip || !tour.state) { return; }
    var chip = el('div', 'tour-resume');
    chip.setAttribute('role', 'status');
    var resume = el('button', 'btn btn-sm tour-resume-go', labels.resumeTour);
    var end = el('button', 'tour-close', '\u00d7');
    resume.type = end.type = 'button';
    end.setAttribute('aria-label', labels.endTour);
    end.title = labels.endTour;
    resume.addEventListener('click', function () { if (tour.state) { tourGo(tour.state.i); } });
    end.addEventListener('click', function () { tourEnd(false); });
    chip.appendChild(resume);
    chip.appendChild(end);
    doc.body.appendChild(chip);
    tour.chip = chip;
  }

  function tourUnpark() {
    if (tour.chip && tour.chip.parentNode) { tour.chip.parentNode.removeChild(tour.chip); }
    tour.chip = null;
  }

  function csrfToken() {
    var m = doc.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    if (m) { return decodeURIComponent(m[1]); }
    var input = doc.querySelector('input[name="csrfmiddlewaretoken"]');
    if (input) { return input.value; }
    var meta = doc.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute('content') : '';
  }

  function tourEnd(understood) {
    var s = tour.state;
    if (!s) { return; }
    tour.state = null;
    tourSave();
    if (tour.frame) { window.cancelAnimationFrame(tour.frame); tour.frame = 0; }
    tourUnpark();
    if (tour.nodes) {
      window.removeEventListener('resize', tourSchedule);
      window.removeEventListener('scroll', tourSchedule, true);
      doc.removeEventListener('keydown', tourTargetKeys, true);
      ['backdrop', 'spot', 'card'].forEach(function (k) {
        var node = tour.nodes[k];
        // The page is usable again at once; the fade is only for the eye.
        node.style.pointerEvents = 'none';
        leave(node);
      });
      tour.nodes = null;
    }
    tour.target = null;
    if (tour.opener && doc.body.contains(tour.opener)) { tour.opener.focus(); }
    tour.opener = null;
    if (understood && s.ackUrl && window.fetch) {
      // Same-origin only: tells the server not to offer the tour again.
      try {
        window.fetch(s.ackUrl, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'X-CSRFToken': csrfToken(), 'X-Requested-With': 'XMLHttpRequest' }
        }).catch(function () { /* the tour still ends */ });
      } catch (e) { /* the tour still ends */ }
    }
    emit(doc, understood ? 'ui:tour-ack' : 'ui:tour-close', { index: s.i });
  }

  function tourStart(steps, options) {
    options = options || {};
    var clean = cleanSteps(steps);
    if (!clean.length) { return false; }
    if (tour.state) { tourEnd(false); }
    var fresh = { steps: clean, i: 0, ackUrl: options.ackUrl || '', hop: null, home: herePath() };
    tour.checking = fresh;
    tourCheck(fresh, function () {
      if (tour.checking !== fresh) { return; }  // another tour was started meanwhile
      tour.checking = null;
      if (!fresh.steps.length) { tour.opener = null; return; }
      tour.state = fresh;
      tourGo(clamp(options.index || 0, 0, fresh.steps.length - 1));
    });
    return true;
  }

  function tourFromTrigger(trigger) {
    var ref = trigger.getAttribute('data-tour-start');
    var source = ref ? doc.querySelector(ref) : doc.querySelector('script[type="application/json"][data-tour-steps]');
    if (!source) { return; }
    var steps;
    try { steps = JSON.parse(source.textContent); } catch (e) { return; }
    var inDialog = trigger.closest('dialog');
    if (inDialog) { closeDialog(inDialog); }
    tour.opener = inDialog ? null : trigger;
    tourStart(steps, { ackUrl: trigger.getAttribute('data-tour-ack-url') || source.getAttribute('data-tour-ack-url') || '' });
  }

  /* ---------------------------------------------------------------- */
  /* One click handler for everything                                  */
  /* ---------------------------------------------------------------- */
  function onClick(ev) {
    var t = ev.target;
    if (!t || !t.closest) { return; }
    var hit;

    hit = t.closest('[data-confirm]');
    if (hit && hit.tagName !== 'FORM') {
      if (handleConfirmClick(ev, hit)) { return; }
    }

    hit = t.closest('[data-dialog-open]');
    if (hit) {
      ev.preventDefault();
      openDialog(doc.getElementById(hit.getAttribute('data-dialog-open')), hit);
      return;
    }

    hit = t.closest('[data-dialog-close]');
    if (hit) {
      ev.preventDefault();
      closeDialog(hit.closest('dialog'));
      return;
    }

    // A click on the dimmed area around a dialog closes it.
    if (t.tagName === 'DIALOG' && t.classList.contains('dialog') && !t.hasAttribute('data-static')) {
      var box = t.getBoundingClientRect();
      if (ev.clientX < box.left || ev.clientX > box.right || ev.clientY < box.top || ev.clientY > box.bottom) {
        closeDialog(t);
        return;
      }
    }

    hit = t.closest('.toast-close');
    if (hit) { removeToast(hit.closest('.toast')); return; }

    hit = t.closest('.tab[aria-controls]');
    if (hit) { ev.preventDefault(); selectTab(hit, false); return; }

    hit = t.closest('button.chip[aria-pressed]');
    if (hit) { toggleChip(hit); return; }

    hit = t.closest('[data-set-theme]');
    if (hit) { setTheme(hit.getAttribute('data-set-theme')); return; }

    hit = t.closest('[data-set-mode]');
    if (hit) { setMode(hit.getAttribute('data-set-mode')); return; }

    hit = t.closest('[data-tour-start]');
    if (hit) { ev.preventDefault(); tourFromTrigger(hit); return; }

    hit = t.closest('[data-toast]');
    if (hit) { toast(hit.getAttribute('data-toast'), hit.getAttribute('data-toast-kind') || 'ok'); return; }

    hit = t.closest('[data-print]');
    if (hit) { ev.preventDefault(); window.print(); }
  }

  function onSubmit(ev) {
    var form = ev.target;
    if (!form || !form.hasAttribute || !form.hasAttribute('data-confirm')) { return; }
    if (form.__uiConfirmed) { form.__uiConfirmed = false; return; }
    handleConfirmClick(ev, form);
  }

  function onChange(ev) {
    var t = ev.target;
    if (!t || !t.hasAttribute) { return; }
    if (t.hasAttribute('data-theme-select')) { setTheme(t.value); }
    if (t.hasAttribute('data-mode-select')) {
      setMode(t.value);
      saveModeOnServer(t.getAttribute('data-mode-url'), t.value);
    }
  }

  /* A mode switch with data-mode-url also keeps the choice with the signed-in person
     (same origin, CSRF header); the page has already changed, so a failure only means the
     choice lasts on this device alone. */
  function saveModeOnServer(url, mode) {
    if (!url || !window.fetch || MODES.indexOf(mode) === -1) { return; }
    try {
      window.fetch(url, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'X-CSRFToken': csrfToken(), 'X-Requested-With': 'XMLHttpRequest',
                   'Content-Type': 'application/x-www-form-urlencoded' },
        body: 'mode=' + encodeURIComponent(mode)
      }).catch(function () { /* kept on this device */ });
    } catch (e) { /* kept on this device */ }
  }

  /* Call after adding markup to the page yourself. */
  function refresh(scope) {
    scope = scope || doc;
    applySizes(scope);
    setupTabs(scope);
    setupReveal(scope);
    each(scope.querySelectorAll('.chips[data-filter], .chips[data-input]'), applyChips);
    each(scope.querySelectorAll('.toast-region .toast'), armToast);
    syncSwitches();
  }

  function ready() {
    try {
      refresh(doc);
    } catch (e) {
      // Whatever went wrong, never leave content hidden.
      root.classList.remove('js-reveal');
    }
    if (doc.querySelector('.toast-region')) { toastRegion(); }
    doc.addEventListener('click', onClick);
    doc.addEventListener('submit', onSubmit);
    doc.addEventListener('change', onChange);
    doc.addEventListener('keydown', tabKeys);
    // Touch screens only show the pressed (:active) state at once when something listens for touchstart.
    doc.addEventListener('touchstart', function () {}, { passive: true });

    var saved = tourLoad();
    if (saved) {
      tour.state = saved;
      window.requestAnimationFrame(function () { if (tour.state) { tourArrive(); } });
    } else {
      each(doc.querySelectorAll('dialog[data-open-on-load]'), function (d, i) {
        if (i === 0) { openDialog(d); }
      });
    }
  }

  // Page cross-fades are a nicety: if the browser skips or aborts one (a hidden tab,
  // a quick second click, a page that was already shown), say nothing. Both the page
  // being left (pageswap) and the page arriving (pagereveal) hold the promises.
  function quietTransition(ev) {
    var vt = ev && ev.viewTransition;
    if (!vt) { return; }
    each(['ready', 'finished', 'updateCallbackDone'], function (name) {
      try {
        if (vt[name] && typeof vt[name].catch === 'function') { vt[name].catch(function () {}); }
      } catch (err) { /* nothing to do */ }
    });
  }
  window.addEventListener('pagereveal', quietTransition);
  window.addEventListener('pageswap', quietTransition);
  // Some browsers reject a transition promise nobody can reach from script. Only
  // those rejections are swallowed here; every other error still reaches the console.
  window.addEventListener('unhandledrejection', function (ev) {
    var why = ev.reason;
    var name = why && why.name;
    var text = String((why && why.message) || '');
    if ((name === 'InvalidStateError' || name === 'AbortError' || name === 'TimeoutError') && /transition/i.test(text)) {
      ev.preventDefault();
    }
  });

  if (doc.readyState === 'loading') {
    doc.addEventListener('DOMContentLoaded', ready);
  } else {
    ready();
  }

  window.UI = {
    labels: labels,
    setTheme: setTheme,
    setMode: setMode,
    toast: toast,
    confirm: confirm,
    refresh: refresh,
    openDialog: openDialog,
    closeDialog: closeDialog,
    tour: {
      start: tourStart,
      stop: function () { tourEnd(false); },
      active: function () { return !!tour.state; },
      parked: function () { return !!tour.chip; }
    }
  };
})();
