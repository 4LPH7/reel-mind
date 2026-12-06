"""Zero-build local web dashboard for keyboard triage, queue monitor, and QA."""

from __future__ import annotations

import base64
import os

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Triage &amp; Queue | Reel Mind</title>
  <style nonce="__NONCE__">
    :root {
      color-scheme: light dark;
      --bg: #0f1115;
      --surface: #171a21;
      --border: #2a303c;
      --text: #eef2f7;
      --muted: #9aa4b2;
      --accent: #60a5fa;
      --good: #34d399;
      --warn: #fbbf24;
      --bad: #f87171;
    }
    @media (prefers-color-scheme: light) {
      :root {
        --bg: #f6f7f9;
        --surface: #ffffff;
        --border: #d9dee7;
        --text: #111827;
        --muted: #4b5563;
        --accent: #1d4ed8;
        --good: #047857;
        --warn: #b45309;
        --bad: #b91c1c;
      }
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    .visually-hidden:where(:not(:focus-within, :active)) {
      position: absolute !important;
      clip-path: inset(50%) !important;
      overflow: hidden !important;
      width: 1px !important;
      height: 1px !important;
      margin: -1px !important;
      padding: 0 !important;
      border: 0 !important;
      white-space: nowrap !important;
    }
    .skip-link:focus {
      position: fixed;
      top: 0.75rem;
      left: 0.75rem;
      padding: 0.5rem 0.9rem;
      background: var(--accent);
      color: #fff;
      z-index: 100;
      border-radius: 6px;
    }
    :where(a:any-link, button, input, select):focus-visible {
      outline: 3px solid var(--accent);
      outline-offset: 3px;
    }
    header, main {
      max-width: 1080px;
      margin: 0 auto;
      padding: 1rem 1.25rem;
    }
    header {
      display: flex;
      flex-wrap: wrap;
      gap: 1rem;
      align-items: center;
      justify-content: space-between;
      border-bottom: 1px solid var(--border);
    }
    nav ul {
      list-style: none;
      display: flex;
      gap: 0.75rem;
      margin: 0;
      padding: 0;
    }
    nav a { color: var(--accent); text-decoration: none; font-weight: 600; }
    .panel {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 1rem 1.25rem;
      margin-block-start: 1.25rem;
    }
    .stats-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
      gap: 0.75rem;
      margin-block: 0.75rem;
    }
    .stat-card {
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.65rem 0.8rem;
    }
    .stat-label { font-size: 0.8rem; color: var(--muted); }
    .stat-value { font-size: 1.35rem; font-weight: 700; }
    .row { display: flex; flex-wrap: wrap; gap: 0.75rem; align-items: center; }
    .row-between { justify-content: space-between; }
    .mt-sm { margin-block-start: 0.75rem; }
    button {
      min-block-size: 40px;
      padding: 0.45rem 0.9rem;
      border-radius: 7px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      font-weight: 600;
      cursor: pointer;
    }
    button.primary { background: var(--accent); color: #fff; border-color: transparent; }
    button.danger { border-color: var(--bad); color: var(--bad); }
    input[type="text"], input[type="password"] {
      min-block-size: 40px;
      padding: 0.45rem 0.75rem;
      border-radius: 7px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--text);
      min-inline-size: 240px;
    }
    .triage-deck {
      display: grid;
      grid-template-columns: minmax(0, 1fr);
      gap: 1rem;
    }
    @media (min-width: 720px) {
      .triage-deck.with-cover {
        grid-template-columns: 220px minmax(0, 1fr);
      }
    }
    .cover-img {
      width: 100%;
      max-height: 320px;
      object-fit: cover;
      border-radius: 8px;
      border: 1px solid var(--border);
    }
    table { width: 100%; border-collapse: collapse; margin-block-start: 0.75rem; }
    th, td {
      text-align: left;
      padding: 0.5rem 0.6rem;
      border-bottom: 1px solid var(--border);
      font-size: 0.9rem;
    }
    .muted { color: var(--muted); font-size: 0.9rem; }
    .badge {
      display: inline-block;
      padding: 0.15rem 0.5rem;
      border-radius: 999px;
      border: 1px solid var(--border);
      font-size: 0.8rem;
    }
    #live-status { margin-block-start: 0.5rem; min-block-size: 1.4rem; }
  </style>
