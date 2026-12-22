/* First sign-in slips: "Download slips" saves what is on this page as a plain text file,
   made here in the browser. Nothing is asked of the server, so the temporary passwords
   are never stored or sent again. */
(function () {
  'use strict';

  function text(root, name) {
    var node = root.querySelector('[data-slip-' + name + ']');
    return node ? node.textContent.replace(/\s+/g, ' ').trim() : '';
  }

  function build(region) {
    var rule = '- - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -';
    var lines = [];
    Array.prototype.forEach.call(region.querySelectorAll('[data-slip]'), function (slip) {
      lines.push(rule, '');
      // The organisation heads each slip when one is set; an empty line is never written.
      if (text(slip, 'org')) { lines.push(text(slip, 'org')); }
      if (text(slip, 'unit')) { lines.push(text(slip, 'unit')); }
      lines.push(text(slip, 'brand'));
      lines.push('');
      lines.push('Name:                ' + text(slip, 'name'));
      if (text(slip, 'role')) { lines.push('Role:                ' + text(slip, 'role')); }
      lines.push('User name:           ' + text(slip, 'username'));
      if (text(slip, 'howto')) { lines.push('How to sign in:       ' + text(slip, 'howto')); }
      if (text(slip, 'password')) { lines.push('Temporary password:  ' + text(slip, 'password')); }
      lines.push('Address:             ' + text(slip, 'address'));
      lines.push('');
      Array.prototype.forEach.call(slip.querySelectorAll('[data-slip-step]'), function (step, index) {
        lines.push((index + 1) + '. ' + step.textContent.replace(/\s+/g, ' ').trim());
      });
      lines.push('');
    });
    lines.push(rule, '');
    return lines.join('\r\n');
  }

  document.addEventListener('click', function (event) {
    var button = event.target.closest ? event.target.closest('[data-slips-download]') : null;
    if (!button) { return; }
    var region = document.querySelector('[data-slips]');
    if (!region) { return; }
    var blob = new Blob(['﻿' + build(region)], { type: 'text/plain;charset=utf-8' });
    var link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = button.getAttribute('data-slips-download') || 'first-sign-in-slips.txt';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    window.setTimeout(function () { URL.revokeObjectURL(link.href); }, 1000);
  });
})();
