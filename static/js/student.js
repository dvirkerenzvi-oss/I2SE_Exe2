/* Classroom Assistant — Student Mobile View (UC-02, UC-04, UC-05, UC-07).
 *
 * localStorage keys:
 *   classroomAssistant.student        {full_name, email} — one-time identification (REQ-03)
 *   classroomAssistant.feedbackQueue  [{id, content, queued_at}] — offline comment queue (REQ-13)
 *   classroomAssistant.votes.<email>  {poll_id: option_id} — this student's choices (UC-04 3a)
 */
"use strict";

const $ = (id) => document.getElementById(id);

const STUDENT_KEY = "classroomAssistant.student";
const QUEUE_KEY = "classroomAssistant.feedbackQueue";
const votesKey = (email) => `classroomAssistant.votes.${email}`;
const POLL_REFRESH_MS = 2000;
const QUEUE_RETRY_MS = 5000;

const state = {
  student: null,
  pendingToken: new URLSearchParams(location.search).get("token"),
  appStarted: false,
  pollsSignature: "",
  selection: {}, // poll_id -> option_id chosen but not yet submitted
  flushing: false,
};

/* ============================================================ localStorage */

function readJson(key, fallback) {
  try {
    const value = JSON.parse(localStorage.getItem(key));
    return value ?? fallback;
  } catch (_) {
    return fallback;
  }
}
function writeJson(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch (_) {
    toast("Your browser blocked local storage — details won't be remembered.", "warning");
  }
}

function loadStudent() {
  const student = readJson(STUDENT_KEY, null);
  if (student && typeof student.full_name === "string" && EMAIL_PATTERN.test(student.email || "")) return student;
  return null;
}

const loadVotes = () => readJson(votesKey(state.student.email), {});
const saveVote = (pollId, optionId) => {
  const votes = loadVotes();
  votes[pollId] = optionId;
  writeJson(votesKey(state.student.email), votes);
};

const loadQueue = () => {
  const queue = readJson(QUEUE_KEY, []);
  return Array.isArray(queue) ? queue : [];
};
const saveQueue = (queue) => writeJson(QUEUE_KEY, queue);

/* ================================================ One-time registration gate */

function showGate(switching) {
  $("app").hidden = true;
  $("gate").hidden = false;
  $("gate-title").textContent = switching ? "Switch user" : "Welcome! Who are you?";
  $("gate-text").textContent = switching
    ? "Update the name and email used for check-ins, polls and reviews on this device."
    : "Enter your details once — they're saved on this device, so next time you'll go straight in.";
  $("gate-cancel").hidden = !switching;
  $("reg-name").value = switching && state.student ? state.student.full_name : "";
  $("reg-email").value = switching && state.student ? state.student.email : "";
  $("reg-name").focus();
}

function submitRegistration(event) {
  event.preventDefault();
  const nameInput = $("reg-name");
  const emailInput = $("reg-email");
  const fullName = nameInput.value.trim().replace(/\s+/g, " ");
  const email = emailInput.value.trim().toLowerCase();

  const nameOk = fullName.length > 0;
  const emailOk = EMAIL_PATTERN.test(email); // UC-02 3a: highlight invalid email
  nameInput.setAttribute("aria-invalid", String(!nameOk));
  emailInput.setAttribute("aria-invalid", String(!emailOk));
  $("reg-name-error").hidden = nameOk;
  $("reg-email-error").hidden = emailOk;
  if (!nameOk) return nameInput.focus();
  if (!emailOk) return emailInput.focus();

  state.student = { full_name: fullName, email };
  writeJson(STUDENT_KEY, state.student);
  $("gate").hidden = true;
  startApp();
}

/* =================================================== Attendance (UC-02) */

function renderIdentity() {
  const { full_name, email } = state.student;
  $("user-chip").textContent = `${full_name} · ${email}`;
  $("user-chip").title = `${full_name} <${email}>`;
  $("checkin-identity").textContent = `${full_name} (${email})`;
}

async function checkIn(token) {
  const banner = $("checkin-banner");
  showBanner(banner, "info", "Recording your attendance…");
  try {
    await api("/api/attendance/checkin", {
      method: "POST",
      json: { token, full_name: state.student.full_name, email: state.student.email },
    });
    showBanner(banner, "success", "Your attendance has been recorded successfully.", "You're checked in ✓");
  } catch (err) {
    if (err.network) showBanner(banner, "error", "No connection to the server. Reconnect and scan the QR code again.", "Check-in failed");
    else if (err.status === 400) showBanner(banner, "warning", err.message, "QR code expired"); // REQ-04
    else if (err.status === 403) showBanner(banner, "error", err.message, "Session closed"); // UC-02 4b
    else if (err.status === 409) showBanner(banner, "info", err.message, "Already checked in"); // REQ-05
    else showBanner(banner, "error", err.message, "Check-in failed");
  } finally {
    // Drop the token from the address bar so a page refresh doesn't resubmit it.
    const url = new URL(location.href);
    url.searchParams.delete("token");
    history.replaceState(null, "", url.pathname + url.search + url.hash);
  }
}

