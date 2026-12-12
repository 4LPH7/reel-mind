"""Zero-build local web dashboard: progress, search, inbox triage, and queue upkeep."""

# Embedded HTML/CSS/JS keeps its natural line lengths.
# ruff: noqa: E501

from __future__ import annotations

import base64
import os

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Reel Mind</title>
  <style nonce="__NONCE__">
    :root {
      color-scheme: light dark;
      --ground: #f6f4ef;
      --surface: #fffdf8;
      --ink: #1c1b19;
      --muted: #5f5b53;
      --line: #e2ddd2;
      --accent: #b4441c;
      --accent-ink: #ffffff;
      --bad: #a3261b;
      --good: #2f6b3a;
      --serif: "Iowan Old Style", "Charter", "Palatino Linotype", Georgia, serif;
      --sans: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      --s1: 0.25rem; --s2: 0.5rem; --s3: 0.75rem; --s4: 1rem; --s6: 1.5rem; --s8: 2rem; --s12: 3rem;
      --r-sm: 6px; --r-md: 10px;
      --ease: cubic-bezier(0.16, 1, 0.3, 1);
      --fast: 160ms;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --ground: #151412;
        --surface: #1d1c19;
        --ink: #ece8df;
        --muted: #a39d91;
        --line: #2e2c27;
        --accent: #f08a5d;
        --accent-ink: #1c1b19;
        --bad: #f2867a;
        --good: #8cc79a;
      }
    }
    * { box-sizing: border-box; }
    [hidden] { display: none !important; }
    html { -webkit-text-size-adjust: 100%; }
    body {
      margin: 0;
      font: 16px/1.55 var(--sans);
      background: var(--ground);
      color: var(--ink);
    }
    ::selection { background: var(--accent); color: var(--accent-ink); }
    .wrap { max-width: 680px; margin: 0 auto; padding: var(--s8) var(--s4) var(--s12); }
    .skip {
      position: absolute; left: -999px; top: var(--s3);
      background: var(--accent); color: var(--accent-ink);
      padding: var(--s2) var(--s3); border-radius: var(--r-sm);
    }
    .skip:focus { left: var(--s3); }
    :where(a, button, input, summary):focus-visible {
      outline: 2px solid var(--accent);
      outline-offset: 2px;
    }
    a { color: var(--accent); text-underline-offset: 3px; }
    h1, h2, h3 { margin: 0; text-wrap: balance; }
    h1 { font: 600 1.5rem/1.2 var(--serif); letter-spacing: -0.01em; }
    h2 { font-size: 1rem; font-weight: 600; }
    h3 { font: 600 1.25rem/1.3 var(--serif); }
    p { margin: 0; }
    .muted { color: var(--muted); }
    .small { font-size: 0.875rem; }
    .num { font-variant-numeric: tabular-nums; }

    .top { display: flex; align-items: baseline; justify-content: space-between; gap: var(--s4); }
    section { margin-block-start: var(--s8); }
    .section-head {
      display: flex; align-items: baseline; justify-content: space-between;
      gap: var(--s3); margin-block-end: var(--s3);
    }

    button, .btn {
      font: inherit; font-weight: 600; font-size: 0.9375rem;
      min-block-size: 44px; padding: 0 var(--s4);
      border-radius: var(--r-sm); border: 1px solid var(--line);
      background: var(--surface); color: var(--ink); cursor: pointer;
      display: inline-flex; align-items: center; gap: var(--s2); white-space: nowrap;
      transition: background-color var(--fast) var(--ease), border-color var(--fast) var(--ease),
        transform var(--fast) var(--ease);
    }
    button:hover { border-color: var(--muted); }
    button:active { transform: scale(0.96); }
    button:disabled { opacity: 0.5; cursor: not-allowed; transform: none; }
    button[aria-busy="true"] { cursor: progress; opacity: 0.7; }
    button.primary { background: var(--accent); color: var(--accent-ink); border-color: transparent; }
    button.primary:hover { filter: brightness(1.06); }
    button.quiet { border-color: transparent; background: transparent; color: var(--muted); }
    button.quiet:hover { color: var(--ink); }
    button.danger { color: var(--bad); }
    kbd {
      font: 600 0.75rem/1 var(--sans); padding: 2px 6px; border-radius: 4px;
      border: 1px solid var(--line); color: var(--muted); font-variant-numeric: tabular-nums;
    }
    button.primary kbd { color: inherit; border-color: currentColor; opacity: 0.8; }

    input {
      font: inherit; min-block-size: 44px; padding: 0 var(--s3);
      border-radius: var(--r-sm); border: 1px solid var(--line);
      background: var(--surface); color: var(--ink); inline-size: 100%;
    }
    input:hover { border-color: var(--muted); }
    input[aria-invalid="true"] { border-color: var(--bad); }
    label { display: block; font-weight: 600; margin-block-end: var(--s2); }

    /* Unlock */
    .unlock {
      max-width: 400px; margin: 12vh auto 0; padding: var(--s6);
      background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-md);
    }
    .unlock form { margin-block-start: var(--s6); display: grid; gap: var(--s3); }
    .error { color: var(--bad); }

    /* Progress */
    .progress { margin-block-start: var(--s6); }
    .progress p { margin-block-end: var(--s2); }
    .bar {
      block-size: 6px; border-radius: 3px; background: var(--line); overflow: hidden;
    }
    .bar span {
      display: block; block-size: 100%; inline-size: 0; background: var(--accent);
      transition: inline-size 400ms var(--ease);
    }
    .notice {
      margin-block-start: var(--s4); padding: var(--s3) var(--s4);
      border-inline-start: 3px solid var(--bad); background: var(--surface);
      border-radius: 0 var(--r-sm) var(--r-sm) 0;
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--s3);
    }

    /* Search */
    .search { display: flex; gap: var(--s2); }
    .search input { flex: 1; min-inline-size: 0; }
    .results { list-style: none; margin: var(--s4) 0 0; padding: 0; }
    .results li { padding-block: var(--s3); border-block-end: 1px solid var(--line); }
    .results li:last-child { border-block-end: 0; }
    .results a { font-weight: 600; text-decoration: none; color: var(--ink); }
    .results a:hover { color: var(--accent); text-decoration: underline; }
    .answer {
      margin-block-start: var(--s4); font: 1.0625rem/1.6 var(--serif);
      white-space: pre-wrap;
    }

    /* Inbox card */
    .card {
      background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-md);
      padding: var(--s6); display: grid; gap: var(--s4);
    }
    .card.with-cover { grid-template-columns: 120px minmax(0, 1fr); align-items: start; }
    .cover {
      inline-size: 120px; aspect-ratio: 9 / 16; object-fit: cover;
      border-radius: var(--r-sm); background: var(--line);
    }
    .card-body { display: grid; gap: var(--s3); min-inline-size: 0; }
    .meta { display: flex; flex-wrap: wrap; gap: var(--s1) var(--s3); }
    .takeaway { font: 1.0625rem/1.6 var(--serif); }
    .actions { display: flex; flex-wrap: wrap; gap: var(--s2); margin-block-start: var(--s4); }
    .pager { display: flex; align-items: center; gap: var(--s2); }
    .empty {
      padding: var(--s6); border: 1px dashed var(--line); border-radius: var(--r-md);
      color: var(--muted);
    }

    /* Queue */
    details { border-block-start: 1px solid var(--line); padding-block-start: var(--s4); }
    summary { cursor: pointer; font-weight: 600; min-block-size: 44px; display: flex; align-items: center; }
    table { inline-size: 100%; border-collapse: collapse; margin-block-start: var(--s3); font-size: 0.875rem; }
    th, td { text-align: left; padding: var(--s2) var(--s2) var(--s2) 0; border-block-end: 1px solid var(--line); }
    th { color: var(--muted); font-weight: 600; }
    td.status-failed, td.status-dead_letter { color: var(--bad); }
    td.status-done { color: var(--good); }
    .table-scroll { overflow-x: auto; }

    #toast { min-block-size: 1.5rem; margin-block-start: var(--s3); }

    @media (max-width: 560px) {
      .wrap { padding-block-start: var(--s6); }
      .card { padding: var(--s4); }
      .card.with-cover { grid-template-columns: minmax(0, 1fr); }
      .cover { inline-size: 96px; }
      .search { flex-wrap: wrap; }
      .search input { flex-basis: 100%; }
      .search button { flex: 1; justify-content: center; }
      .col-source, .col-updated { display: none; }
    }
    @media (hover: none) {
      kbd { display: none; }
    }
    @media (prefers-reduced-motion: reduce) {
      *, *::before, *::after { transition: none !important; }
    }
  </style>
