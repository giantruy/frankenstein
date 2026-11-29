"use strict";
// Theme for every page (load it first): applies the saved choice to <html> (.dark / .frank) and exposes
// window.frankTheme = { name, cycle() }. Pages listen for the "frank-theme" event to redraw theme-coloured parts.
(() => {
  const THEMES = ["system", "light", "dark", "frankenstein"];
  const media = matchMedia("(prefers-color-scheme: dark)");
  let name = localStorage.getItem("frank-theme");
  if (!THEMES.includes(name)) name = "system";
  function apply() {
    const cl = document.documentElement.classList;
    cl.toggle("frank", name === "frankenstein");
    cl.toggle("dark", name === "dark" || (name === "system" && media.matches));
    document.dispatchEvent(new CustomEvent("frank-theme", { detail: name }));
  }
  media.addEventListener("change", apply);
  window.frankTheme = {
    get name() { return name; },
    cycle() { name = THEMES[(THEMES.indexOf(name) + 1) % THEMES.length]; localStorage.setItem("frank-theme", name); apply(); },
  };
  apply();
})();
