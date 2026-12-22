/* Help and walkthrough helpers. No inline code; safe under script-src 'self'.
   - The "Show me around" dialog: a ticked "don't show this again" box is sent to the server
     when the person chooses Start or Later.
   - The Help page: the search box filters topic titles and questions as you type. */
(function () {
  'use strict';
  var doc = document;

  function csrfToken() {
    var m = doc.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    if (m) { return decodeURIComponent(m[1]); }
    var input = doc.querySelector('input[name="csrfmiddlewaretoken"]');
    return input ? input.value : '';
  }

  function post(url) {
    if (!url || !window.fetch) { return; }
    try {
      window.fetch(url, {
        method: 'POST',
        credentials: 'same-origin',
        keepalive: true,
        headers: { 'X-CSRFToken': csrfToken(), 'X-Requested-With': 'XMLHttpRequest' }
      }).catch(function () { /* the dialog still closes */ });
    } catch (e) { /* the dialog still closes */ }
  }

  doc.addEventListener('click', function (ev) {
    var hit = ev.target && ev.target.closest ? ev.target.closest('[data-tour-offer]') : null;
    if (!hit) { return; }
    var dialog = hit.closest('dialog');
    var box = dialog ? dialog.querySelector('input[data-tour-never]') : null;
    if (box && box.checked) { post(dialog.getAttribute('data-ack-url')); }
  }, true);

  function setupSearch() {
    var box = doc.querySelector('[data-help-search]');
    if (!box) { return; }
    var items = doc.querySelectorAll('[data-help-title]');
    var groups = doc.querySelectorAll('[data-help-group]');
    var none = doc.querySelector('[data-help-none]');
    function apply() {
      var q = box.value.trim().toLowerCase();
      var shown = 0;
      Array.prototype.forEach.call(items, function (item) {
        var match = !q || item.getAttribute('data-help-title').toLowerCase().indexOf(q) !== -1;
        item.hidden = !match;
        if (match) { shown += 1; }
      });
      Array.prototype.forEach.call(groups, function (group) {
        group.hidden = !group.querySelector('[data-help-title]:not([hidden])');
      });
      if (none) { none.hidden = shown > 0; }
    }
    box.addEventListener('input', apply);
    box.addEventListener('search', apply);
  }

  if (doc.readyState === 'loading') {
    doc.addEventListener('DOMContentLoaded', setupSearch);
  } else {
    setupSearch();
  }
})();