</head>
<body>
  <a href="#main" class="skip">Skip to content</a>

  <div id="unlock-view" class="wrap" hidden>
    <div class="unlock">
      <h1>Reel Mind</h1>
      <p class="muted">Enter your webhook secret to open your Reels.</p>
      <form id="secret-form" novalidate>
        <div>
          <label for="secret-input">Webhook secret</label>
          <input id="secret-input" type="password" autocomplete="current-password"
                 aria-describedby="secret-help secret-error" required>
        </div>
        <p id="secret-help" class="muted small">It is <code>REEL_MIND_WEBHOOK_SECRET</code> in your <code>.env</code> file.</p>
        <p id="secret-error" class="error small" role="alert"></p>
        <button type="submit" class="primary" id="unlock-btn">Open dashboard</button>
      </form>
    </div>
  </div>

  <div id="app-view" class="wrap" hidden>
    <header class="top">
      <h1>Reel Mind</h1>
      <button type="button" class="quiet small" id="lock-btn">Lock</button>
    </header>

    <main id="main" tabindex="-1">
      <div class="progress">
        <p id="summary" class="num">Loading your Reels...</p>
        <div class="bar" role="progressbar" aria-labelledby="summary" id="bar"
             aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><span id="bar-fill"></span></div>
        <div id="paused" class="notice" hidden>
          <p><strong>Downloads paused.</strong> <span id="paused-reason" class="muted"></span></p>
          <button type="button" id="resume-btn">Resume</button>
        </div>
      </div>

      <section aria-labelledby="search-heading">
        <h2 id="search-heading" class="section-head">Search</h2>
        <form id="search-form" class="search" role="search">
          <input id="search-input" type="search" placeholder="Search your Reels   ( / )"
                 aria-label="Search your Reels" autocomplete="off" required>
          <button type="submit" class="primary" id="search-btn">Search</button>
          <button type="button" id="ask-btn">Ask</button>
        </form>
        <div id="search-out" aria-live="polite"></div>
      </section>

      <section aria-labelledby="inbox-heading">
        <div class="section-head">
          <h2 id="inbox-heading">Inbox <span id="inbox-count" class="muted num"></span></h2>
          <div class="pager" id="pager" hidden>
            <button type="button" class="quiet" id="prev-btn" aria-label="Previous note">&larr; <kbd>K</kbd></button>
            <span id="position" class="muted small num"></span>
            <button type="button" class="quiet" id="next-btn" aria-label="Next note"><kbd>J</kbd> &rarr;</button>
          </div>
        </div>
        <div id="inbox"></div>
      </section>

      <section aria-labelledby="queue-heading">
        <details id="queue">
          <summary id="queue-heading">Queue and upkeep</summary>
          <div class="actions">
            <button type="button" id="refresh-btn">Refresh</button>
            <button type="button" id="retry-btn">Retry failed</button>
            <button type="button" class="danger" id="prune-btn">Delete trashed notes</button>
          </div>
          <div class="table-scroll">
            <table aria-label="Recently updated Reels">
              <thead>
                <tr>
                  <th scope="col">Reel</th>
                  <th scope="col">Status</th>
                  <th scope="col" class="col-source">Source</th>
                  <th scope="col" class="col-updated">Updated</th>
                </tr>
              </thead>
              <tbody id="recent"></tbody>
            </table>
          </div>
        </details>
      </section>

      <p id="toast" class="muted small" role="status" aria-live="polite"></p>
    </main>
  </div>

  <script nonce="__NONCE__">
    (() => {
      const KEY = "reel_mind_secret";
      let secret = sessionStorage.getItem(KEY) || "";
      let inbox = [];
      let index = 0;
      let coverUrl = "";
      const $ = (id) => document.getElementById(id);

      function el(tag, props = {}, children = []) {
        const node = document.createElement(tag);
        for (const [k, v] of Object.entries(props)) {
          if (v === null || v === undefined) continue;
          if (k === "text") node.textContent = v;
          else if (k === "className") node.className = v;
          else node.setAttribute(k, v);
        }
        for (const c of children) {
          if (c === null || c === undefined) continue;
          node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
        }
        return node;
      }

      function toast(msg) { $("toast").textContent = msg; }

      class AuthError extends Error {}

      async function api(path, options = {}) {
        const headers = new Headers(options.headers || {});
        headers.set("X-Webhook-Secret", secret);
        if (options.body) headers.set("Content-Type", "application/json");
        let resp;
        try {
          resp = await fetch(path, { ...options, headers });
        } catch {
          throw new Error("Reel Mind is not reachable. Is it still running?");
        }
        if (resp.status === 401) throw new AuthError("That secret did not match.");
        if (!resp.ok) {
          let detail = "";
          try { detail = (await resp.json()).detail || ""; } catch { /* not JSON */ }
          throw new Error(detail || `Request failed (${resp.status}).`);
        }
        return resp.json();
      }

      async function busy(btn, fn) {
        btn.disabled = true;
        btn.setAttribute("aria-busy", "true");
        try { return await fn(); }
        finally { btn.disabled = false; btn.removeAttribute("aria-busy"); }
      }

      function showUnlock(error = "") {
        $("app-view").hidden = true;
        $("unlock-view").hidden = false;
        $("secret-error").textContent = error;
        $("secret-input").setAttribute("aria-invalid", error ? "true" : "false");
        $("secret-input").focus();
      }

      function showApp() {
        $("unlock-view").hidden = true;
        $("app-view").hidden = false;
      }

      function lock(error = "") {
        secret = "";
        sessionStorage.removeItem(KEY);
        $("secret-input").value = "";
        showUnlock(error);
      }

      /* ---------- progress ---------- */
      function renderProgress(stats, auth) {
        const s = stats || {};
        const total = s.total || 0;
        const done = s.done || 0;
        const waiting = (s.pending || 0) + (s.retry_wait || 0) + (s.processing || 0);
        const failed = (s.failed || 0) + (s.dead_letter || 0);
        const skipped = s.skipped || 0;
        const parts = [`${done} of ${total} Reels are notes`];
        if (waiting) parts.push(`${waiting} waiting`);
        if (failed) parts.push(`${failed} failed`);
        if (skipped) parts.push(`${skipped} skipped`);
        $("summary").textContent = total ? parts.join(" · ") : "No Reels yet. Share one to Reel Mind to start.";
        const finished = done + skipped;
        const pct = total ? Math.round((finished / total) * 100) : 0;
        $("bar").setAttribute("aria-valuenow", String(pct));
        $("bar-fill").style.inlineSize = `${pct}%`;
        const paused = auth && auth.paused;
        $("paused").hidden = !paused;
        $("paused-reason").textContent = paused
          ? (auth.reason || "Instagram needs a login.") + " Add cookies, then resume."
          : "";
      }

      /* ---------- inbox ---------- */
      function triageButton(label, key, status, cls = "") {
        const btn = el("button", { type: "button", className: cls }, [label, " ", el("kbd", { text: key })]);
        btn.addEventListener("click", () => triage(status));
        return btn;
      }

      function renderInbox() {
        const box = $("inbox");
        box.replaceChildren();
        $("inbox-count").textContent = inbox.length ? String(inbox.length) : "";
        $("pager").hidden = inbox.length < 2;
        if (coverUrl) { URL.revokeObjectURL(coverUrl); coverUrl = ""; }

        if (!inbox.length) {
          box.appendChild(el("p", { className: "empty", text: "Inbox is clear. New notes land here as Reels finish." }));
          return;
        }
        index = (index + inbox.length) % inbox.length;
        const item = inbox[index];
        $("position").textContent = `${index + 1} / ${inbox.length}`;

        const card = el("article", { className: item.has_cover ? "card with-cover" : "card", "aria-labelledby": "card-title" });
        if (item.has_cover) {
          const img = el("img", { className: "cover", alt: "", width: "120", height: "213" });
          fetch(`/api/dashboard/assets/${encodeURIComponent(item.shortcode)}`, { headers: { "X-Webhook-Secret": secret } })
            .then((r) => (r.ok ? r.blob() : null))
            .then((b) => { if (b) { coverUrl = URL.createObjectURL(b); img.src = coverUrl; } })
            .catch(() => { img.remove(); card.classList.remove("with-cover"); });
          card.appendChild(img);
        }
        const meta = [item.creator, item.category, `quality ${item.quality_score}/5`].filter(Boolean).join(" · ");
        const body = el("div", { className: "card-body" }, [
          el("h3", { id: "card-title", text: item.title }),
          el("p", { className: "meta muted small", text: meta }),
          el("p", { className: "takeaway", text: item.core_takeaway || "No takeaway was written for this Reel." }),
          item.url ? el("a", { href: item.url, target: "_blank", rel: "noopener noreferrer", className: "small", text: "Watch the Reel" }) : null,
        ]);
        card.appendChild(body);

        const actions = el("div", { className: "actions", role: "group", "aria-label": "Sort this note" }, [
          triageButton("Do it", "1", "actionable", "primary"),
          triageButton("Keep", "2", "reference"),
          triageButton("Archive", "3", "archived"),
          triageButton("Trash", "X", "trash", "danger"),
        ]);
        box.append(card, actions);
      }

      async function triage(status) {
        const item = inbox[index];
        if (!item) return;
        try {
          await api(`/api/dashboard/triage/${encodeURIComponent(item.shortcode)}`, {
            method: "POST", body: JSON.stringify({ status }),
          });
          inbox.splice(index, 1);
          const label = { actionable: "Do it", reference: "Keep", archived: "Archive", trash: "Trash" }[status];
          toast(`Moved "${item.title}" to ${label}.`);
          renderInbox();
        } catch (err) { handle(err); }
      }

      /* ---------- queue ---------- */
      function renderRecent(rows) {
        const tbody = $("recent");
        tbody.replaceChildren();
        for (const r of rows || []) {
          const st = r.ingest_status || "";
          tbody.appendChild(el("tr", {}, [
            el("td", {}, [r.url ? el("a", { href: r.url, target: "_blank", rel: "noopener noreferrer", text: r.shortcode }) : r.shortcode]),
            el("td", { className: `status-${st}`, text: (r.error_code ? `${st} (${r.error_code})` : st).replace(/_/g, " ") }),
            el("td", { className: "col-source muted", text: r.source || "" }),
            el("td", { className: "col-updated muted num", text: (r.updated_at || "").replace("T", " ").slice(0, 16) }),
          ]));
        }
      }

      /* ---------- load ---------- */
      function handle(err) {
        if (err instanceof AuthError) lock(err.message);
        else toast(err.message);
      }

      async function load() {
        try {
          const data = await api("/api/dashboard/overview");
          showApp();
          renderProgress(data.stats, data.auth);
          renderRecent(data.recent);
          inbox = data.inbox || [];
          index = 0;
          renderInbox();
          return true;
        } catch (err) {
          if (err instanceof AuthError) lock(err.message);
          else { showApp(); $("summary").textContent = err.message; }
          return false;
        }
      }

      $("secret-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const value = $("secret-input").value.trim();
        if (!value) { showUnlock("Enter the secret first."); return; }
        secret = value;
        await busy($("unlock-btn"), async () => {
          if (await load()) sessionStorage.setItem(KEY, secret);
        });
      });

      $("lock-btn").addEventListener("click", () => lock());
      $("prev-btn").addEventListener("click", () => { index -= 1; renderInbox(); });
      $("next-btn").addEventListener("click", () => { index += 1; renderInbox(); });

      $("refresh-btn").addEventListener("click", (e) => busy(e.currentTarget, async () => {
        if (await load()) toast("Up to date.");
      }));
      $("retry-btn").addEventListener("click", (e) => busy(e.currentTarget, async () => {
        try {
          const res = await api("/api/dashboard/retry-failed", { method: "POST" });
          toast(res.reset ? `Queued ${res.reset} failed Reels again.` : "Nothing has failed.");
          await load();
        } catch (err) { handle(err); }
      }));
      $("prune-btn").addEventListener("click", (e) => {
        if (!confirm("Delete every note you moved to Trash, and its thumbnail? This cannot be undone.")) return;
        busy(e.currentTarget, async () => {
          try {
            const res = await api("/api/dashboard/prune", { method: "POST" });
            toast(`Deleted ${res.deleted_notes} notes and ${res.deleted_assets} thumbnails.`);
            await load();
          } catch (err) { handle(err); }
        });
      });
      $("resume-btn").addEventListener("click", (e) => busy(e.currentTarget, async () => {
        try {
          await api("/auth/resume", { method: "POST" });
          toast("Downloads resumed.");
          await load();
        } catch (err) { handle(err); }
      }));

      /* ---------- search & ask ---------- */
      async function runQuery(kind) {
        const input = $("search-input");
        const q = input.value.trim();
        const out = $("search-out");
        if (!q) { input.focus(); return; }
        const btn = kind === "ask" ? $("ask-btn") : $("search-btn");
        out.replaceChildren(el("p", { className: "muted small", text: kind === "ask" ? "Writing an answer from your notes..." : "Searching..." }));
        await busy(btn, async () => {
          try {
            if (kind === "ask") {
              const data = await api(`/ask?q=${encodeURIComponent(q)}`);
              const sources = el("ul", { className: "results" }, (data.sources || []).map((s) =>
                el("li", {}, [s.url ? el("a", { href: s.url, target: "_blank", rel: "noopener noreferrer", text: s.title }) : s.title])));
              out.replaceChildren(el("p", { className: "answer", text: data.answer }), sources);
              return;
            }
            const data = await api(`/search?q=${encodeURIComponent(q)}&mode=hybrid`);
            if (!data.results.length) {
              out.replaceChildren(el("p", { className: "muted small", text: `Nothing matches "${q}". Try fewer or broader words.` }));
              return;
            }
            out.replaceChildren(el("ul", { className: "results" }, data.results.map((h) =>
              el("li", {}, [
                h.url ? el("a", { href: h.url, target: "_blank", rel: "noopener noreferrer", text: h.title }) : el("strong", { text: h.title }),
                h.core_takeaway ? el("p", { className: "muted small", text: h.core_takeaway }) : null,
              ]))));
          } catch (err) {
            if (err instanceof AuthError) lock(err.message);
            else out.replaceChildren(el("p", { className: "error small", text: err.message }));
          }
        });
      }
      $("search-form").addEventListener("submit", (e) => { e.preventDefault(); runQuery("search"); });
      $("ask-btn").addEventListener("click", () => runQuery("ask"));

      /* ---------- keys ---------- */
      document.addEventListener("keydown", (e) => {
        if (e.metaKey || e.ctrlKey || e.altKey || $("app-view").hidden) return;
        const tag = (e.target && e.target.tagName) || "";
        if (["INPUT", "TEXTAREA", "SELECT"].includes(tag)) {
          if (e.key === "Escape") e.target.blur();
          return;
        }
        const k = e.key.toLowerCase();
        if (k === "/") { e.preventDefault(); $("search-input").focus(); return; }
        if (!inbox.length) return;
        const map = { "1": "actionable", "2": "reference", "3": "archived", x: "trash" };
        if (map[k]) triage(map[k]);
        else if (k === "j") { index += 1; renderInbox(); }
        else if (k === "k") { index -= 1; renderInbox(); }
      });

      if (secret) load(); else showUnlock();
    })();
  </script>
</body>
</html>
"""


def render_dashboard_html() -> tuple[str, str]:
    """Return (html_body, per_request_nonce) for CSP enforcement."""
    nonce = base64.b64encode(os.urandom(16)).decode("ascii")
    return DASHBOARD_HTML.replace("__NONCE__", nonce), nonce
