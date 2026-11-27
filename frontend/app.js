(() => {
  "use strict";

  const STORAGE_KEY = "docqueue.apiUrl";
  const LANG_KEY = "docqueue.lang";
  const POLL_MS = 3000;
  const STATUS_LABEL = {
    UPLOADING: "Queued",
    PROCESSING: "Processing",
    RETRYING: "Retrying",
    DONE: "Done",
    FAILED: "Dead letter",
  };
  const LANGUAGE_LABEL = { en: "English", hi: "Hindi", mixed: "English + Hindi", unknown: "–" };
  const QUALITY_LABEL = { good: "Good", fair: "Fair", poor: "Poor", none: "No text" };

  const $ = (id) => document.getElementById(id);
  const els = {
    conn: $("conn"), connText: $("conn-text"),
    setup: $("setup"), setupForm: $("setup-form"), apiInput: $("api-input"),
    drop: $("drop"), fileInput: $("file-input"), outbox: $("outbox"),
    deadlines: $("deadlines"), exportAll: $("export-all"),
    search: $("search"), summary: $("summary"), docs: $("docs"),
    viewer: $("viewer"), viewerTitle: $("viewer-title"), viewerId: $("viewer-id"),
    viewerFacts: $("viewer-facts"), viewerFound: $("viewer-found"),
    viewerWarn: $("viewer-warn"), viewerError: $("viewer-error"),
    viewerText: $("viewer-text"), viewerClose: $("viewer-close"), copyText: $("copy-text"),
  };

  let apiUrl = "";
  let query = "";
  let pollTimer = null;
  let lastCounts = {};
  let openDocId = null;
  let upcoming = [];

  // ------------------------------------------------------------ helpers

  function storageGet(key) {
    try { return localStorage.getItem(key) || ""; } catch { return ""; }
  }
  function storageSet(key, value) {
    try { localStorage.setItem(key, value); } catch { /* storage unavailable */ }
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function msBetween(a, b) {
    if (!a || !b) return null;
    const d = new Date(b) - new Date(a);
    return Number.isFinite(d) ? d : null;
  }

  function fmtMs(ms) {
    if (ms === null || ms === undefined) return "–";
    if (ms < 1000) return `${ms} ms`;
    return `${(ms / 1000).toFixed(ms < 10000 ? 2 : 1)} s`;
  }

  function fmtTime(iso) {
    if (!iso) return "–";
    return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function parseDay(isoDate) {
    const [y, m, d] = isoDate.split("-").map(Number);
    return new Date(y, m - 1, d);
  }

  function fmtDay(isoDate, opts = { weekday: "short", day: "numeric", month: "short" }) {
    return parseDay(isoDate).toLocaleDateString("en-IN", opts);
  }

  function fmtClock(hhmm) {
    if (!hhmm) return "";
    const [h, m] = hhmm.split(":").map(Number);
    return `${h % 12 || 12}:${String(m).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`;
  }

  function daysFromToday(isoDate) {
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    return Math.round((parseDay(isoDate) - today) / 86400000);
  }

  function relative(isoDate) {
    const n = daysFromToday(isoDate);
    if (n === 0) return "today";
    if (n === 1) return "tomorrow";
    if (n < 0) return `${-n} days ago`;
    return `in ${n} days`;
  }

  function setConn(state, text) {
    els.conn.dataset.state = state;
    els.connText.textContent = text;
  }

  const auth = window.DocAuth || { enabled: false };

  async function api(path, options = {}) {
    const headers = { "content-type": "application/json", ...(options.headers || {}) };
    if (auth.enabled) {
      const token = await auth.getToken();
      if (!token) { showSignedOut(); throw new Error("Please sign in."); }
      headers.authorization = `Bearer ${token}`;
    }
    const res = await fetch(apiUrl + path, { ...options, headers });
    let body = {};
    try { body = await res.json(); } catch { /* empty body */ }
    if (res.status === 401 && auth.enabled) {
      auth.forget();
      showSignedOut("Your session ended. Please sign in again.");
    }
    if (!res.ok) throw new Error(body.error || body.message || `Request failed (${res.status})`);
    return body;
  }

  // ------------------------------------------------------------ calendar (.ics) export

  function icsEscape(text) {
    return String(text || "").replace(/\\/g, "\\\\").replace(/;/g, "\\;")
      .replace(/,/g, "\\,").replace(/\r?\n/g, "\\n");
  }

  // iCalendar lines must be folded at 75 bytes (Hindi characters are 3 bytes each).
  function icsFold(line) {
    const enc = new TextEncoder();
    const out = [];
    let current = "";
    let bytes = 0;
    for (const ch of line) {
      const size = enc.encode(ch).length;
      if (bytes + size > (out.length ? 73 : 74)) {
        out.push(current);
        current = "";
        bytes = 0;
      }
      current += ch;
      bytes += size;
    }
    out.push(current);
    return out.join("\r\n ");
  }

  function utcStamp(date) {
    return date.toISOString().replace(/[-:]/g, "").replace(/\.\d{3}/, "");
  }

  function icsEvent(item, index) {
    const [y, m, d] = item.date.split("-").map(Number);
    const label = item.kind === "deadline" ? "Deadline" : "Event";
    const lines = [
      "BEGIN:VEVENT",
      `UID:${item.docId}-${item.date}-${index}@docqueue`,
      `DTSTAMP:${utcStamp(new Date())}`,
    ];
    if (item.time) {
      // Times on notices are Indian Standard Time (UTC+5:30); store them in UTC.
      const [hh, mm] = item.time.split(":").map(Number);
      const start = new Date(Date.UTC(y, m - 1, d, hh, mm) - 330 * 60000);
      lines.push(`DTSTART:${utcStamp(start)}`, `DTEND:${utcStamp(new Date(start.getTime() + 3600000))}`);
    } else {
      const next = new Date(Date.UTC(y, m - 1, d + 1));
      lines.push(`DTSTART;VALUE=DATE:${item.date.replace(/-/g, "")}`,
        `DTEND;VALUE=DATE:${next.toISOString().slice(0, 10).replace(/-/g, "")}`);
    }
    lines.push(
      `SUMMARY:${icsEscape(`${label}: ${item.title}`)}`,
      `DESCRIPTION:${icsEscape(`From ${item.filename || "a document"}, read by DocQueue.`)}`,
    );
    if (item.kind === "deadline") {
      lines.push("BEGIN:VALARM", "ACTION:DISPLAY",
        `DESCRIPTION:${icsEscape(item.title)}`,
        item.time ? "TRIGGER:-P1D" : "TRIGGER:-PT15H", "END:VALARM");
    }
    lines.push("END:VEVENT");
    return lines;
  }

  function downloadIcs(items, filename) {
    const lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//DocQueue//Deadlines//EN", "CALSCALE:GREGORIAN"];
    items.forEach((item, i) => lines.push(...icsEvent(item, i)));
    lines.push("END:VCALENDAR");
    const blob = new Blob([lines.map(icsFold).join("\r\n") + "\r\n"], { type: "text/calendar;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = el("a");
    a.href = url;
    a.download = filename;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  els.exportAll.addEventListener("click", () => downloadIcs(upcoming, "docqueue-deadlines.ics"));

  // ------------------------------------------------------------ events: names, urgency, calendar links

  const MONTH_WORDS = [
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sept",
    "sep", "oct", "nov", "dec", "जनवरी", "फरवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई",
    "अगस्त", "सितंबर", "सितम्बर", "अक्टूबर", "अक्तूबर", "नवंबर", "नवम्बर", "दिसंबर", "दिसम्बर",
  ].sort((a, b) => b.length - a.length).join("|");
  const NAME_STRIP = [
    new RegExp(`\\d{1,2}(?:st|nd|rd|th)?\\s*(?:of\\s+)?(?:${MONTH_WORDS})\\.?,?(?:\\s+\\d{4})?`, "giu"),
    new RegExp(`(?:${MONTH_WORDS})\\.?\\s+\\d{1,2}(?:st|nd|rd|th)?(?:,?\\s+\\d{4})?`, "giu"),
    /\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b/g,
    /\b\d{4}-\d{2}-\d{2}\b/g,
    /\b\d{1,2}(?::\d{2})?\s*(?:a\.?\s?m\.?|p\.?\s?m\.?)(?![a-z])/gi,
    /\b\d{1,2}:\d{2}\b/g,
  ];
  const TRAILING = /(?:\s+|^)(?:on|at|by|before|is|are|from|till|until|for|of|the|due|to|and|को|तक|से|है|में)\s*$|[\s,:;.\-–।|]+$/i;

  // "Registration closes on 29 November at 11:59 PM." -> "Registration closes"
  function eventName(item) {
    let name = item.title || "";
    NAME_STRIP.forEach((re) => { name = name.replace(re, " "); });
    name = name.replace(/\s+/g, " ").trim();
    let previous;
    do { previous = name; name = name.replace(TRAILING, "").trim(); } while (name !== previous);
    if (name.length < 3) name = `${item.docTypeLabel || "Document"} ${item.kind}`;
    if (/^[a-z]/.test(name)) name = name[0].toUpperCase() + name.slice(1);
    return name.length > 70 ? `${name.slice(0, 67)}…` : name;
  }

  // 4 = today or tomorrow ... 0 = more than two weeks away. Drives the colour gradient.
  function urgency(isoDate) {
    const n = daysFromToday(isoDate);
    if (n <= 1) return 4;
    if (n <= 3) return 3;
    if (n <= 7) return 2;
    if (n <= 14) return 1;
    return 0;
  }

  function nextDay(isoDate) {
    const [y, m, d] = isoDate.split("-").map(Number);
    return new Date(Date.UTC(y, m - 1, d + 1)).toISOString().slice(0, 10);
  }

  // Timed slot in IST: an event runs for an hour from its time; a deadline is the half hour before it.
  function slot(item) {
    const [h, m] = item.time.split(":").map(Number);
    const at = h * 60 + m;
    const [from, to] = item.kind === "deadline" ? [Math.max(at - 30, 0), at] : [at, Math.min(at + 60, 23 * 60 + 59)];
    const hhmm = (mins) => `${String(Math.floor(mins / 60)).padStart(2, "0")}:${String(mins % 60).padStart(2, "0")}`;
    return [hhmm(from), hhmm(to)];
  }

  function calendarDetails(item) {
    return `From the notice: "${item.title}"\nDocument: ${item.filename || "uploaded document"}\nAdded by DocQueue.`;
  }

  function googleCalendarUrl(item) {
    const day = item.date.replace(/-/g, "");
    const dates = item.time
      ? slot(item).map((t) => `${day}T${t.replace(":", "")}00`).join("/")
      : `${day}/${nextDay(item.date).replace(/-/g, "")}`;
    const params = new URLSearchParams({
      action: "TEMPLATE",
      text: `${item.kind === "deadline" ? "Deadline: " : ""}${eventName(item)}`,
      dates,
      details: calendarDetails(item),
      ctz: "Asia/Kolkata",
    });
    return `https://calendar.google.com/calendar/render?${params}`;
  }

  function outlookCalendarUrl(item) {
    const params = new URLSearchParams({
      path: "/calendar/action/compose",
      rru: "addevent",
      subject: `${item.kind === "deadline" ? "Deadline: " : ""}${eventName(item)}`,
      body: calendarDetails(item),
    });
    if (item.time) {
      const [from, to] = slot(item);
      params.set("startdt", `${item.date}T${from}:00+05:30`);
      params.set("enddt", `${item.date}T${to}:00+05:30`);
    } else {
      params.set("startdt", item.date);
      params.set("enddt", nextDay(item.date));
      params.set("allday", "true");
    }
    return `https://outlook.live.com/calendar/0/deeplink/compose?${params}`;
  }

  // ------------------------------------------------------------ event detail dialog

  const ev = {
    dialog: $("event-viewer"), kind: $("event-kind"), name: $("event-name"),
    when: $("event-when"), rel: $("event-rel"), quote: $("event-quote"),
    source: $("event-source"), google: $("event-google"), outlook: $("event-outlook"),
    ics: $("event-ics"), removeArea: $("event-remove-area"), remove: $("event-remove"),
    confirm: $("event-confirm"), confirmYes: $("event-confirm-yes"),
    confirmNo: $("event-confirm-no"), msg: $("event-msg"),
  };
  let openEventItem = null;

  function showConfirm(on) {
    ev.remove.hidden = on;
    ev.confirm.hidden = !on;
    if (on) ev.confirmNo.focus();
  }

  function openEvent(item) {
    openEventItem = item;
    ev.dialog.dataset.heat = urgency(item.date);
    ev.kind.className = `kind ${item.kind}`;
    ev.kind.textContent = item.kind;
    ev.name.textContent = eventName(item);
    ev.when.textContent = fmtDay(item.date, { weekday: "long", day: "numeric", month: "long", year: "numeric" })
      + (item.time ? ` · ${fmtClock(item.time)}` : " · all day");
    ev.rel.textContent = relative(item.date);
    ev.quote.textContent = item.title;
    ev.source.textContent = item.filename || "Open document";
    ev.google.href = googleCalendarUrl(item);
    ev.outlook.href = outlookCalendarUrl(item);
    ev.removeArea.hidden = !item.id;
    ev.msg.hidden = true;
    showConfirm(false);
    if (typeof ev.dialog.showModal === "function") {
      if (!ev.dialog.open) ev.dialog.showModal();
    } else {
      ev.dialog.setAttribute("open", "");
    }
  }

  ev.ics.addEventListener("click", () => {
    if (openEventItem) downloadIcs([openEventItem], `docqueue-${openEventItem.date}.ics`);
  });
  ev.source.addEventListener("click", () => {
    const docId = openEventItem && openEventItem.docId;
    ev.dialog.close();
    if (docId) openViewer(docId);
  });
  $("event-close").addEventListener("click", () => ev.dialog.close());
  ev.dialog.addEventListener("click", (e) => { if (e.target === ev.dialog) ev.dialog.close(); });
  ev.dialog.addEventListener("close", () => { openEventItem = null; });
  ev.remove.addEventListener("click", () => showConfirm(true));
  ev.confirmNo.addEventListener("click", () => showConfirm(false));
  ev.confirmYes.addEventListener("click", async () => {
    const item = openEventItem;
    if (!item || !item.id) return;
    ev.confirmYes.disabled = true;
    try {
      await api(`/deadlines/${encodeURIComponent(item.id)}`, { method: "DELETE" });
      ev.dialog.close();
      renderDeadlines(upcoming.filter((i) => i.id !== item.id));
      refresh();
    } catch (err) {
      ev.msg.hidden = false;
      ev.msg.textContent = `Couldn't remove it: ${err.message}`;
      showConfirm(false);
    } finally {
      ev.confirmYes.disabled = false;
    }
  });

  // Used in the document viewer's "Dates found" list.
  function calendarButton(item, label = "Add to calendar") {
    const btn = el("button", "btn ghost small", label);
    btn.type = "button";
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openEvent(item);
    });
    return btn;
  }

  // ------------------------------------------------------------ connection

  function normaliseUrl(url) {
    return (url || "").trim().replace(/\/+$/, "");
  }

  function connect(url) {
    apiUrl = normaliseUrl(url);
    if (!apiUrl) {
      els.setup.hidden = false;
      setConn("idle", "Not connected");
      return;
    }
    els.setup.hidden = true;
    setConn("idle", "Connecting…");
    refresh();
    startPolling();
  }

  els.setupForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const url = normaliseUrl(els.apiInput.value);
    storageSet(STORAGE_KEY, url);
    connect(url);
  });

  els.conn.addEventListener("dblclick", () => {
    els.apiInput.value = apiUrl;
    els.setup.hidden = false;
  });

  // ------------------------------------------------------------ polling

  function startPolling() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(() => { if (!document.hidden) refresh(); }, POLL_MS);
  }
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && apiUrl) refresh();
  });

  async function refresh() {
    if (!apiUrl) return;
    const q = query ? `?q=${encodeURIComponent(query)}` : "";
    const [docsRes, deadlinesRes] = await Promise.allSettled([
      api(`/documents${q}`),
      api("/deadlines"),
    ]);

    if (docsRes.status === "fulfilled") {
      const data = docsRes.value;
      setConn("ok", "Connected");
      renderDocs(data.documents || []);
      if (!query) {
        renderCounts(data.documents || []);
        setCount("docs", data.count);
      }
      els.summary.textContent = query
        ? `${data.count} document${data.count === 1 ? "" : "s"} contain “${els.search.value.trim()}”.`
        : `${data.count} document${data.count === 1 ? "" : "s"}. Refreshes every ${POLL_MS / 1000} seconds.`;
      if (openDocId) refreshViewer(openDocId, true);
    } else {
      setConn("error", "Can't reach API");
      els.summary.textContent = `Couldn't load documents: ${docsRes.reason.message}. `
        + "Check the API URL (double-click the status to change it).";
    }

    if (deadlinesRes.status === "fulfilled") renderDeadlines(deadlinesRes.value.deadlines || []);
  }

  // ------------------------------------------------------------ rendering: counters

  // Fills every element marked data-count="<name>" (menu badges, home shortcuts, filters).
  function setCount(name, n) {
    document.querySelectorAll(`[data-count="${name}"]`).forEach((node) => {
      node.textContent = n;
      if (node.classList.contains("nav-count")) node.hidden = !n;
    });
  }

  function renderNextUp(items) {
    const box = $("next-up");
    if (!box) return;
    box.replaceChildren();
    if (!items.length) {
      box.append(el("span", "next-empty", "Nothing coming up yet."));
      return;
    }
    const item = items[0];
    box.append(
      el("span", `kind ${item.kind}`, item.kind),
      el("span", "next-title", eventName(item)),
      el("span", "next-when", `${fmtDay(item.date)}${item.time ? `, ${fmtClock(item.time)}` : ""} · ${relative(item.date)}`),
    );
  }

  function renderCounts(docs) {
    const counts = { UPLOADING: 0, PROCESSING: 0, RETRYING: 0, DONE: 0, FAILED: 0 };
    docs.forEach((d) => { if (d.status in counts) counts[d.status] += 1; });
    Object.entries(counts).forEach(([stage, n]) => {
      const node = $(`c-${stage}`);
      node.textContent = n;
      if (lastCounts[stage] !== undefined && lastCounts[stage] !== n) {
        const li = node.parentElement;
        li.classList.remove("bump");
        void li.offsetWidth;
        li.classList.add("bump");
      }
    });
    lastCounts = counts;
  }

  // ------------------------------------------------------------ rendering: coming up

  function renderDeadlines(items) {
    upcoming = items;
    els.exportAll.hidden = items.length < 2;
    setCount("upcoming", items.length);
    setCount("upcoming-deadline", items.filter((i) => i.kind === "deadline").length);
    setCount("upcoming-event", items.filter((i) => i.kind !== "deadline").length);
    renderNextUp(items);
    els.deadlines.replaceChildren();
    if (!items.length) {
      els.deadlines.append(el("li", "empty",
        "Nothing coming up yet. Upload a notice with a date in it, like an exam circular."));
      return;
    }
    items.forEach((item) => {
      const li = el("li", `up-item${item.kind === "deadline" ? " is-deadline" : ""}`);
      li.dataset.heat = urgency(item.date);

      const btn = el("button", "up-btn");
      btn.type = "button";
      btn.setAttribute("aria-haspopup", "dialog");

      const date = el("span", "up-date", fmtDay(item.date) + (item.time ? ` · ${fmtClock(item.time)}` : ""));
      const name = el("span", "up-name", eventName(item));
      const foot = el("span", "up-foot");
      foot.append(el("span", "up-kind", item.kind), el("span", "up-rel", relative(item.date)));

      btn.append(date, name, foot);
      btn.setAttribute("aria-label", `${eventName(item)}, ${item.kind}, ${fmtDay(item.date)}, ${relative(item.date)}`);
      btn.addEventListener("click", () => openEvent(item));
      li.append(btn);
      els.deadlines.append(li);
    });
  }

  // ------------------------------------------------------------ rendering: documents

  function previewWithHighlight(text, term) {
    const frag = document.createDocumentFragment();
    if (!term) { frag.append(text); return frag; }
    const at = text.toLowerCase().indexOf(term);
    if (at === -1) { frag.append(text); return frag; }
    const start = Math.max(0, at - 40);
    if (start > 0) frag.append("…");
    frag.append(text.slice(start, at));
    frag.append(el("mark", null, text.slice(at, at + term.length)));
    frag.append(text.slice(at + term.length));
    return frag;
  }

  function confidenceBadge(d) {
    if (d.quality === "none") return el("span", "conf poor", "no text");
    if (d.confidence === null || d.confidence === undefined) return null;
    const badge = el("span", `conf ${d.quality || ""}`, `${d.confidence}%`);
    badge.title = `OCR confidence: ${QUALITY_LABEL[d.quality] || d.quality}`;
    return badge;
  }

  function renderDocs(docs) {
    els.docs.replaceChildren();
    if (!docs.length) {
      els.docs.append(el("li", "empty", query
        ? "No documents contain that text."
        : "No documents yet. Upload an image to start the pipeline."));
      return;
    }
    docs.forEach((d) => {
      const li = el("li", "doc");
      li.tabIndex = 0;
      li.setAttribute("role", "button");
      li.setAttribute("aria-label", `Open ${d.filename}`);

      li.append(el("span", "fname", d.filename || d.docId));
      const badges = el("span", "badges");
      if (d.status === "DONE" && d.docTypeLabel) badges.append(el("span", "tag", d.docTypeLabel));
      const conf = d.status === "DONE" ? confidenceBadge(d) : null;
      if (conf) badges.append(conf);
      badges.append(el("span", `pill ${d.status}`, STATUS_LABEL[d.status] || d.status));
      li.append(badges);

      const preview = el("span", "preview");
      if (d.status === "DONE") {
        const text = (d.preview || "").replace(/\s+/g, " ");
        if (text) preview.append(previewWithHighlight(text, query));
        else preview.textContent = "No text found in this image.";
      } else if (d.status === "RETRYING" || d.status === "FAILED") {
        preview.textContent = `Attempt ${d.attempts}: ${d.lastError || "worker error"}`;
      } else {
        preview.textContent = d.status === "PROCESSING"
          ? "Lambda worker is reading the image…"
          : "Waiting in the queue for a worker…";
      }
      li.append(preview);

      const meta = el("span", "meta");
      const bits = [`added ${fmtTime(d.createdAt)}`];
      if (d.status === "DONE") {
        bits.push(`${d.wordCount ?? 0} words`, `end-to-end ${fmtMs(msBetween(d.uploadedAt, d.processedAt))}`);
        if (d.language && d.language !== "en" && d.language !== "unknown") bits.push(LANGUAGE_LABEL[d.language]);
      }
      if (d.attempts > 1) bits.push(`${d.attempts} attempts`);
      meta.append(bits.join("  ·  "));
      if (d.status === "DONE" && d.nextDate) {
        meta.append("  ·  ");
        meta.append(el("span", "next", `next date ${fmtDay(d.nextDate)} (${relative(d.nextDate)})`));
      }
      li.append(meta);

      const open = () => openViewer(d.docId);
      li.addEventListener("click", open);
      li.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); }
      });
      els.docs.append(li);
    });
  }

  // ------------------------------------------------------------ viewer

  function fact(label, value) {
    const wrap = el("div");
    wrap.append(el("dt", null, label), el("dd", null, value));
    return wrap;
  }

  function foundSection(title, content) {
    const section = el("section");
    section.append(el("h4", null, title), content);
    return section;
  }

  function renderFound(d) {
    const sections = [];
    if (d.dates && d.dates.length) {
      const list = el("ul");
      d.dates.forEach((item) => {
        const row = el("li", "date-row");
        const when = el("span", "when");
        when.append(el("span", `kind ${item.kind}`, item.kind),
          fmtDay(item.date, { weekday: "short", day: "numeric", month: "short", year: "numeric" })
          + (item.time ? `, ${fmtClock(item.time)}` : ""));
        row.append(when, el("span", "title", item.title));
        if (item.kind !== "date") {
          const listed = upcoming.find((u) => u.docId === d.docId && u.date === item.date && u.title === item.title);
          row.append(calendarButton({ ...item, docId: d.docId, filename: d.filename, docTypeLabel: d.docTypeLabel,
            id: listed ? listed.id : "" }, "Details"));
        }
        list.append(row);
      });
      sections.push(foundSection("Dates found", list));
    }
    [["Amounts", d.amounts], ["Rooms and venues", d.rooms]].forEach(([title, values]) => {
      if (values && values.length) {
        const chips = el("div", "chips");
        values.forEach((v) => chips.append(el("span", "chip", v)));
        sections.push(foundSection(title, chips));
      }
    });
    els.viewerFound.replaceChildren(...sections);
  }

  async function refreshViewer(docId, silent) {
    try {
      const d = await api(`/documents/${encodeURIComponent(docId)}`);
      if (openDocId !== docId) return;
      els.viewerTitle.textContent = d.filename;
      els.viewerId.textContent = d.docId;

      const done = d.status === "DONE";
      els.viewerFacts.replaceChildren(
        fact("Status", STATUS_LABEL[d.status] || d.status),
        fact("Type", done ? d.docTypeLabel || "–" : "–"),
        fact("Language", done ? LANGUAGE_LABEL[d.language] || "–" : (d.lang === "eng+hin" ? "Eng + Hin" : "English")),
        fact("OCR confidence", done && d.confidence !== null ? `${d.confidence}% ${QUALITY_LABEL[d.quality] || ""}` : "–"),
        fact("Attempts", d.attempts ?? 0),
        fact("Wait in queue", fmtMs(msBetween(d.uploadedAt, d.startedAt))),
        fact("OCR time", fmtMs(d.ocrMs)),
        fact("End-to-end", fmtMs(msBetween(d.uploadedAt, d.processedAt))),
      );

      let warning = "";
      if (done && (d.quality === "poor" || d.quality === "fair")) {
        warning = `OCR confidence is ${QUALITY_LABEL[d.quality].toLowerCase()} (${d.confidence}%, `
          + `${d.lowConfidenceWords} uncertain words). Some words or dates may be wrong. `
          + "A flat, well-lit, straight photo usually fixes this.";
      } else if (done && d.quality === "none") {
        warning = "No text could be read from this image. Retake the photo closer, flat and well-lit, "
          + "or choose English + Hindi if the document is in Hindi.";
      }
      els.viewerWarn.hidden = !warning;
      els.viewerWarn.textContent = warning;
      els.viewerError.hidden = !d.lastError;
      els.viewerError.textContent = d.lastError ? `Last error: ${d.lastError}` : "";

      if (done) renderFound(d); else els.viewerFound.replaceChildren();
      els.viewerText.classList.toggle("is-hi", done && (d.language === "hi" || d.language === "mixed"));
      els.viewerText.lang = done && d.language === "hi" ? "hi" : "";
      els.viewerText.textContent = done
        ? (d.text || "No text was found in this image.")
        : "Text will appear here once the worker finishes.";
    } catch (err) {
      if (!silent) els.viewerText.textContent = `Couldn't load this document: ${err.message}`;
    }
  }

  function openViewer(docId) {
    openDocId = docId;
    els.viewerTitle.textContent = "Loading…";
    els.viewerId.textContent = docId;
    els.viewerFacts.replaceChildren();
    els.viewerFound.replaceChildren();
    els.viewerWarn.hidden = true;
    els.viewerError.hidden = true;
    els.viewerText.textContent = "";
    if (typeof els.viewer.showModal === "function") {
      if (!els.viewer.open) els.viewer.showModal();
    } else {
      els.viewer.setAttribute("open", "");
    }
    refreshViewer(docId, false);
  }

  els.viewerClose.addEventListener("click", () => els.viewer.close());
  els.viewer.addEventListener("close", () => { openDocId = null; });
  els.viewer.addEventListener("click", (e) => { if (e.target === els.viewer) els.viewer.close(); });
  els.copyText.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(els.viewerText.textContent);
      els.copyText.textContent = "Copied";
      setTimeout(() => { els.copyText.textContent = "Copy text"; }, 1500);
    } catch { /* clipboard blocked */ }
  });

  // ------------------------------------------------------------ uploads

  function selectedLanguage() {
    const checked = document.querySelector('input[name="lang"]:checked');
    return checked ? checked.value : "eng";
  }

  document.querySelectorAll('input[name="lang"]').forEach((input) => {
    if (input.value === storageGet(LANG_KEY)) input.checked = true;
    input.addEventListener("change", () => storageSet(LANG_KEY, input.value));
  });

  function addOutboxRow(file) {
    const li = el("li");
    const state = el("span", "state", "Requesting link…");
    const bar = el("div", "bar");
    const fill = el("span");
    bar.append(fill);
    li.append(el("span", "name", file.name), state, bar);
    els.outbox.prepend(li);
    return {
      set(text, pct, isErr) {
        state.textContent = text;
        state.classList.toggle("err", Boolean(isErr));
        if (pct !== undefined) fill.style.width = `${pct}%`;
      },
      remove(after) { setTimeout(() => li.remove(), after); },
    };
  }

  function putWithProgress(url, file, onProgress) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("PUT", url);
      xhr.setRequestHeader("Content-Type", file.type);
      xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress((e.loaded / e.total) * 100); };
      xhr.onload = () => (xhr.status >= 200 && xhr.status < 300)
        ? resolve() : reject(new Error(`S3 rejected the upload (${xhr.status})`));
      xhr.onerror = () => reject(new Error("Network error during upload"));
      xhr.send(file);
    });
  }

  async function uploadFile(file) {
    const row = addOutboxRow(file);
    if (!["image/png", "image/jpeg"].includes(file.type)) {
      row.set("Only PNG or JPEG", 0, true);
      return;
    }
    if (!apiUrl) {
      row.set("Connect an API first", 0, true);
      return;
    }
    try {
      const link = await api("/upload-url", {
        method: "POST",
        body: JSON.stringify({
          filename: file.name, contentType: file.type, size: file.size, language: selectedLanguage(),
        }),
      });
      row.set("Uploading to S3…", 5);
      await putWithProgress(link.uploadUrl, file, (pct) => row.set("Uploading to S3…", pct));
      row.set("Uploaded, now in the queue", 100);
      row.remove(4000);
      refresh();
    } catch (err) {
      row.set(err.message, 100, true);
    }
  }

  function handleFiles(files) {
    Array.from(files).forEach(uploadFile);
  }

  els.fileInput.addEventListener("change", () => {
    handleFiles(els.fileInput.files);
    els.fileInput.value = "";
  });
  ["dragenter", "dragover"].forEach((type) => els.drop.addEventListener(type, (e) => {
    e.preventDefault();
    els.drop.classList.add("over");
  }));
  ["dragleave", "drop"].forEach((type) => els.drop.addEventListener(type, (e) => {
    e.preventDefault();
    els.drop.classList.remove("over");
  }));
  els.drop.addEventListener("drop", (e) => handleFiles(e.dataTransfer.files));

  // ------------------------------------------------------------ search

  let searchTimer = null;
  els.search.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      query = els.search.value.trim().toLowerCase();
      refresh();
    }, 300);
  });

  // ------------------------------------------------------------ signed in / out

  const signin = {
    screen: $("signin"), error: $("signin-error"), ok: $("signin-ok"),
    tabs: Array.from(document.querySelectorAll(".auth-tab")),
    forms: Array.from(document.querySelectorAll(".auth-form")),
  };
  let pendingEmail = "";
  let pendingPassword = "";  // kept in memory only, to sign in right after verifying

  function initials(name, email) {
    const words = (name || email || "?").replace(/@.*/, "").split(/[\s._-]+/).filter(Boolean);
    return ((words[0] || "?")[0] + (words.length > 1 ? words[words.length - 1][0] : "")).toUpperCase();
  }

  function authMessage(text, isError) {
    signin.error.hidden = !(text && isError);
    signin.ok.hidden = !(text && !isError);
    (isError ? signin.error : signin.ok).textContent = text || "";
    if (!text) { signin.error.textContent = ""; signin.ok.textContent = ""; }
  }

  function authMode(mode, message, isError) {
    signin.forms.forEach((f) => { f.hidden = f.dataset.form !== mode; });
    const tab = mode === "signup" ? "signup" : "signin";
    signin.tabs.forEach((t) => {
      const on = t.dataset.mode === tab;
      t.classList.toggle("is-on", on);
      t.setAttribute("aria-selected", String(on));
    });
    document.querySelectorAll('[data-slot="email"]').forEach((n) => { n.textContent = pendingEmail; });
    const form = signin.forms.find((f) => f.dataset.form === mode);
    if (form && form.elements.email && pendingEmail && !form.elements.email.value) form.elements.email.value = pendingEmail;
    authMessage(message, isError);
    const first = form && Array.from(form.elements).find((el) => el.tagName === "INPUT" && !el.value);
    if (first && !signin.screen.hidden) first.focus();
  }

  function showSignedOut(message) {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    document.body.classList.add("signed-out");
    signin.screen.hidden = false;
    $("profile-btn").hidden = true;
    authMode("signin", message, Boolean(message));
  }

  function showSignedIn(user) {
    document.body.classList.remove("signed-out");
    signin.screen.hidden = true;
    const btn = $("profile-btn");
    btn.hidden = false;
    $("avatar-initials").textContent = initials(user.name, user.email);
    btn.title = user.email ? `Signed in as ${user.email}` : "Your profile";
  }

  function enterApp() {
    pendingPassword = "";
    signin.forms.forEach((f) => f.reset());
    showSignedIn(auth.user());
    const configured = (window.DOCQUEUE_CONFIG && window.DOCQUEUE_CONFIG.apiUrl) || "";
    connect(configured || storageGet(STORAGE_KEY));
    if (apiUrl) loadProfile();
  }

  const validEmail = (v) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v.trim());
  const validPassword = (v) => v.length >= 8 && /[a-z]/.test(v) && /\d/.test(v);
  const PASSWORD_RULE = "Password must be at least 8 characters, with a lowercase letter and a number.";

  // Each form returns an error message to show, or nothing when it succeeded.
  const handlers = {
    async signin(f) {
      const email = f.elements.email.value; const password = f.elements.password.value;
      if (!validEmail(email)) return "Enter a valid email address.";
      if (!password) return "Enter your password.";
      try {
        await auth.signIn(email, password);
        enterApp();
      } catch (err) {
        if (err.code === "UserNotConfirmedException") {
          pendingEmail = email.trim(); pendingPassword = password;
          await auth.resend(pendingEmail).catch(() => {});
          authMode("verify", "Your email isn't verified yet. We've sent you a new code.");
          return null;
        }
        return err.message;
      }
      return null;
    },
    async signup(f) {
      const name = f.elements.name.value.trim(); const email = f.elements.email.value;
      const password = f.elements.password.value;
      if (!name) return "Enter your name.";
      if (!validEmail(email)) return "Enter a valid email address.";
      if (!validPassword(password)) return PASSWORD_RULE;
      await auth.signUp(name, email, password);
      pendingEmail = email.trim(); pendingPassword = password;
      authMode("verify");
      return null;
    },
    async verify(f) {
      const code = f.elements.code.value.trim();
      if (!/^\d{6}$/.test(code)) return "Enter the 6-digit code from the email.";
      await auth.confirm(pendingEmail, code);
      if (pendingPassword) {
        await auth.signIn(pendingEmail, pendingPassword);
        enterApp();
      } else {
        authMode("signin", "Email verified. You can sign in now.");
      }
      return null;
    },
    async forgot(f) {
      const email = f.elements.email.value;
      if (!validEmail(email)) return "Enter a valid email address.";
      await auth.forgot(email);
      pendingEmail = email.trim();
      authMode("reset");
      return null;
    },
    async reset(f) {
      const code = f.elements.code.value.trim(); const password = f.elements.password.value;
      if (!/^\d{6}$/.test(code)) return "Enter the 6-digit code from the email.";
      if (!validPassword(password)) return PASSWORD_RULE;
      await auth.resetPassword(pendingEmail, code, password);
      authMode("signin", "Password changed. Sign in with your new password.");
      return null;
    },
  };

  signin.forms.forEach((form) => {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const button = form.querySelector('button[type="submit"]');
      button.disabled = true;
      authMessage("");
      try {
        const problem = await handlers[form.dataset.form](form);
        if (problem) authMessage(problem, true);
      } catch (err) {
        authMessage(err.message, true);
      } finally {
        button.disabled = false;
      }
    });
  });
  signin.tabs.forEach((t) => t.addEventListener("click", () => authMode(t.dataset.mode)));
  document.querySelectorAll("[data-go]").forEach((b) => b.addEventListener("click", () => authMode(b.dataset.go)));
  document.querySelector('[data-action="resend"]').addEventListener("click", async () => {
    try {
      await auth.resend(pendingEmail);
      authMessage(`New code sent to ${pendingEmail}.`);
    } catch (err) {
      authMessage(err.message, true);
    }
  });

  // ------------------------------------------------------------ profile

  const pf = {
    form: $("profile-form"), display: $("profile-display"), email: $("profile-email"),
    avatar: $("profile-avatar"), name: $("pf-name"), branch: $("pf-branch"), year: $("pf-year"),
    alerts: $("pf-alerts"), reminder: $("pf-reminder"), status: $("pf-status"),
    save: $("pf-save"), msg: $("pf-msg"), method: $("account-method"), signOut: $("sign-out"),
  };
  const BRANCH_NAMES = {};
  Array.from(pf.branch.options).forEach((o) => { if (o.value) BRANCH_NAMES[o.value] = o.value; });
  const ALERT_TEXT = {
    off: "Alerts are off. Turn them on to get emails at your address above.",
    confirmed: "Alerts are on and your email is confirmed.",
    pending: "Almost there: AWS sent you an email titled “AWS Notification - Subscription Confirmation”. Click the link in it to start getting alerts. Save again to resend it.",
    missing: "Alerts are on, but no email is set up yet. Press Save to send the confirmation email.",
  };

  function renderProfile(p) {
    const name = p.name || "";
    pf.display.textContent = name || "Your profile";
    pf.email.textContent = p.email || "";
    pf.avatar.textContent = initials(name, p.email);
    $("avatar-initials").textContent = initials(name, p.email);
    if (document.activeElement !== pf.name) pf.name.value = name;
    if (p.branch && !BRANCH_NAMES[p.branch]) {
      pf.branch.append(new Option(p.branch, p.branch));
      BRANCH_NAMES[p.branch] = p.branch;
    }
    pf.branch.value = p.branch || "";
    pf.year.value = p.year || "";
    pf.alerts.checked = Boolean(p.alertsOn);
    pf.reminder.value = String(p.reminderDays || 0);
    pf.reminder.disabled = !p.alertsOn;
    const state = p.alertStatus || "off";
    pf.status.dataset.state = state;
    pf.status.textContent = ALERT_TEXT[state] || "";
    pf.method.textContent = auth.enabled ? `Signed in as ${p.email}.` : "Local test mode: no sign-in.";
  }

  async function loadProfile() {
    try {
      renderProfile(await api("/profile"));
    } catch (err) {
      pf.msg.textContent = `Couldn't load your profile: ${err.message}`;
    }
  }

  pf.alerts.addEventListener("change", () => { pf.reminder.disabled = !pf.alerts.checked; });

  pf.form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = pf.name.value.trim();
    if (!name) {
      pf.msg.textContent = "Please enter your name.";
      pf.name.focus();
      return;
    }
    pf.save.disabled = true;
    pf.msg.textContent = "Saving…";
    try {
      const saved = await api("/profile", {
        method: "PUT",
        body: JSON.stringify({
          name, branch: pf.branch.value, year: pf.year.value,
          alertsOn: pf.alerts.checked, reminderDays: Number(pf.reminder.value),
        }),
      });
      renderProfile(saved);
      pf.msg.textContent = "Saved.";
      setTimeout(() => { if (pf.msg.textContent === "Saved.") pf.msg.textContent = ""; }, 3000);
    } catch (err) {
      pf.msg.textContent = `Couldn't save: ${err.message}`;
    } finally {
      pf.save.disabled = false;
    }
  });

  pf.signOut.addEventListener("click", async () => {
    if (!auth.enabled) { location.hash = "#home"; return; }
    await auth.signOut();
    location.hash = "#home";
    showSignedOut("You've signed out.");
    signin.error.hidden = true;
    signin.ok.hidden = false;
    signin.ok.textContent = "You've signed out.";
  });

  window.addEventListener("hashchange", () => { if (location.hash === "#profile" && apiUrl) loadProfile(); });

  // ------------------------------------------------------------ start

  async function start() {
    const configured = (window.DOCQUEUE_CONFIG && window.DOCQUEUE_CONFIG.apiUrl) || "";
    if (auth.enabled) {
      const token = await auth.getToken();
      if (!token) {
        showSignedOut();
        return;
      }
      showSignedIn(auth.user());
    } else {
      showSignedIn({ name: "Local user", email: "" });
    }
    connect(configured || storageGet(STORAGE_KEY));
    if (apiUrl) loadProfile();
  }

  start();
})();