/* ============================================================ Polls (UC-04) */

async function refreshPolls(force = false) {
  if (!state.student) return;
  let polls;
  try {
    polls = await api(`/api/polls?voter_email=${encodeURIComponent(state.student.email)}`);
  } catch (_) {
    return; // keep the last rendered state while offline
  }
  const votes = loadVotes();
  const unvoted = polls.filter((p) => !p.has_voted && votes[p.id] == null).length;
  $("polls-pill").textContent = unvoted;
  $("polls-pill").hidden = unvoted === 0;

  // Results aren't shown to students, so only structure / vote-state changes re-render.
  const signature = JSON.stringify(
    polls.map((p) => [p.id, p.question, p.options.map((o) => [o.id, o.text]), p.has_voted, votes[p.id] ?? null])
  );
  if (!force && signature === state.pollsSignature) return;
  state.pollsSignature = signature;

  const list = $("poll-list");
  if (!polls.length) {
    list.innerHTML = `<p class="empty">No open polls right now. New polls from the lecturer appear here automatically.</p>`;
    return;
  }
  list.innerHTML = polls.map((poll) => renderPoll(poll, votes)).join("");
}

function renderPoll(poll, votes) {
  const myChoice = votes[poll.id];
  const voted = poll.has_voted || myChoice != null;
  if (voted) {
    const known = poll.options.some((o) => o.id === myChoice);
    return `<article class="poll">
      <div class="poll-head"><div class="poll-question">${escapeHtml(poll.question)}</div><span class="badge open">Voted</span></div>
      <div class="choices">
        ${poll.options
          .map(
            (o) => `<div class="choice locked ${o.id === myChoice ? "mine" : ""}">
              <span aria-hidden="true">${o.id === myChoice ? "✓" : "○"}</span>${escapeHtml(o.text)}
            </div>`
          )
          .join("")}
      </div>
      <p class="muted small">${known ? "Your vote has been recorded. Voting is locked for this poll." : "You have already voted in this poll."}</p>
    </article>`;
  }
  const selected = state.selection[poll.id];
  return `<article class="poll" data-poll="${poll.id}">
    <div class="poll-head"><div class="poll-question">${escapeHtml(poll.question)}</div><span class="badge open live">Open</span></div>
    <fieldset class="choices" style="border:0;padding:0;margin:0 0 0.75rem">
      <legend class="sr-only">${escapeHtml(poll.question)}</legend>
      ${poll.options
        .map(
          (o) => `<label class="choice ${o.id === selected ? "selected" : ""}">
            <input type="radio" name="poll-${poll.id}" value="${o.id}" ${o.id === selected ? "checked" : ""}>
            <span>${escapeHtml(o.text)}</span>
          </label>`
        )
        .join("")}
    </fieldset>
    <button class="btn block" data-vote="${poll.id}" ${selected ? "" : "disabled"}>Vote</button>
  </article>`;
}

async function castVote(pollId, button) {
  const optionId = state.selection[pollId];
  if (!optionId) return;
  setLoading(button, true, "Sending vote…");
  try {
    await api(`/api/polls/${pollId}/vote`, {
      method: "POST",
      json: { option_id: optionId, student_email: state.student.email },
    });
    saveVote(pollId, optionId);
    delete state.selection[pollId];
    toast("Your vote has been recorded.", "success");
  } catch (err) {
    if (err.status === 409) toast("You have already voted in this poll.", "info"); // UC-04 3a
    else if (err.status === 403) toast("This poll has been closed.", "error"); // UC-04 3b
    else toast(err.message, "error");
    setLoading(button, false);
  }
  await refreshPolls(true);
}

/* ========================================================= Feedback (UC-05) */

function renderQueue() {
  const queue = loadQueue();
  $("queue-pill").textContent = queue.length;
  $("queue-pill").hidden = queue.length === 0;
  $("queue-notice").hidden = queue.length === 0;
  $("queue-text").textContent =
    `${queue.length} comment${queue.length === 1 ? " is" : "s are"} saved on this device and will be sent automatically when you're back online.`;
}

