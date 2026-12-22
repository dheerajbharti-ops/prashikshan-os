/* Dashboard heatmap and the person brief beside pickers. No inline script (CSP); the page
   works without this file: every square is a link, every brief is rendered on the server.
   - Heatmap: one tab stop for the grid (roving tabindex); arrow keys move a day (up/down)
     or a week (left/right); Enter follows the square's link. The current square is scrolled
     into view inside the sideways scroller on narrow screens.
   - Person brief: when a picker marked data-brief-url changes, the brief beside it is fetched
     from the same site and replaced (the server decides who may see it). */
(function () {
  'use strict';

  function iso(d) {
    var m = d.getMonth() + 1, day = d.getDate();
    return d.getFullYear() + '-' + (m < 10 ? '0' : '') + m + '-' + (day < 10 ? '0' : '') + day;
  }

  function heatmaps() {
    var grids = document.querySelectorAll('[data-heatmap]');
    Array.prototype.forEach.call(grids, function (grid) {
      var days = Array.prototype.slice.call(grid.querySelectorAll('a[data-date]'));
      if (!days.length) { return; }
      var index = {};
      days.forEach(function (a, i) {
        index[a.getAttribute('data-date')] = i;
        a.setAttribute('tabindex', '-1');
      });
      var current = grid.querySelector('a[data-current]') || days[0];
      current.setAttribute('tabindex', '0');

      grid.addEventListener('keydown', function (event) {
        var a = event.target.closest ? event.target.closest('a[data-date]') : null;
        var step = { ArrowUp: -1, ArrowDown: 1, ArrowLeft: -7, ArrowRight: 7 }[event.key];
        if (!a || !step) { return; }
        var parts = a.getAttribute('data-date').split('-');
        var d = new Date(+parts[0], +parts[1] - 1, +parts[2] + step);
        var next = index[iso(d)];
        if (next === undefined) { return; }
        event.preventDefault();
        a.setAttribute('tabindex', '-1');
        days[next].setAttribute('tabindex', '0');
        days[next].focus();
      });

      // Narrow screens: bring the current square into the visible part of the scroller.
      var rect = current.querySelector('rect');
      var svg = grid.querySelector('svg');
      if (rect && svg && grid.scrollWidth > grid.clientWidth) {
        var box = svg.viewBox && svg.viewBox.baseVal;
        var x = parseFloat(rect.getAttribute('x'));
        if (box && box.width) {
          grid.scrollLeft = Math.max(0, x / box.width * grid.scrollWidth - grid.clientWidth / 2);
        }
      }
    });
  }

  function briefs() {
    var pickers = document.querySelectorAll('select[data-brief-url]');
    Array.prototype.forEach.call(pickers, function (select) {
      var target = document.getElementById(select.getAttribute('data-brief-target'));
      if (!target || !window.fetch) { return; }
      // The work's domain, when the form has one, so the brief can say how the person fits it.
      var domain = document.getElementById(select.getAttribute('data-brief-domain') || '');
      function refresh() {
        if (!select.value) { return; }
        var url = select.getAttribute('data-brief-url');
        var sep = url.indexOf('?') === -1 ? '?' : '&';
        url += sep + 'person=' + encodeURIComponent(select.value);
        if (domain && domain.value) { url += '&domain=' + encodeURIComponent(domain.value); }
        fetch(url, {
          credentials: 'same-origin', headers: { 'X-Requested-With': 'fetch' }
        }).then(function (response) {
          return response.ok ? response.text() : '';
        }).then(function (html) {
          if (html) { target.innerHTML = html; }
        }).catch(function () { /* the server-rendered brief and its refresh button stay */ });
      }
      select.addEventListener('change', refresh);
      if (domain) { domain.addEventListener('change', refresh); }
    });
  }

  function start() {
    heatmaps();
    briefs();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
})();
