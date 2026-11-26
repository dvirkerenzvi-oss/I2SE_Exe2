/* Classroom Assistant — Lecturer Dashboard (UC-01, UC-03, UC-04, UC-05, UC-06, UC-07). */
"use strict";

const $ = (id) => document.getElementById(id);

const POLL_REFRESH_MS = 1000; // NFR-01: results visible < 2 s after a vote
const FEEDBACK_REFRESH_MS = 2000;
const ATTENDANCE_REFRESH_MS = 2000;

const state = {
  sessions: [],
  session: null, // session currently displayed
  records: [],
  qr: { token: null, expiresAt: 0, ttl: 60 },
  qrFetching: false,
  pollsSignature: "",
  feedbackSignature: "",
  feedbackLastId: 0,
  feedbackCount: 0,
  feedbackSeen: 0,
  activeTab: "attendance",
  summaryText: "",
};

const baseUrlParam = () => `base_url=${encodeURIComponent(location.origin)}`;
const openSession = () => state.sessions.find((s) => s.status === "OPEN") || null;

/* =============================================================== ATTENDANCE */

async function loadSessions() {
  state.sessions = await api("/api/attendance/sessions");
  const select = $("session-select");
  select.innerHTML = state.sessions.length
    ? state.sessions
        .map((s) => `<option value="${s.id}">#${s.id} · ${s.status === "OPEN" ? "Open" : "Closed"} · ${escapeHtml(formatDateTime(s.created_at))}</option>`)
        .join("")
    : `<option value="">No sessions</option>`;
  select.disabled = !state.sessions.length;
  if (state.session) select.value = String(state.session.id);
}

async function loadSession(sessionId) {
  const data = await api(`/api/attendance/${sessionId}`);
  state.session = data.session;
  state.records = data.records;
  renderAttendance();
}

function renderAttendance() {
  const session = state.session;
  const active = openSession();
  const isOpen = !!session && session.status === "OPEN";
  const isClosed = !!session && session.status === "CLOSED";

  const badge = $("session-badge");
  badge.textContent = !session ? "No session" : isOpen ? "Open — accepting check-ins" : "Closed";
  badge.className = `badge ${isOpen ? "open live" : isClosed ? "closed" : ""}`;

  $("btn-start").hidden = !!active; // REQ-01: no concurrent sessions
  $("btn-stop").hidden = !isOpen;
  $("btn-reopen").hidden = !isClosed;
  $("btn-reopen").disabled = !!active; // REQ-07: only when no other session is active
  $("btn-reopen").title = active ? `Session #${active.id} is currently active` : "";

  $("qr-panel").hidden = !isOpen;
  $("verify-card").hidden = !isClosed;
  $("manual-form").hidden = !isClosed; // REQ-10: manual editing after closing
  $("stat-registered").textContent = state.records.length;
  $("stat-session").textContent = session ? `#${session.id}` : "—";

  const exportLink = $("export-link");
  if (session) {
    exportLink.href = `/api/attendance/${session.id}/export`;
    exportLink.removeAttribute("aria-disabled");
  } else {
    exportLink.href = "#";
    exportLink.setAttribute("aria-disabled", "true");
  }
  if (!isOpen) stopQrCountdown();
  renderRecords();
}

function renderRecords() {
  const body = $("records-body");
  const editable = state.session && state.session.status === "CLOSED";
  if (!state.session) {
    body.innerHTML = `<tr><td colspan="5" class="empty">No session yet. Start an attendance session to begin.</td></tr>`;
    return;
  }
  if (!state.records.length) {
    body.innerHTML = `<tr><td colspan="5" class="empty">No students registered yet.</td></tr>`;
    return;
  }
  body.innerHTML = state.records
    .map(
      (r, i) => `<tr>
        <td class="muted">${i + 1}</td>
        <td>${escapeHtml(r.full_name)}</td>
        <td class="break">${escapeHtml(r.email)}</td>
        <td class="muted small">${escapeHtml(formatTime(r.checked_in_at))}</td>
        <td class="actions">${editable ? `<button class="btn ghost small" data-remove="${escapeHtml(r.email)}" aria-label="Remove ${escapeHtml(r.full_name)}">Remove</button>` : ""}</td>
      </tr>`
    )
    .join("");
}

/* ---- Dynamic QR code (REQ-02): rotate every 60 s with a visible countdown */

