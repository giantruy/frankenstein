"use strict";
// Welcome page before sign-in. The button goes to the sign-in page (then back to where you were going), or straight
// in when you are already signed in or no password is set.
// same theme as the chat (saved choice, else the system's)
const mode = localStorage.getItem("frank-theme") || "system";
document.documentElement.classList.toggle("frank", mode === "frankenstein");
document.documentElement.classList.toggle("dark", mode === "dark" || (mode === "system" && matchMedia("(prefers-color-scheme: dark)").matches));

(async () => {
  const n = new URLSearchParams(location.search).get("next") || "/";
  const next = n.startsWith("/") && !n.startsWith("//") && !n.startsWith("/\\") && !/^\/(login|welcome)/.test(n) ? n : "/";
  const btn = document.getElementById("enter");
  btn.href = "/login?next=" + encodeURIComponent(next);
  try {
    const me = await (await fetch("/api/whoami", { credentials: "same-origin" })).json();
    if (!me.login || me.signed_in) {
      btn.textContent = "Open Frankenstein";
      btn.href = next;
      if (!me.login) document.getElementById("welcomeNote").textContent = "No password is set on this cluster.";
    }
  } catch { /* keep the sign-in button */ }
})();