function enqueueComment(content) {
  const queue = loadQueue();
  queue.push({ id: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`, content, queued_at: new Date().toISOString() });
  saveQueue(queue);
  renderQueue();
  showBanner(
    $("feedback-banner"),
    "warning",
    "You're offline. Your comment was saved on this device and will be delivered automatically once the connection is restored.",
    "Comment queued"
  );
}

async function submitFeedback(event) {
  event.preventDefault();
  const textarea = $("feedback-text");
  const content = textarea.value.trim();
  hideBanner($("feedback-banner"));
  if (!content) {
    // UC-05 1a: empty submission is ignored with a prompt
    $("feedback-error").hidden = false;
    textarea.setAttribute("aria-invalid", "true");
    textarea.focus();
    return;
  }
  $("feedback-error").hidden = true;
  textarea.removeAttribute("aria-invalid");

  if (!navigator.onLine) {
    enqueueComment(content);
    resetFeedbackForm();
    return;
  }
  const button = $("btn-feedback");
  setLoading(button, true, "Sending…");
  try {
    await api("/api/comments", { method: "POST", json: { content } });
    showBanner($("feedback-banner"), "success", "Thank you! Your feedback was sent to the lecturer.");
    resetFeedbackForm();
    flushQueue();
  } catch (err) {
    if (err.network) {
      enqueueComment(content); // failed fetch → treat as offline (REQ-13)
      resetFeedbackForm();
    } else {
      showBanner($("feedback-banner"), "error", err.message);
    }
  } finally {
    setLoading(button, false);
  }
}

function resetFeedbackForm() {
  $("feedback-text").value = "";
  $("feedback-counter").textContent = "0 / 2000";
}

/** Deliver queued comments in order; stop at the first network failure (REQ-13). */
async function flushQueue() {
  if (state.flushing || !navigator.onLine) return;
  let queue = loadQueue();
  if (!queue.length) return;
  state.flushing = true;
  let delivered = 0;
  try {
    for (const item of queue.slice()) {
      try {
        await api("/api/comments", { method: "POST", json: { content: item.content } });
        delivered += 1;
      } catch (err) {
        if (err.network || err.status >= 500) break; // still offline / server issue → retry later
        // 4xx: the comment can never be accepted (e.g. validation) — drop it to avoid a stuck queue.
      }
      queue = loadQueue().filter((q) => q.id !== item.id);
      saveQueue(queue);
    }
  } finally {
    state.flushing = false;
    renderQueue();
  }
  if (delivered) {
    toast(`${delivered} queued comment${delivered === 1 ? " was" : "s were"} delivered to the lecturer.`, "success");
    const banner = $("feedback-banner");
    if (banner.classList.contains("warning")) hideBanner(banner);
  }
}

function updateConnectivity() {
  $("offline-bar").hidden = navigator.onLine;
  if (navigator.onLine) {
    flushQueue();
    refreshPolls(true);
  }
}

/* ===================================================================== INIT */

function startApp() {
  $("app").hidden = false;
  renderIdentity();
  state.pollsSignature = "";

  if (!state.appStarted) {
    state.appStarted = true;
    const activate = initTabs();
    if (state.pendingToken) activate("checkin");

    $("btn-switch").addEventListener("click", () => showGate(true));
    $("poll-list").addEventListener("change", (e) => {
      const radio = e.target.closest('input[type="radio"]');
      if (!radio) return;
      const card = radio.closest("[data-poll]");
      const pollId = Number(card.dataset.poll);
      state.selection[pollId] = Number(radio.value);
      card.querySelectorAll(".choice").forEach((c) => c.classList.toggle("selected", c.contains(radio)));
      card.querySelector("[data-vote]").disabled = false;
    });
    $("poll-list").addEventListener("click", (e) => {
      const button = e.target.closest("[data-vote]");
      if (button) castVote(Number(button.dataset.vote), button);
    });
    $("feedback-form").addEventListener("submit", submitFeedback);
    $("feedback-text").addEventListener("input", (e) => {
      $("feedback-counter").textContent = `${e.target.value.length} / 2000`;
      if (e.target.value.trim()) $("feedback-error").hidden = true;
    });
    $("btn-flush").addEventListener("click", flushQueue);
    initReviewForm({
      form: $("review-form"),
      input: $("review-url"),
      button: $("btn-review"),
      banner: $("review-banner"),
      result: $("review-result"),
    });

    window.addEventListener("online", updateConnectivity);
    window.addEventListener("offline", updateConnectivity);
    setInterval(() => !document.hidden && refreshPolls(), POLL_REFRESH_MS);
    setInterval(flushQueue, QUEUE_RETRY_MS);
    updateConnectivity();
    renderQueue();
  }

  if (state.pendingToken) {
    const token = state.pendingToken;
    state.pendingToken = null;
    checkIn(token);
  } else if ($("checkin-banner").innerHTML === "") {
    showBanner($("checkin-banner"), "info", "Scan the QR code on the lecturer's screen to record your attendance.", "Ready to check in");
  }
  refreshPolls(true);
}

function init() {
  $("register-form").addEventListener("submit", submitRegistration);
  $("gate-cancel").addEventListener("click", () => {
    $("gate").hidden = true;
    $("app").hidden = false;
  });

  state.student = loadStudent();
  if (state.student) startApp(); // returning student: skip registration (UC-02 2a)
  else showGate(false);
}

document.addEventListener("DOMContentLoaded", init);