function applyQr(info) {
  if (info.token !== state.qr.token) {
    $("qr-image").src = `data:image/png;base64,${info.qr_image_base64}`;
    $("qr-url").textContent = info.checkin_url;
    state.qr.token = info.token;
  }
  state.qr.expiresAt = Date.now() + info.expires_in * 1000;
  if (typeof info.registered_count === "number") $("stat-registered").textContent = info.registered_count;
}

async function fetchQr() {
  if (state.qrFetching) return;
  state.qrFetching = true;
  try {
    const info = await api(`/api/attendance/qr?${baseUrlParam()}`);
    applyQr(info);
    if (info.registered_count !== state.records.length && state.session) await loadSession(state.session.id);
  } catch (err) {
    if (err.status === 404) await refreshAll(); // session was closed elsewhere
  } finally {
    state.qrFetching = false;
  }
}

let countdownTimer = null;
function startQrCountdown() {
  if (countdownTimer) return;
  countdownTimer = setInterval(() => {
    const remaining = Math.max(0, Math.ceil((state.qr.expiresAt - Date.now()) / 1000));
    $("qr-countdown").textContent = remaining;
    const bar = $("qr-progress");
    bar.firstElementChild.style.width = `${(remaining / state.qr.ttl) * 100}%`;
    bar.classList.toggle("urgent", remaining <= 10);
    if (remaining === 0) fetchQr(); // token expired → fetch the regenerated one
  }, 250);
}
function stopQrCountdown() {
  clearInterval(countdownTimer);
  countdownTimer = null;
  state.qr.token = null;
}

async function refreshAll() {
  await loadSessions();
  const keep = state.session && state.sessions.find((s) => s.id === state.session.id);
  const target = openSession() || keep || state.sessions[0] || null;
  if (target) {
    await loadSession(target.id);
    $("session-select").value = String(target.id);
    if (target.status === "OPEN") {
      await fetchQr();
      startQrCountdown();
    }
  } else {
    state.session = null;
    state.records = [];
    renderAttendance();
  }
}

async function startSession() {
  const button = $("btn-start");
  setLoading(button, true, "Starting…");
  hideBanner($("attendance-banner"));
  try {
    const data = await api(`/api/attendance/start?${baseUrlParam()}`, { method: "POST" });
    state.session = data.session;
    $("photo-result").hidden = true;
    applyQr(data);
    await refreshAll();
    startQrCountdown();
    toast("Attendance session started. Students can scan the QR code now.", "success");
  } catch (err) {
    showBanner($("attendance-banner"), "error", err.message);
  } finally {
    setLoading(button, false);
  }
}

async function stopSession() {
  if (!state.session) return;
  const button = $("btn-stop");
  setLoading(button, true, "Stopping…");
  try {
    await api(`/api/attendance/${state.session.id}/stop`, { method: "POST" });
    stopQrCountdown();
    await refreshAll();
    showBanner(
      $("attendance-banner"),
      "info",
      "Check-ins are now locked. Upload a classroom photo below to verify the head count, edit the list if needed, then export.",
      "Session closed"
    );
    $("verify-card").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    showBanner($("attendance-banner"), "error", err.message);
  } finally {
    setLoading(button, false);
  }
}

async function reopenSession() {
  if (!state.session) return;
  const button = $("btn-reopen");
  setLoading(button, true, "Reopening…");
  hideBanner($("attendance-banner"));
  try {
    const data = await api(`/api/attendance/${state.session.id}/reopen?${baseUrlParam()}`, { method: "POST" });
    applyQr(data);
    await refreshAll();
    startQrCountdown();
    toast(`Session #${data.session.id} reopened.`, "success");
  } catch (err) {
    showBanner($("attendance-banner"), "error", err.message);
  } finally {
    setLoading(button, false);
  }
}

/* ---- Photo verification (REQ-08, REQ-09) */

async function verifyPhoto(event) {
  event.preventDefault();
  const file = $("photo-input").files[0];
  const banner = $("photo-banner");
  hideBanner(banner);
  if (!file) {
    showBanner(banner, "error", "Please choose a classroom photo first.");
    return;
  }
  if (!["image/jpeg", "image/png"].includes(file.type) && !/\.(jpe?g|png)$/i.test(file.name)) {
    showBanner(banner, "error", "Unsupported file format. Please upload a JPG or PNG photo.");
    return;
  }
  const button = $("btn-photo");
  setLoading(button, true, "Counting students…");
  try {
    const form = new FormData();
    form.append("file", file);
    const data = await api(`/api/attendance/${state.session.id}/verify-photo`, { method: "POST", form });
    renderPhotoResult(data);
  } catch (err) {
    showBanner(banner, "error", err.message, "Photo verification failed");
  } finally {
    setLoading(button, false);
  }
}