</head>
<body>
  <a href="#main-content" class="skip-link visually-hidden">Skip to main content</a>
  <header>
    <div>
      <strong>Reel Mind</strong>
      <span class="muted">Local Knowledge &amp; Triage</span>
    </div>
    <nav aria-label="Primary">
      <ul>
        <li><a href="#triage-section">Triage Deck</a></li>
        <li><a href="#queue-section">Queue</a></li>
        <li><a href="#ask-section">Search &amp; Ask</a></li>
      </ul>
    </nav>
  </header>

  <main id="main-content" tabindex="-1">
    <h1>Reel Mind Dashboard</h1>

    <section class="panel" aria-labelledby="auth-heading">
      <h2 id="auth-heading">Session Unlock</h2>
      <form id="secret-form" class="row">
        <label for="secret-input">Webhook Secret</label>
        <input id="secret-input" type="password" autocomplete="current-password" required>
        <button type="submit" class="primary">Unlock Dashboard</button>
      </form>
      <p id="live-status" class="muted" role="status" aria-live="polite"></p>
    </section>

    <section id="triage-section" class="panel" aria-labelledby="triage-heading">
      <div class="row row-between">
        <h2 id="triage-heading">Keyboard Triage Deck (<span id="inbox-count">0</span>)</h2>
        <span class="muted">Keys: 1 Actionable · 2 Reference · 3 Archive · X Trash · J/K Nav</span>
      </div>
      <div id="triage-container" class="triage-deck">
        <p class="muted">Unlock with your webhook secret to load inbox items.</p>
      </div>
    </section>

    <section id="queue-section" class="panel" aria-labelledby="queue-heading">
      <div class="row row-between">
        <h2 id="queue-heading">Queue Monitor</h2>
        <div class="row">
          <button id="refresh-btn" type="button">Refresh</button>
          <button id="retry-btn" type="button">Retry Failed</button>
          <button id="resume-auth-btn" type="button">Resume Auth</button>
          <button id="prune-btn" type="button" class="danger">Prune Trash</button>
        </div>
      </div>
      <div id="stats-grid" class="stats-grid"></div>
      <table>
        <caption>Recent queue items</caption>
        <thead>
          <tr>
            <th scope="col">Shortcode</th>
            <th scope="col">Status</th>
            <th scope="col">Source</th>
            <th scope="col">Error</th>
            <th scope="col">Updated</th>
          </tr>
        </thead>
        <tbody id="recent-tbody"></tbody>
      </table>
    </section>

    <section id="ask-section" class="panel" aria-labelledby="ask-heading">
      <h2 id="ask-heading">Hybrid Search &amp; Ask</h2>
      <form id="ask-form" class="row">
        <label for="ask-input">Query</label>
        <input id="ask-input" type="text" placeholder="e.g. Docker reverse proxy" required>
        <button type="submit" class="primary">Search</button>
        <button id="ask-qa-btn" type="button">Synthesize Answer (Ask)</button>
      </form>
      <div id="ask-results" class="mt-sm"></div>
    </section>
  </main>

  <script nonce="__NONCE__">
    (() => {
      const storageKey = "reel_mind_secret";
      let secret = sessionStorage.getItem(storageKey) || "";
      let inbox = [];
      let index = 0;
      let activeCoverUrl = "";

      const statusEl = document.getElementById("live-status");
      const secretInput = document.getElementById("secret-input");
      if (secret) secretInput.value = secret;

      function announce(msg) {
        statusEl.textContent = msg;
      }

      async function apiFetch(path, options = {}) {
        const headers = new Headers(options.headers || {});
        headers.set("X-Webhook-Secret", secret);
        if (options.body && !headers.has("Content-Type")) {
          headers.set("Content-Type", "application/json");
        }
        const resp = await fetch(path, { ...options, headers });
        if (!resp.ok) {
          const text = await resp.text();
          throw new Error(`HTTP ${resp.status}: ${text}`);
        }
        return resp.json();
      }

      function el(tag, props = {}, children = []) {
        const node = document.createElement(tag);
        for (const [k, v] of Object.entries(props)) {
          if (k === "text") node.textContent = v;
          else if (k === "className") node.className = v;
          else node.setAttribute(k, v);
        }
        for (const child of children) {
          if (typeof child === "string") node.appendChild(document.createTextNode(child));
          else if (child) node.appendChild(child);
        }
        return node;
      }

      function renderTriage() {
        const container = document.getElementById("triage-container");
        const countEl = document.getElementById("inbox-count");
        countEl.textContent = String(inbox.length);
        container.replaceChildren();
        container.classList.remove("with-cover");

        if (inbox.length === 0) {
          container.appendChild(el("p", { className: "muted", text: "Inbox is empty." }));
          return;
        }
        if (index >= inbox.length) index = 0;
        if (index < 0) index = inbox.length - 1;
        const item = inbox[index];

        if (activeCoverUrl) {
          URL.revokeObjectURL(activeCoverUrl);
          activeCoverUrl = "";
        }
        if (item.has_cover) {
          container.classList.add("with-cover");
          const img = el("img", {
            className: "cover-img",
            alt: `Thumbnail for ${item.title}`,
          });
          fetch(`/api/dashboard/assets/${encodeURIComponent(item.shortcode)}`, {
            headers: { "X-Webhook-Secret": secret },
          })
            .then((r) => (r.ok ? r.blob() : null))
            .then((blob) => {
              if (blob) {
                activeCoverUrl = URL.createObjectURL(blob);
                img.src = activeCoverUrl;
              }
            })
            .catch(() => {});
          container.appendChild(img);
        }

        const actions = el("div", { className: "row mt-sm" }, [
          makeTriageBtn("1: Actionable", "actionable", item.shortcode, "primary"),
          makeTriageBtn("2: Reference", "reference", item.shortcode, ""),
          makeTriageBtn("3: Archive", "archived", item.shortcode, ""),
          makeTriageBtn("X: Trash", "trash", item.shortcode, "danger"),
          makeNavBtn("Prev (K)", -1),
          makeNavBtn("Next (J)", 1),
        ]);

        const metaRow = el("div", { className: "row" }, [
          el("span", { className: "badge", text: item.category }),
          el("span", { className: "badge", text: `Quality ${item.quality_score}/5` }),
          item.creator ? el("span", { className: "muted", text: item.creator }) : null,
          el("span", { className: "muted", text: `${index + 1} of ${inbox.length}` }),
        ]);

        const link = item.url
          ? el("a", {
              href: item.url,
              target: "_blank",
              rel: "noopener noreferrer",
              text: "Open Source",
            })
          : null;

        const details = el("div", {}, [
          el("h3", { text: item.title }),
          metaRow,
          el("p", { text: item.core_takeaway || "No takeaway." }),
          link,
          actions,
        ]);
        container.appendChild(details);
      }

      function makeNavBtn(label, delta) {
        const btn = el("button", { type: "button", text: label });
        btn.addEventListener("click", () => {
          index += delta;
          renderTriage();
        });
        return btn;
      }

      function makeTriageBtn(label, statusVal, shortcode, cls) {
        const btn = el("button", { type: "button", className: cls, text: label });
        btn.addEventListener("click", () => triageCurrent(shortcode, statusVal));
        return btn;
      }

      async function triageCurrent(shortcode, newStatus) {
        try {
          await apiFetch(`/api/dashboard/triage/${encodeURIComponent(shortcode)}`, {
            method: "POST",
            body: JSON.stringify({ status: newStatus }),
          });
          inbox = inbox.filter((it) => it.shortcode !== shortcode);
          announce(`Marked ${shortcode} as ${newStatus}.`);
          renderTriage();
        } catch (err) {
          announce(`Triage error: ${err.message}`);
        }
      }

      function renderOverview(data) {
        const grid = document.getElementById("stats-grid");
        grid.replaceChildren();
        for (const [key, val] of Object.entries(data.stats || {})) {
          grid.appendChild(
            el("div", { className: "stat-card" }, [
              el("div", { className: "stat-label", text: key }),
              el("div", { className: "stat-value", text: String(val) }),
            ])
          );
        }
        const tbody = document.getElementById("recent-tbody");
        tbody.replaceChildren();
        for (const row of data.recent || []) {
          tbody.appendChild(
            el("tr", {}, [
              el("td", { text: row.shortcode }),
              el("td", { text: row.ingest_status }),
              el("td", { text: row.source }),
              el("td", { text: row.error_code || "-" }),
              el("td", { text: row.updated_at }),
            ])
          );
        }
        inbox = data.inbox || [];
        index = 0;
        renderTriage();
      }

      async function loadAll() {
        if (!secret) return;
        try {
          const data = await apiFetch("/api/dashboard/overview");
          renderOverview(data);
          announce("Dashboard refreshed.");
        } catch (err) {
          announce(`Failed to load dashboard: ${err.message}`);
        }
      }

      document.getElementById("secret-form").addEventListener("submit", (e) => {
        e.preventDefault();
        secret = secretInput.value.trim();
        sessionStorage.setItem(storageKey, secret);
        loadAll();
      });

      document.getElementById("refresh-btn").addEventListener("click", loadAll);
      document.getElementById("retry-btn").addEventListener("click", async () => {
        try {
          const res = await apiFetch("/api/dashboard/retry-failed", { method: "POST" });
          announce(`Reset ${res.reset} items to pending.`);
          await loadAll();
        } catch (err) {
          announce(err.message);
        }
      });

      document.getElementById("resume-auth-btn").addEventListener("click", async () => {
        try {
          await apiFetch("/auth/resume", { method: "POST" });
          announce("Auth paused cleared.");
          await loadAll();
        } catch (err) {
          announce(err.message);
        }
      });

      document.getElementById("prune-btn").addEventListener("click", async () => {
        try {
          const res = await apiFetch("/api/dashboard/prune", { method: "POST" });
          announce(`Pruned ${res.deleted_notes} notes and ${res.deleted_assets} thumbnails.`);
          await loadAll();
        } catch (err) {
          announce(err.message);
        }
      });

      document.getElementById("ask-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const q = document.getElementById("ask-input").value.trim();
        if (!q) return;
        const container = document.getElementById("ask-results");
        container.replaceChildren(el("p", { className: "muted", text: "Searching..." }));
        try {
          const data = await apiFetch(`/search?q=${encodeURIComponent(q)}&mode=hybrid`);
          container.replaceChildren();
          if (!data.results.length) {
            container.appendChild(el("p", { className: "muted", text: "No matches." }));
            return;
          }
          const ul = el("ul");
          for (const hit of data.results) {
            ul.appendChild(
              el("li", {}, [
                el("strong", { text: `[${hit.shortcode}] ${hit.title}` }),
                el("span", { text: ` — ${hit.core_takeaway}` }),
              ])
            );
          }
          container.appendChild(ul);
        } catch (err) {
          container.replaceChildren(el("p", { className: "muted", text: err.message }));
        }
      });

      document.getElementById("ask-qa-btn").addEventListener("click", async () => {
        const q = document.getElementById("ask-input").value.trim();
        if (!q) return;
        const container = document.getElementById("ask-results");
        container.replaceChildren(el("p", { className: "muted", text: "Synthesizing..." }));
        try {
          const data = await apiFetch(`/ask?q=${encodeURIComponent(q)}`);
          const list = el("ul");
          for (const s of data.sources || []) {
            list.appendChild(el("li", { text: `[${s.shortcode}] ${s.title}` }));
          }
          container.replaceChildren(
            el("p", { text: data.answer }),
            list
          );
        } catch (err) {
          container.replaceChildren(el("p", { className: "muted", text: err.message }));
        }
      });

      document.addEventListener("keydown", (e) => {
        const tag = (e.target && e.target.tagName) || "";
        if (["INPUT", "TEXTAREA", "SELECT"].includes(tag) || e.metaKey || e.ctrlKey || e.altKey) {
          return;
        }
        if (!inbox.length) return;
        const current = inbox[index];
        if (!current) return;
        const k = e.key.toLowerCase();
        if (k === "1") triageCurrent(current.shortcode, "actionable");
        else if (k === "2") triageCurrent(current.shortcode, "reference");
        else if (k === "3") triageCurrent(current.shortcode, "archived");
        else if (k === "x") triageCurrent(current.shortcode, "trash");
        else if (k === "j") { index += 1; renderTriage(); }
        else if (k === "k") { index -= 1; renderTriage(); }
      });

      if (secret) loadAll();
    })();
  </script>
</body>
</html>
"""


def render_dashboard_html() -> tuple[str, str]:
    """Return (html_body, per_request_nonce) for CSP enforcement."""
    nonce = base64.b64encode(os.urandom(16)).decode("ascii")
    return DASHBOARD_HTML.replace("__NONCE__", nonce), nonce
