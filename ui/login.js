"use strict";
// Sign-in page: POST the password as JSON; the dispatcher sets an HttpOnly session cookie.
const $ = (id) => document.getElementById(id);

// only same-site paths may be the destination (no open redirect to another site)
function nextPath() {
  const n = new URLSearchParams(location.search).get("next") || "/";
  return n.startsWith("/") && !n.startsWith("//") && !n.startsWith("/\\") && !n.startsWith("/login") ? n : "/";
}

$("loginForm").onsubmit = async (e) => {
  e.preventDefault();
  const err = $("loginErr");
  err.hidden = true;
  $("loginBtn").disabled = true; $("loginBtn").textContent = "Signing in…";
  try {
    const r = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: $("pw").value }), credentials: "same-origin" });
    if (r.ok) { location.replace(nextPath()); return; }
    const j = await r.json().catch(() => ({}));
    err.textContent = j.error === "wrong password" ? "That password isn't right." : (j.error || "Couldn't sign in.");
    err.hidden = false;
    $("pw").select();
  } catch {
    err.textContent = "Can't reach Frankenstein. Check that the main laptop is running it.";
    err.hidden = false;
  } finally {
    $("loginBtn").disabled = false; $("loginBtn").textContent = "Sign in";
  }
};