function renderPhotoResult(data) {
  $("res-qr").textContent = data.qr_count;
  $("res-photo").textContent = data.photo_count;
  const diff = data.discrepancy;
  $("res-diff").textContent = diff > 0 ? `+${diff}` : String(diff);
  $("res-diff-tile").className = `stat ${diff === 0 ? "ok" : "warn"}`;
  let text;
  if (diff === 0) text = "The number of registered students matches the number of people detected in the photo.";
  else if (diff > 0)
    text = `${diff} more student(s) registered than detected in the photo. Some students may be occluded — upload another photo from a different angle — or check-ins may have been made by absent students.`;
  else
    text = `${-diff} more people detected in the photo than registered. Some students may not have checked in — add them manually to the attendance list.`;
  $("res-explain").textContent = text;
  $("res-image").src = `data:${data.annotated_image_mime};base64,${data.annotated_image_base64}`;
  $("photo-result").hidden = false;
  if (data.fallback_used) {
    // Gemini unavailable: count produced by the local OpenCV detector (less accurate).
    showBanner($("photo-banner"), "warning", data.note || "Local fallback detector was used.", "Approximate count (offline detector)");
  } else {
    hideBanner($("photo-banner"));
  }
}

/* ---- Manual editing (REQ-10) */

async function addStudent(event) {
  event.preventDefault();
  const name = $("manual-name");
  const email = $("manual-email");
  const valid = EMAIL_PATTERN.test(email.value.trim());
  email.setAttribute("aria-invalid", String(!valid));
  if (!name.value.trim() || !valid) {
    toast(!name.value.trim() ? "Please enter the student's full name." : "Please enter a valid email address.", "error");
    return;
  }
  try {
    await api(`/api/attendance/${state.session.id}/students`, {
      method: "POST",
      json: { full_name: name.value.trim(), email: email.value.trim() },
    });
    name.value = "";
    email.value = "";
    email.removeAttribute("aria-invalid");
    await loadSession(state.session.id);
    toast("Student added.", "success");
    name.focus();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function removeStudent(email) {
  if (!confirm(`Remove ${email} from the attendance list?`)) return;
  try {
    await api(`/api/attendance/${state.session.id}/students/${encodeURIComponent(email)}`, { method: "DELETE" });
    await loadSession(state.session.id);
    toast("Student removed.", "success");
  } catch (err) {
    toast(err.message, "error");
  }
}

function toggleProjector() {
  const panel = $("qr-panel");
  const on = panel.classList.toggle("projector");
  $("btn-projector").textContent = on ? "⤡ Exit projector mode" : "⛶ Enlarge for projector";
  if (on && panel.requestFullscreen) panel.requestFullscreen().catch(() => {});
  if (!on && document.fullscreenElement) document.exitFullscreen().catch(() => {});
}

/* ===================================================================== POLLS */

function renderOptionInputs(values) {
  const container = $("poll-options");
  container.innerHTML = values
    .map(
      (value, i) => `<div class="option-input">
        <input type="text" class="poll-option" maxlength="200" placeholder="Option ${i + 1}" value="${escapeHtml(value)}" aria-label="Option ${i + 1}">
        ${values.length > 2 ? `<button type="button" class="btn ghost small" data-remove-option="${i}" aria-label="Remove option ${i + 1}">✕</button>` : ""}
      </div>`
    )
    .join("");
  $("btn-add-option").hidden = values.length >= 4;
}

const currentOptionValues = () => Array.from(document.querySelectorAll(".poll-option")).map((input) => input.value);

async function publishPoll(event) {
  event.preventDefault();
  const banner = $("poll-banner");
  hideBanner(banner);
  const question = $("poll-question").value.trim();
  const options = currentOptionValues().map((o) => o.trim());
  if (!question) return showBanner(banner, "error", "Please enter a poll question.");
  if (options.some((o) => !o)) return showBanner(banner, "error", "Please fill in every answer option (or remove empty ones).");
  if (options.length < 2 || options.length > 4) return showBanner(banner, "error", "A poll must have between 2 and 4 options.");

  const button = $("btn-publish");
  setLoading(button, true, "Publishing…");
  try {
    await api("/api/polls", { method: "POST", json: { question, options } });
    $("poll-question").value = "";
    renderOptionInputs(["", ""]);
    toast("Poll published to students.", "success");
    await refreshPolls();
  } catch (err) {
    showBanner(banner, "error", err.message);
  } finally {
    setLoading(button, false);
  }
}

async function refreshPolls() {
  let polls;
  try {
    polls = await api("/api/polls?include_closed=true");
  } catch (_) {
    return;
  }
  const signature = JSON.stringify(polls);
  const openCount = polls.filter((p) => p.is_open).length;
  const pill = $("polls-pill");
  pill.textContent = openCount;
  pill.hidden = openCount === 0;
  if (signature === state.pollsSignature) return;
  state.pollsSignature = signature;

  const list = $("poll-list");
  if (!polls.length) {
    list.innerHTML = `<p class="empty">No polls yet. Create one to get instant feedback from the class.</p>`;
    return;
  }
  list.innerHTML = polls.map(renderPollResults).join("");
}

function renderPollResults(poll) {
  const max = Math.max(0, ...poll.options.map((o) => o.vote_count));
  const bars = poll.options
    .map(
      (o) => `<div class="bar-row ${max > 0 && o.vote_count === max ? "leader" : ""}">
        <div class="bar-label"><span>${escapeHtml(o.text)}</span><span class="num">${o.vote_count} · ${o.percentage}%</span></div>
        <div class="bar" role="img" aria-label="${escapeHtml(o.text)}: ${o.percentage}%"><span style="width:${o.percentage}%"></span></div>
      </div>`
    )
    .join("");
  return `<article class="poll">
    <div class="poll-head">
      <div>
        <div class="poll-question">${escapeHtml(poll.question)}</div>
        <div class="poll-meta">${poll.total_votes} vote(s) · ${escapeHtml(formatTime(poll.created_at))}</div>
      </div>
      <span class="badge ${poll.is_open ? "open live" : "closed"}">${poll.is_open ? "Open" : "Closed"}</span>
    </div>
    <div class="bars">${bars}</div>
    ${poll.is_open ? `<div class="row end" style="margin-top:0.75rem"><button class="btn secondary small" data-close-poll="${poll.id}">Close poll</button></div>` : ""}
  </article>`;
}

async function closePoll(pollId, button) {
  setLoading(button, true, "Closing…");
  try {
    await api(`/api/polls/${pollId}/close`, { method: "POST" });
    toast("Poll closed — no further votes accepted.", "success");
    await refreshPolls();
  } catch (err) {
    toast(err.message, "error");
    setLoading(button, false);
  }
}

/* ================================================================== FEEDBACK */

async function refreshFeedback() {
  let comments;
  try {
    comments = await api("/api/comments");
  } catch (_) {
    return;
  }
  state.feedbackCount = comments.length;
  $("feedback-count").textContent = `${comments.length} comment${comments.length === 1 ? "" : "s"}`;
  if (state.activeTab === "feedback") state.feedbackSeen = comments.length;
  const unseen = comments.length - state.feedbackSeen;
  const pill = $("feedback-pill");
  pill.textContent = unseen;
  pill.hidden = unseen <= 0;

  const lastId = comments.length ? comments[comments.length - 1].id : 0;
  const signature = `${comments.length}:${lastId}`;
  if (signature === state.feedbackSignature) return; // nothing new — keep scroll position
  state.feedbackSignature = signature;

  const feed = $("feedback-feed");
  const nearBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 80;
  const previousLast = state.feedbackLastId;
  state.feedbackLastId = lastId;
  if (!comments.length) {
    feed.innerHTML = `<p class="empty">No feedback yet. Students can send comments from their phones at any time.</p>`;
    return;
  }
  feed.innerHTML = comments
    .map(
      (c) => `<div class="feed-item ${previousLast && c.id > previousLast ? "fresh" : ""}">
        <div class="meta">#${c.id} · ${escapeHtml(formatDateTime(c.created_at))}</div>
        <div class="content">${escapeHtml(c.content)}</div>
      </div>`
    )
    .join("");
  if (nearBottom || !previousLast) feed.scrollTop = feed.scrollHeight;
}

/* =========================================================== LECTURE SUMMARY */

const SUPPORTED_MEDIA = /\.(mp4|webm|mov|mpeg|mpg|avi|3gp|mp3|wav|m4a|aac|ogg|flac)$/i;

async function summarizeLecture(event) {
  event.preventDefault();
  const banner = $("summary-banner");
  hideBanner(banner);
  const url = $("summary-url").value.trim();
  const file = $("summary-file").files[0];

  if (!url && !file) return showBanner(banner, "error", "Paste a lecture recording URL or choose a video file.");
  if (url && file) return showBanner(banner, "error", "Please provide either a URL or a video file — not both.");
  if (url && !/^https?:\/\/[^\s.]+\.[^\s]+/i.test(url)) return showBanner(banner, "error", "Please enter a valid http(s):// recording URL.");
  if (file && !SUPPORTED_MEDIA.test(file.name)) {
    return showBanner(banner, "error", "Unsupported file format. Please upload an MP4/WebM video (or an audio file).");
  }

  const form = new FormData();
  if (url) form.append("url", url);
  else form.append("video_file", file);

  const button = $("btn-summarize");
  setLoading(button, true, file ? "Uploading & summarizing…" : "Summarizing…");
  showBanner(
    banner,
    "info",
    file
      ? "Processing the video with Gemini. Long recordings can take a few minutes — the file is deleted as soon as processing ends."
      : "Reading the recording and generating a structured summary…"
  );
  try {
    const data = await api("/api/ai/summarize-lecture", { method: "POST", form });
    hideBanner(banner);
    state.summaryText = data.summary;
    $("summary-result").innerHTML = renderMarkdown(data.summary);
    $("summary-card").hidden = false;
    $("summary-card").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    showBanner(banner, "error", err.message, "Summary failed");
  } finally {
    setLoading(button, false);
  }
}

/* ====================================================================== INIT */

function every(ms, fn) {
  const run = () => {
    if (!document.hidden) fn();
  };
  run();
  return setInterval(run, ms);
}

function init() {
  initTabs((name) => {
    state.activeTab = name;
    if (name === "feedback") {
      state.feedbackSeen = state.feedbackCount;
      $("feedback-pill").hidden = true;
    }
  });

  // Attendance
  $("btn-start").addEventListener("click", startSession);
  $("btn-stop").addEventListener("click", stopSession);
  $("btn-reopen").addEventListener("click", reopenSession);
  $("btn-projector").addEventListener("click", toggleProjector);
  $("session-select").addEventListener("change", async (e) => {
    if (!e.target.value) return;
    hideBanner($("attendance-banner"));
    $("photo-result").hidden = true;
    await loadSession(Number(e.target.value));
    if (state.session.status === "OPEN") {
      await fetchQr();
      startQrCountdown();
    }
  });
  $("photo-form").addEventListener("submit", verifyPhoto);
  $("manual-form").addEventListener("submit", addStudent);
  $("records-body").addEventListener("click", (e) => {
    const button = e.target.closest("[data-remove]");
    if (button) removeStudent(button.dataset.remove);
  });
  $("export-link").addEventListener("click", (e) => {
    if (!state.session) e.preventDefault();
  });
  document.addEventListener("fullscreenchange", () => {
    if (!document.fullscreenElement && $("qr-panel").classList.contains("projector")) toggleProjector();
  });

  // Polls
  renderOptionInputs(["", ""]);
  $("btn-add-option").addEventListener("click", () => {
    const values = currentOptionValues();
    if (values.length < 4) renderOptionInputs([...values, ""]);
  });
  $("poll-options").addEventListener("click", (e) => {
    const button = e.target.closest("[data-remove-option]");
    if (!button) return;
    const values = currentOptionValues();
    values.splice(Number(button.dataset.removeOption), 1);
    renderOptionInputs(values);
  });
  $("poll-form").addEventListener("submit", publishPoll);
  $("poll-list").addEventListener("click", (e) => {
    const button = e.target.closest("[data-close-poll]");
    if (button) closePoll(Number(button.dataset.closePoll), button);
  });

  // Lecture summary & review
  $("summary-form").addEventListener("submit", summarizeLecture);
  $("btn-copy-summary").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(state.summaryText);
      toast("Summary copied to clipboard.", "success");
    } catch (_) {
      toast("Could not copy automatically — select the text instead.", "warning");
    }
  });
  initReviewForm({
    form: $("review-form"),
    input: $("review-url"),
    button: $("btn-review"),
    banner: $("review-banner"),
    result: $("review-result"),
  });

  // Live refresh loops
  refreshAll().catch((err) => showBanner($("attendance-banner"), "error", err.message));
  every(ATTENDANCE_REFRESH_MS, () => {
    if (state.session && state.session.status === "OPEN") fetchQr();
  });
  every(POLL_REFRESH_MS, refreshPolls);
  every(FEEDBACK_REFRESH_MS, refreshFeedback);
}

document.addEventListener("DOMContentLoaded", init);
