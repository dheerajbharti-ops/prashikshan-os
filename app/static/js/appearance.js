/* Settings, Appearance: the live preview.
   The previews are re-themed with data attributes (data-theme, data-density, data-accent),
   which tokens.css and the generated /appearance.css already answer. Only a custom colour,
   which has no rule of its own, is set as a custom property through the CSSOM, the same
   way ui.js sizes bars; the content policy allows that and no style attribute is written. */
(function () {
  'use strict';

  var root = document.querySelector('[data-appearance-form]');
  if (!root) { return; }
  var form = root.closest('form');
  if (!form) { return; }
  var previews = root.querySelectorAll('.appearance-preview');
  var customBox = root.querySelector('[data-custom-fields]');
  var HEX = /^#[0-9a-fA-F]{6}$/;
  var PROPS = ['--brand-accent', '--brand-accent-ink', '--brand-accent-dark', '--brand-accent-dark-ink'];

  function value(name) {
    var el = form.querySelector('[name="' + name + '"]');
    return el ? el.value : '';
  }

  function chosenAccent() {
    var el = form.querySelector('[name="accent"]:checked');
    return el ? el.value : '';
  }

  function channel(hex, i) { return parseInt(hex.substr(1 + i * 2, 2), 16); }

  function luminance(hex) {
    var sum = [0.2126, 0.7152, 0.0722];
    var total = 0;
    for (var i = 0; i < 3; i++) {
      var v = channel(hex, i) / 255;
      v = v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
      total += sum[i] * v;
    }
    return total;
  }

  function ratio(a, b) {
    var la = luminance(a), lb = luminance(b);
    return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
  }

  function ink(hex, mode) {
    var first = mode === 'light' ? '#FFFFFF' : '#111114';
    var second = mode === 'light' ? '#111114' : '#FFFFFF';
    return ratio(first, hex) >= ratio(second, hex) ? first : second;
  }

  /* A rough dark-mode partner for the preview only; "Check colour" measures the real one. */
  function lifted(hex) {
    var out = '#';
    for (var i = 0; i < 3; i++) {
      var v = Math.round(channel(hex, i) + (255 - channel(hex, i)) * 0.45);
      out += ('0' + v.toString(16)).slice(-2);
    }
    return out.toUpperCase();
  }

  function sync() {
    var theme = value('theme') || 'aurora';
    var density = value('density') || 'comfortable';
    var accent = chosenAccent();
    var light = value('accent_custom');
    var dark = value('accent_custom_dark');
    if (customBox) { customBox.hidden = accent !== 'custom'; }
    Array.prototype.forEach.call(previews, function (p) {
      p.setAttribute('data-theme', theme);
      p.setAttribute('data-density', density);
      PROPS.forEach(function (prop) { p.style.removeProperty(prop); });
      if (accent === 'custom' && HEX.test(light)) {
        p.removeAttribute('data-accent');
        if (p.getAttribute('data-mode') === 'dark') {
          var d = HEX.test(dark) ? dark : lifted(light);
          p.style.setProperty('--brand-accent-dark', d);
          p.style.setProperty('--brand-accent-dark-ink', ink(d, 'dark'));
        } else {
          p.style.setProperty('--brand-accent', light);
          p.style.setProperty('--brand-accent-ink', ink(light, 'light'));
        }
      } else {
        p.setAttribute('data-accent', accent && accent !== 'custom' ? accent : 'theme');
      }
    });
  }

  form.addEventListener('change', sync);
  form.addEventListener('input', sync);
  sync();
})();
