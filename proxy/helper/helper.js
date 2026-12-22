/* "Trust this server" helper page: says whether this browser already trusts the server's
   certificate, by loading a one-pixel image over HTTPS. The image loads only when the
   certificate is trusted (or when a warning was clicked past earlier in this session). */
(function () {
  "use strict";
  var el = document.getElementById("trust-status");
  if (!el) { return; }
  var done = false;
  function finish(ok) {
    if (done) { return; }
    done = true;
    el.textContent = ok
      ? "This browser already trusts the server. You can continue to sign-in."
      : "This browser does not trust the server yet. Follow the steps below, then reload this page.";
    el.className = "status " + (ok ? "is-ok" : "is-warn");
  }
  var timer = window.setTimeout(function () { finish(false); }, 6000);
  var img = new Image();
  img.onload = function () { window.clearTimeout(timer); finish(true); };
  img.onerror = function () { window.clearTimeout(timer); finish(false); };
  img.src = el.getAttribute("data-probe") + "?t=" + Date.now();
}());
