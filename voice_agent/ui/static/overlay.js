/* voice-agent overlay: vanilla JS, no framework, no external resources. */
(function () {
  "use strict";

  // ---- token: from the URL once, then kept in sessionStorage so a reload still works ----
  var params = new URLSearchParams(window.location.search);
  var token = params.get("token") || "";
  try {
    if (token) { sessionStorage.setItem("va_token", token); }
    else { token = sessionStorage.getItem("va_token") || ""; }
  } catch (e) { /* storage disabled */ }
  // Running in the floating overlay window (not a browser tab)?
  var IN_OVERLAY = !!window.pywebview || /[?&]overlay=1/.test(window.location.search);
  if (!IN_OVERLAY) { document.body.classList.add("no-overlay"); }
  // Keep the token out of the address bar and browser history (it is in sessionStorage now).
  try {
    if (params.get("token") && window.history && window.history.replaceState) {
      params.delete("token");
      var rest = params.toString();
      window.history.replaceState(null, "", window.location.pathname + (rest ? "?" + rest : ""));
    }
  } catch (e) { /* not fatal */ }

  var $ = function (id) { return document.getElementById(id); };
  var els = {
    status: $("status"), micDot: $("mic-dot"), conn: $("conn"), stop: $("stop"), quit: $("quit"),
    transcript: $("transcript"), current: $("current"), curLabel: $("current-label"),
    curSummary: $("current-summary"), curPreview: $("current-preview"), curReason: $("current-reason"),
    confirm: $("confirm"), confirmPrompt: $("confirm-prompt"), confirmDetail: $("confirm-detail"),
    confirmDetailText: $("confirm-detail-text"), yes: $("confirm-yes"), no: $("confirm-no"),
    log: $("log"), notice: $("notice"), mic: $("mic"), form: $("text-form"), input: $("text-input")
  };

  var STATES = ["idle", "listening", "transcribing", "thinking", "acting", "confirming", "speaking"];
  var TERMINAL = ["say", "ask", "done"]; // spoken, not executed: no step row
  var MAX_LOG = 40;
  var YES_ARM_MS = 400; // Yes is disabled briefly so a stray click/keypress can't approve
  var FLASH_MS = 1500;
  var FRAME_POLL_MS = 1000;
  var ws = null, backoff = 500, reconnectTimer = null, pendingConfirm = null, armTimer = null;
  var stepRows = {};
  var micHeld = false;
  var noticeTimer = null, flashTimer = null;
  var serverState = "idle", waiting = false, lastFrame = "";

  // ---- rendering ---------------------------------------------------------------------
  function showPill(s) {
    els.status.textContent = s === "waiting" ? "waiting for you" : s;
    els.status.setAttribute("data-state", s);
  }

  function setState(s) {
    if (STATES.indexOf(s) < 0) { s = "idle"; }
    serverState = s;
    if (s !== "idle") { waiting = false; }
    if (!flashTimer) { showPill(waiting && s === "idle" ? "waiting" : s); }
    els.micDot.classList.toggle("live", s === "listening");
    document.body.classList.toggle("busy", s !== "idle");
    if (s === "listening") { setTranscript("Listening\u2026", false); }
    if (s === "idle" && !waiting) { els.current.hidden = true; }
  }

  // Show a transient pill ("stopped") without losing track of the real state.
  function flashPill(s) {
    if (flashTimer) { clearTimeout(flashTimer); }
    showPill(s);
    flashTimer = setTimeout(function () { flashTimer = null; setState(serverState); }, FLASH_MS);
  }

  function fmtMs(ms) {
    if (typeof ms !== "number" || !isFinite(ms) || ms < 0) { return ""; }
    return ms < 1000 ? Math.round(ms) + " ms" : (ms / 1000).toFixed(1) + " s";
  }

  function setConn(c) {
    els.conn.setAttribute("data-conn", c);
    els.conn.setAttribute("aria-label", "Connection: " + c);
    els.conn.title = c === "open" ? "Connected" : (c === "closed" ? "Disconnected, retrying…" : "Connecting…");
  }

  function setTranscript(text, final) {
    els.transcript.textContent = text || "";
    els.transcript.classList.toggle("interim", final === false);
  }

  // A persistent notice (e.g. "the kill hotkey is off") stays up; temporary notices cover it
  // for a few seconds and then it comes back.
  var persistentNotice = "";

  function restoreNotice() {
    noticeTimer = null;
    els.notice.textContent = persistentNotice;
    els.notice.hidden = !persistentNotice;
  }

  function showNotice(msg, ms) {
    if (noticeTimer) { clearTimeout(noticeTimer); noticeTimer = null; }
    if (!msg) { restoreNotice(); return; }
    els.notice.textContent = msg;
    els.notice.hidden = false;
    noticeTimer = setTimeout(restoreNotice, ms || 8000);
  }

  function showPersistentNotice(msg) {
    persistentNotice = msg || "";
    if (noticeTimer) { clearTimeout(noticeTimer); }
    restoreNotice();
  }

  function summarize(a) {
    if (!a || typeof a !== "object") { return String(a || ""); }
    if (a.summary) { return String(a.summary); }
    var k = a.kind || "?";
    var txt = a.text || "";
    switch (k) {
      case "say": case "ask": case "done": return k + ": " + txt;
      case "type": return "type " + txt.length + " characters";
      case "key": return "press " + (a.keys || []).join("+");
      case "open_app": case "open_url": case "shortcut": case "run_skill": return k.replace("_", " ") + " " + txt;
      case "applescript": return "run an AppleScript";
      case "scroll": return "scroll " + (a.amount || 0);
      case "wait": return "wait " + (a.amount || 0) + " ms";
      default:
        var target = (a.element !== null && a.element !== undefined) ? "element " + a.element : "(" + a.x + ", " + a.y + ")";
        return k.replace("_", " ") + " " + target;
    }
  }

  function outcomeClass(outcome) {
    var o = String(outcome || "").toLowerCase();
    if (!o) { return "pending"; }
    if (o.indexOf("ok") === 0) { return "ok"; }
    // a stopped action ("interrupted: ...") or one the focus pin skipped did not succeed
    if (o.indexOf("declin") === 0 || o.indexOf("cancel") === 0 || o.indexOf("interrupt") === 0 ||
        o.indexOf("skip") === 0) { return "declined"; }
    if (o.indexOf("block") === 0) { return "blocked"; }
    if (o.indexOf("error") === 0 || o.indexOf("fail") === 0) { return "error"; }
    return "ok";
  }

  function badgeLabel(cls, outcome) {
    if (cls === "pending") { return "…"; }
    var o = String(outcome).toLowerCase();
    if (cls === "declined" && o.indexOf("cancel") === 0) { return "cancelled"; }
    if (cls === "declined" && o.indexOf("interrupt") === 0) { return "stopped"; }
    if (cls === "declined" && o.indexOf("skip") === 0) { return "skipped"; }
    return cls;
  }

  function addRow(kind, text, idx) {
    var li = document.createElement("li");
    var i = document.createElement("span"); i.className = "idx"; i.textContent = idx === undefined ? "" : String(idx);
    var w = document.createElement("span"); w.className = "what " + kind; w.textContent = text;
    li.appendChild(i); li.appendChild(w);
    els.log.appendChild(li);
    while (els.log.children.length > MAX_LOG) { els.log.removeChild(els.log.firstChild); }
    els.log.scrollTop = els.log.scrollHeight;
    return li;
  }

  function setDuration(li, ms) {
    var text = fmtMs(ms);
    if (!text) { return; }
    var span = li.querySelector(".dur");
    if (!span) { span = document.createElement("span"); span.className = "dur"; li.appendChild(span); }
    span.textContent = text;
  }

  function setBadge(li, outcome) {
    var b = li.querySelector(".badge");
    if (!b) { b = document.createElement("span"); li.appendChild(b); }
    var cls = outcomeClass(outcome);
    b.className = "badge " + cls;
    b.textContent = badgeLabel(cls, outcome);
    b.title = String(outcome || "pending");
  }

  function showCurrent(label, summary, reason, preview) {
    els.curLabel.textContent = label;
    els.curSummary.textContent = summary;
    els.curReason.textContent = reason || "";
    els.curPreview.textContent = preview ? "\u201c" + preview + "\u201d" : "";
    els.curPreview.hidden = !preview;
    els.current.hidden = false;
  }

  function onStep(d) {
    var action = d.action || {};
    if (TERMINAL.indexOf(action.kind) >= 0) { return; } // the reply shows as a "said" row
    var summary = d.summary || summarize(action);
    showCurrent("Now", summary, action.reason || d.thought || "", d.preview || "");
    var verdict = d.verdict || {};
    var li = addRow("step", summary, d.index);
    setBadge(li, verdict.decision === "block" ? "blocked" : "");
    setDuration(li, stepMs(d));
    stepRows[d.index] = li;
  }

  // Total ms of a step: `duration_ms`, or the sum of the `timing` phases (observe/model/act).
  function stepMs(d) {
    if (typeof d.duration_ms === "number") { return d.duration_ms; }
    var t = d.timing, total = 0, any = false;
    if (t && typeof t === "object") {
      Object.keys(t).forEach(function (k) {
        if (typeof t[k] === "number" && t[k] >= 0) { total += t[k]; any = true; }
      });
    }
    return any ? total : undefined;
  }

  function onStepResult(d) {
    // Only steps that got a row (not spoken replies, not steps lost from a truncated history)
    // get a result: never invent a "step N" row.
    var li = stepRows[d.index];
    if (!li) { return; }
    setBadge(li, d.outcome);
    setDuration(li, stepMs(d));
  }

  function onTurnEnd(d) {
    hideConfirm();
    var status = d.status || "";
    if (status === "awaiting_reply") {
      waiting = true;
      showCurrent("Waiting for your answer", d.reply || "", "Hold the mic or type your answer.", "");
      if (serverState === "idle") { showPill("waiting"); }
      return;
    }
    els.current.hidden = true;
    if (status === "cancelled") { flashPill("stopped"); }
    if (status && status !== "done") { addRow("step", "turn " + status); }
    var total = fmtMs(d.duration_ms);
    if (total && status === "done") { addRow("step", "done in " + total); }
  }

  // ---- confirmation card ----------------------------------------------------------------
  function showConfirm(id, prompt, detail) {
    pendingConfirm = String(id);
    els.confirmPrompt.textContent = prompt || "Should I go ahead?";
    els.confirmDetailText.textContent = detail || "";
    els.confirmDetail.hidden = !detail;
    els.confirm.hidden = false;
    els.yes.disabled = true;
    if (armTimer) { clearTimeout(armTimer); }
    armTimer = setTimeout(function () { els.yes.disabled = false; }, YES_ARM_MS);
    // Focus No, never Yes: an accidental Enter/Space must not approve.
    els.no.focus();
  }

  function hideConfirm(id) {
    if (id !== undefined && pendingConfirm !== null && String(id) !== pendingConfirm) { return; }
    pendingConfirm = null;
    els.confirm.hidden = true;
    if (armTimer) { clearTimeout(armTimer); armTimer = null; }
  }

  function answer(approved) {
    if (pendingConfirm === null) { return; }
    if (approved && els.yes.disabled) { return; }
    send({ type: "confirm", id: pendingConfirm, approved: !!approved });
    hideConfirm();
  }

  // ---- events from the server -------------------------------------------------------------
  function handleEvent(ev, replay) {
    var d = ev.data || {};
    switch (ev.type) {
      case "state": setState(d.state); break;
      case "transcript": setTranscript(d.text, d.final); break;
      case "turn_start":
        stepRows = {};
        waiting = false;
        setTranscript(d.user, true);
        addRow("user", "\u201c" + (d.user || "") + "\u201d");
        break;
      case "step": onStep(d); break;
      case "step_result": onStepResult(d); break;
      case "confirm_request": if (!replay) { showConfirm(d.id, d.prompt, d.detail); } break;
      case "confirm_result": hideConfirm(d.id); break;
      case "say": addRow("said", d.text || ""); break;
      case "turn_end": onTurnEnd(d); break;
      case "error": if (!replay) { showNotice("Error: " + (d.message || "unknown")); } break;
      case "notice":
        if (d.persistent) { showPersistentNotice(d.message || ""); }
        else if (!replay) { showNotice(d.message || ""); }
        break;
      default: break;
    }
  }

  function onHello(d) {
    els.log.textContent = "";
    stepRows = {};
    (d.history || []).forEach(function (ev) { handleEvent(ev, true); });
    var st = d.state || {};
    setState(st.state || "idle");
    if (st.transcript) { setTranscript(st.transcript, true); }
    if (st.pending_confirm) { showConfirm(st.pending_confirm.id, st.pending_confirm.prompt, st.pending_confirm.detail); }
    else { hideConfirm(); }
    if (st.notice) { showPersistentNotice(st.notice); }
    els.mic.disabled = st.mic === false;
    if (st.mic === false) { els.mic.title = "No microphone or speech-to-text available"; }
  }

  // ---- websocket with reconnect + backoff --------------------------------------------------
  function connect() {
    if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
    if (!token) { setConn("closed"); showNotice("Missing token: open the URL printed by voice-agent.", 600000); return; }
    var proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    setConn("connecting");
    try {
      ws = new WebSocket(proto + "//" + window.location.host + "/ws?token=" + encodeURIComponent(token));
    } catch (e) { scheduleReconnect(); return; }
    ws.onopen = function () { backoff = 500; setConn("open"); reportFrame(true); };
    ws.onmessage = function (m) {
      var msg;
      try { msg = JSON.parse(m.data); } catch (e) { return; }
      if (msg.type === "hello") { onHello(msg.data || {}); }
      else if (msg.type === "ack") { if (!msg.ok && msg.error && msg.cmd !== "frame") { showNotice(msg.error); } }
      else { handleEvent(msg, false); }
    };
    ws.onclose = function () { setConn("closed"); scheduleReconnect(); };
    ws.onerror = function () { try { ws.close(); } catch (e) { /* ignore */ } };
  }

  function scheduleReconnect() {
    if (reconnectTimer) { return; }
    var delay = Math.min(backoff, 10000) * (0.8 + Math.random() * 0.4);
    backoff = Math.min(backoff * 2, 10000);
    reconnectTimer = setTimeout(connect, delay);
  }

  function send(obj) {
    if (ws && ws.readyState === WebSocket.OPEN) { ws.send(JSON.stringify(obj)); return true; }
    if (obj.type === "stop") { restStop(); return true; }
    showNotice("Not connected to voice-agent.");
    return false;
  }

  // ---- overlay window frame -------------------------------------------------------------------
  // The agent masks this rectangle out of its screenshots and never clicks inside it. Only the
  // floating overlay window reports it: a browser tab's frame is the whole browser window.
  function reportFrame(force) {
    if (!IN_OVERLAY || !ws || ws.readyState !== WebSocket.OPEN) { return; }
    var f = { type: "frame", x: Math.round(window.screenX || 0), y: Math.round(window.screenY || 0),
              w: Math.round(window.outerWidth || 0), h: Math.round(window.outerHeight || 0) };
    // (0, 0) is where a stale WKWebView frame cache points; the window is placed top right.
    if (!(f.w > 0 && f.h > 0) || (f.x === 0 && f.y === 0)) { return; }
    var key = [f.x, f.y, f.w, f.h].join(",");
    if (!force && key === lastFrame) { return; }
    lastFrame = key;
    ws.send(JSON.stringify(f));
  }

  // Stop must work even if the socket is down: fall back to REST.
  function restStop() {
    try {
      fetch("/api/stop", { method: "POST", headers: { "X-VA-Token": token, "Content-Type": "application/json" }, body: "{}" });
    } catch (e) { /* ignore */ }
  }

  // ---- controls ------------------------------------------------------------------------------
  function stop() { send({ type: "stop" }); hideConfirm(); }
  els.stop.addEventListener("click", stop);
  els.quit.addEventListener("click", function () { send({ type: "quit" }); });
  els.yes.addEventListener("click", function () { answer(true); });
  els.no.addEventListener("click", function () { answer(false); });
  // Enter on the Yes button must not approve; only Y, Space or a click do.
  els.yes.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); } });

  function micPress(e) {
    if (e) { e.preventDefault(); }
    if (micHeld || els.mic.disabled) { return; }
    micHeld = true;
    els.mic.setAttribute("aria-pressed", "true");
    send({ type: "mic", action: "press" });
  }
  function micRelease() {
    if (!micHeld) { return; }
    micHeld = false;
    els.mic.setAttribute("aria-pressed", "false");
    send({ type: "mic", action: "release" });
  }
  els.mic.addEventListener("pointerdown", function (e) {
    try { els.mic.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
    micPress(e);
  });
  els.mic.addEventListener("pointerup", micRelease);
  els.mic.addEventListener("pointercancel", micRelease);
  els.mic.addEventListener("lostpointercapture", micRelease);
  els.mic.addEventListener("keydown", function (e) {
    if ((e.key === " " || e.key === "Enter") && !e.repeat) { micPress(e); }
  });
  els.mic.addEventListener("keyup", function (e) { if (e.key === " " || e.key === "Enter") { micRelease(); } });
  window.addEventListener("blur", micRelease);

  els.form.addEventListener("submit", function (e) {
    e.preventDefault();
    var text = els.input.value.trim();
    if (!text) { return; }
    if (send({ type: "utterance", text: text })) { els.input.value = ""; }
  });

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") { e.preventDefault(); stop(); return; }
    var typing = e.target === els.input;
    if (typing || e.metaKey || e.ctrlKey || e.altKey || e.repeat) { return; }
    if (pendingConfirm !== null) {
      if (e.key === "y" || e.key === "Y") { e.preventDefault(); answer(true); }
      else if (e.key === "n" || e.key === "N") { e.preventDefault(); answer(false); }
    }
  });

  window.addEventListener("resize", function () { reportFrame(false); });
  window.addEventListener("load", function () { reportFrame(true); });
  setInterval(function () { reportFrame(false); }, FRAME_POLL_MS); // there is no "window moved" event

  setState("idle");
  connect();
})();
