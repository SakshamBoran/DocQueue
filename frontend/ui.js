// Page chrome: page switching (hash routes), light/dark theme, mobile menu,
// and the deadline filters on the Coming up page.
(() => {
  "use strict";

  const THEME_KEY = "docqueue.theme";
  const root = document.documentElement;
  const toggle = document.getElementById("theme-toggle");
  const nav = document.getElementById("nav");
  const menuBtn = document.getElementById("menu-toggle");
  const navLinks = Array.from(document.querySelectorAll(".nav-links a"));
  const pages = Array.from(document.querySelectorAll(".page"));

  // ---------------------------------------------------------------- pages
  // #home, #coming-up, #documents, #how-it-works, #profile are pages.
  // #upload is a spot on the Home page.
  const PAGE_TITLES = {
    "home": "DocQueue",
    "coming-up": "Coming up · DocQueue",
    "documents": "Documents · DocQueue",
    "how-it-works": "How it works · DocQueue",
    "profile": "Profile · DocQueue",
  };
  const ANCHORS = { "upload": "home" };

  function route() {
    const hash = decodeURIComponent(location.hash.replace(/^#\/?/, "")) || "home";
    const page = PAGE_TITLES[hash] ? hash : (ANCHORS[hash] || "home");

    pages.forEach((p) => { p.hidden = p.dataset.page !== page; });
    navLinks.forEach((a) => {
      const on = a.dataset.page === page;
      a.classList.toggle("active", on);
      if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    });
    document.title = PAGE_TITLES[page];
    setMenu(false);

    const target = ANCHORS[hash] ? document.getElementById(hash) : null;
    if (target) {
      requestAnimationFrame(() => target.scrollIntoView({ behavior: "smooth", block: "start" }));
    } else {
      window.scrollTo({ top: 0 });
    }
  }

  window.addEventListener("hashchange", route);

  // ---------------------------------------------------------------- theme
  function applyTheme(theme) {
    root.setAttribute("data-theme", theme);
    toggle.setAttribute("aria-label", theme === "dark" ? "Switch to light mode" : "Switch to dark mode");
  }

  applyTheme(root.getAttribute("data-theme") === "dark" ? "dark" : "light");

  toggle.addEventListener("click", () => {
    const next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
    applyTheme(next);
    try { localStorage.setItem(THEME_KEY, next); } catch { /* storage unavailable */ }
  });

  if (window.matchMedia) {
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", (e) => {
      let saved = null;
      try { saved = localStorage.getItem(THEME_KEY); } catch { /* storage unavailable */ }
      if (!saved) applyTheme(e.matches ? "dark" : "light");
    });
  }

  // ---------------------------------------------------------------- mobile menu
  function setMenu(open) {
    nav.classList.toggle("open", open);
    menuBtn.setAttribute("aria-expanded", String(open));
    menuBtn.setAttribute("aria-label", open ? "Close menu" : "Open menu");
  }
  menuBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    setMenu(!nav.classList.contains("open"));
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") setMenu(false); });
  document.addEventListener("click", (e) => { if (!nav.contains(e.target)) setMenu(false); });

  // ---------------------------------------------------------------- deadline filters
  const list = document.getElementById("deadlines");
  document.querySelectorAll(".filter").forEach((btn) => {
    btn.setAttribute("aria-pressed", String(btn.classList.contains("is-on")));
    btn.addEventListener("click", () => {
      document.querySelectorAll(".filter").forEach((b) => {
        const on = b === btn;
        b.classList.toggle("is-on", on);
        b.setAttribute("aria-pressed", String(on));
      });
      list.dataset.filter = btn.dataset.filter;
    });
  });

  route();
})();
