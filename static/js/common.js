/* Classroom Assistant — shared frontend helpers (Lecturer Dashboard & Student View). */
"use strict";

const EMAIL_PATTERN = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

/** Error raised by api(): `status` is 0 and `network` is true when the request never reached the server. */
class ApiError extends Error {
  constructor(message, status = 0, network = false) {
    super(message);
    this.status = status;
    this.network = network;
  }
}

/**
 * Small fetch wrapper returning parsed JSON (or the raw Response for binary data).
 * Options: { method, json, form, raw }
 */
async function api(path, { method = "GET", json, form, raw = false } = {}) {
  const init = { method, headers: {} };
  if (json !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(json);
  } else if (form !== undefined) {
    init.body = form; // browser sets the multipart boundary
  }

  let response;
  try {
    response = await fetch(path, init);
  } catch (err) {
    throw new ApiError("No connection to the server. Check your internet connection.", 0, true);
  }

  if (!response.ok) {
    let message = `Request failed (HTTP ${response.status}).`;
    try {
      const body = await response.json();
      if (body && typeof body.detail === "string") message = body.detail;
    } catch (_) { /* non-JSON error body */ }
    throw new ApiError(message, response.status, false);
  }
  if (raw) return response;
  if (response.status === 204) return null;
  return response.json();
}

/** Escape text for safe insertion into innerHTML. */
function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function inlineMarkdown(text) {
  return escapeHtml(text)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`]+)`/g, "<code>$1</code>");
}

