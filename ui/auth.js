"use strict";
// Shared by the chat and the board (loaded first):
// - any API answer 401 (session expired / signed out elsewhere) sends you to the sign-in page, then back here;
// - wires the "Sign out" link; shows a warning when no password is set (anyone on the network can use the UI).
(() => {
  const toLogin = () => location.replace("/welcome?next=" + encodeURIComponent(location.pathname + location.search));
  const real = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    const r = await real(input, { credentials: "same-origin", ...(init || {}) });
    const url = typeof input === "string" ? input : input.url;
    if (r.status === 401 && url.startsWith("/api/") && !url.startsWith("/api/login")) toLogin();
    return r;
  };
  document.addEventListener("DOMContentLoaded", async () => {
    let me = { login: false, signed_in: false };
    try { me = await (await real("/api/whoami", { credentials: "same-origin" })).json(); } catch { return; }
    const out = document.getElementById("logout");
    if (out) {
      out.hidden = !(me.login && me.signed_in);
      out.onclick = async (e) => {
        e.preventDefault();
        await real("/api/logout", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}", credentials: "same-origin" });
        location.replace("/welcome");
      };
    }
    const warn = document.getElementById("noLogin");
    if (warn) warn.hidden = me.login;
  });
})();