/** Minimal, XSS-safe Markdown renderer for LLM summaries (headings, bullet/numbered lists, bold, code). */
function renderMarkdown(markdown) {
  const lines = String(markdown || "").replace(/\r\n/g, "\n").split("\n");
  const html = [];
  let list = null; // "ul" | "ol"
  const closeList = () => {
    if (list) { html.push(`</${list}>`); list = null; }
  };
  for (const rawLine of lines) {
    const line = rawLine.trim();
    let match;
    if (!line) { closeList(); continue; }
    if ((match = line.match(/^#{1,2}\s+(.*)$/))) { closeList(); html.push(`<h3>${inlineMarkdown(match[1])}</h3>`); continue; }
    if ((match = line.match(/^#{3,6}\s+(.*)$/))) { closeList(); html.push(`<h4>${inlineMarkdown(match[1])}</h4>`); continue; }
    if ((match = line.match(/^[-*•]\s+(.*)$/))) {
      if (list !== "ul") { closeList(); html.push("<ul>"); list = "ul"; }
      html.push(`<li>${inlineMarkdown(match[1])}</li>`);
      continue;
    }
    if ((match = line.match(/^\d+[.)]\s+(.*)$/))) {
      if (list !== "ol") { closeList(); html.push("<ol>"); list = "ol"; }
      html.push(`<li>${inlineMarkdown(match[1])}</li>`);
      continue;
    }
    closeList();
    html.push(`<p>${inlineMarkdown(line)}</p>`);
  }
  closeList();
  return html.join("");
}

/** Render a banner into `el`. type: info | success | warning | error */
function showBanner(el, type, message, title) {
  if (!el) return;
  const icons = { info: "i", success: "✓", warning: "!", error: "✕" };
  el.className = `banner ${type}`;
  el.innerHTML =
    `<span class="icon" aria-hidden="true">${icons[type] || "i"}</span>` +
    `<div>${title ? `<strong>${escapeHtml(title)}</strong>` : ""}${escapeHtml(message)}</div>`;
  el.setAttribute("role", type === "error" ? "alert" : "status");
  el.hidden = false;
}

function hideBanner(el) {
  if (el) el.hidden = true;
}

/** Transient notification at the bottom of the screen. */
function toast(message, type = "info", timeout = 3500) {
  let stack = document.querySelector(".toast-stack");
  if (!stack) {
    stack = document.createElement("div");
    stack.className = "toast-stack";
    stack.setAttribute("aria-live", "polite");
    document.body.appendChild(stack);
  }
  const item = document.createElement("div");
  showBanner(item, type, message);
  stack.appendChild(item);
  setTimeout(() => item.remove(), timeout);
}

/** Toggle a button's loading state, preserving its original label. */
function setLoading(button, loading, label) {
  if (!button) return;
  if (loading) {
    button.dataset.label = button.dataset.label || button.innerHTML;
    button.disabled = true;
    button.innerHTML = `<span class="spinner" aria-hidden="true"></span>${escapeHtml(label || "Working…")}`;
  } else {
    button.disabled = false;
    if (button.dataset.label) button.innerHTML = button.dataset.label;
    delete button.dataset.label;
  }
}

function formatTime(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function formatDateTime(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString([], { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

/** Simple tab controller: buttons [data-tab] toggle panels #tab-<name>. */
function initTabs(onChange) {
  const tabs = Array.from(document.querySelectorAll(".tab[data-tab]"));
  const activate = (name, updateHash = true) => {
    tabs.forEach((tab) => {
      const active = tab.dataset.tab === name;
      tab.setAttribute("aria-selected", String(active));
      const panel = document.getElementById(`tab-${tab.dataset.tab}`);
      if (panel) panel.hidden = !active;
    });
    if (updateHash) history.replaceState(null, "", `${location.pathname}${location.search}#${name}`);
    if (onChange) onChange(name);
  };
  tabs.forEach((tab) => tab.addEventListener("click", () => activate(tab.dataset.tab)));
  const initial = location.hash.slice(1);
  activate(tabs.some((t) => t.dataset.tab === initial) ? initial : tabs[0].dataset.tab, false);
  return activate;
}

/* ------------------------------------------------ Assignment review UI */

function reviewList(items, emptyText) {
  if (!items || !items.length) return `<p class="muted small">${escapeHtml(emptyText)}</p>`;
  return `<ul>${items.map((item) => `<li>${inlineMarkdown(item)}</li>`).join("")}</ul>`;
}

/** Render the structured review report (REQ-24) returned by POST /api/ai/review-assignment. */
function renderReview(container, data) {
  const review = data.review || {};
  const score = Math.max(0, Math.min(100, Number(review.quality_score) || 0));
  const comparison = data.is_first_submission
    ? `<div class="banner warning"><span class="icon">!</span><div>${escapeHtml(data.note)}</div></div>`
    : `<div class="banner info"><span class="icon">i</span><div>${escapeHtml(data.note)}</div></div>`;

  container.innerHTML = `
    <div class="result">
      ${comparison}
      <div class="row">
        <div class="grow">
          <div class="muted small">Repository</div>
          <a class="break" href="${escapeHtml(data.repo_url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(data.repo_url)}</a>
        </div>
        <div class="grow">
          <div class="muted small">Quality score</div>
          <div class="score"><span class="value">${score}</span><span class="muted">/100</span>
            <div class="progress"><span style="width:${score}%"></span></div></div>
        </div>
      </div>
      <div>
        <h3>Overall summary</h3>
        <p>${inlineMarkdown(review.overall_summary || "")}</p>
      </div>
      <div class="review-grid">
        <section class="review-section strengths">
          <h3>✓ Strengths</h3>
          ${reviewList(review.strengths, "No notable strengths were identified.")}
        </section>
        <section class="review-section weaknesses">
          <h3>! Weaknesses</h3>
          ${reviewList(review.weaknesses, "No weaknesses were identified.")}
        </section>
        <section class="review-section relative">
          <h3>⇄ Gaps compared to peer submissions</h3>
          ${reviewList(
            review.relative_weaknesses,
            data.is_first_submission
              ? "No prior submissions exist for comparison yet."
              : "No relative gaps compared to peer submissions."
          )}
        </section>
        <section class="review-section recommendations">
          <h3>→ Recommendations before submission</h3>
          ${reviewList(review.recommendations, "No recommendations.")}
        </section>
      </div>
      <details>
        <summary>${(data.files_analyzed || []).length} file(s) analyzed · compared against ${Number(data.compared_against) || 0} submission(s)</summary>
        <ul>${(data.files_analyzed || []).map((f) => `<li>${escapeHtml(f)}</li>`).join("")}</ul>
      </details>
    </div>`;
  container.hidden = false;
}

/** Wire an assignment review form (shared by both views). */
function initReviewForm({ form, input, button, banner, result }) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    hideBanner(banner);
    const repoUrl = input.value.trim();
    if (!/^(https?:\/\/)?(www\.)?github\.com\/[^/\s]+\/[^/\s]+/i.test(repoUrl)) {
      input.setAttribute("aria-invalid", "true");
      showBanner(banner, "error", "Please enter a GitHub repository URL like https://github.com/owner/repository.");
      input.focus();
      return;
    }
    input.removeAttribute("aria-invalid");
    result.hidden = true;
    setLoading(button, true, "Analyzing repository…");
    showBanner(banner, "info", "Fetching repository files and comparing against previous submissions. This can take up to a minute.");
    try {
      const data = await api("/api/ai/review-assignment", { method: "POST", json: { repo_url: repoUrl } });
      hideBanner(banner);
      renderReview(result, data);
    } catch (err) {
      showBanner(banner, "error", err.message, "Review failed");
    } finally {
      setLoading(button, false);
    }
  });
}
