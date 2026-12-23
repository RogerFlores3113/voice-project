// Runs the real overlay.js under a tiny DOM shim and replays a scripted scenario.
// Usage: node overlay_harness.js <static dir> <search string>  (scenario JSON on stdin)
"use strict";
const fs = require("fs");
const path = require("path");
const [dir, search] = process.argv.slice(2);
const HTML = fs.readFileSync(path.join(dir, "overlay.html"), "utf8");
const JS = fs.readFileSync(path.join(dir, "overlay.js"), "utf8");

function classList() {
  const s = new Set();
  return {
    toggle(c, on) { if (on === undefined) { on = !s.has(c); } if (on) { s.add(c); } else { s.delete(c); } },
    add(c) { s.add(c); }, remove(c) { s.delete(c); }, contains(c) { return s.has(c); },
  };
}

function makeEl(id, tag) {
  return {
    id, tagName: tag || "div", children: [], _text: "", attrs: {}, listeners: {}, hidden: false,
    disabled: false, title: "", className: "", value: "", classList: classList(),
    get textContent() { return this.children.length ? this.children.map(c => c.textContent).join(" ") : this._text; },
    set textContent(v) { this._text = String(v); this.children = []; },
    setAttribute(k, v) { this.attrs[k] = String(v); }, getAttribute(k) { return this.attrs[k]; },
    appendChild(c) { this.children.push(c); return c; },
    removeChild(c) { this.children = this.children.filter(x => x !== c); },
    get firstChild() { return this.children[0]; },
    querySelector(sel) {
      const cls = sel.replace(".", "");
      return this.children.find(c => (c.className || "").split(" ").includes(cls)) || null;
    },
    addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); },
    focus() { global.__focused = this.id; }, setPointerCapture() {}, scrollTop: 0, scrollHeight: 0,
  };
}

const els = {};
for (const m of HTML.matchAll(/<(\w+)[^>]*\sid="([^"]+)"([^>]*)>/g)) {
  const e = makeEl(m[2], m[1]);
  if (/\shidden(\s|>|$)/.test(m[0])) { e.hidden = true; }
  els[m[2]] = e;
}
const body = { classList: classList() };
global.document = { getElementById: id => els[id], createElement: t => makeEl(null, t), addEventListener() {}, body };
let sock = null;
class FakeWS {
  constructor(url) { this.url = url; this.readyState = 1; this.sent = []; sock = this; }
  send(s) { this.sent.push(JSON.parse(s)); }
  close() {}
}
FakeWS.OPEN = 1;
global.WebSocket = FakeWS;
global.sessionStorage = { getItem() { return null; }, setItem() {} };
global.fetch = () => {};
const replaced = [];
const winListeners = {};
global.window = {
  location: { search, protocol: "http:", host: "127.0.0.1:8765", pathname: "/" },
  history: { replaceState(_s, _t, url) { replaced.push(url); } },
  addEventListener(t, f) { (winListeners[t] = winListeners[t] || []).push(f); },
  screenX: 1000, screenY: 48, outerWidth: 360, outerHeight: 480,
};
global.URLSearchParams = URLSearchParams;
let timers = [];
const intervals = [];
global.setTimeout = f => { timers.push(f); return timers.length; };
global.clearTimeout = () => {};
global.setInterval = f => { intervals.push(f); return intervals.length; };

eval(JS);

const scenario = JSON.parse(fs.readFileSync(0, "utf8") || "[]");
for (const step of scenario) {
  if (step.op === "open") { sock.onopen(); }
  else if (step.op === "msg") { sock.onmessage({ data: JSON.stringify(step.data) }); }
  else if (step.op === "timers") { const t = timers; timers = []; t.forEach(f => f()); }
  else if (step.op === "interval") { intervals.forEach(f => f()); }
  else if (step.op === "move") { Object.assign(global.window, step.frame); }
  else if (step.op === "click") { (els[step.id].listeners.click || []).forEach(f => f({ preventDefault() {} })); }
}

const rows = els.log.children.map(li => li.children.map(c => c.textContent).filter(Boolean).join(" | "));
process.stdout.write(JSON.stringify({
  sent: sock ? sock.sent : [], replaced, rows,
  pill: els.status.textContent, pillState: els.status.attrs["data-state"],
  busy: body.classList.contains("busy"),
  transcript: els.transcript.textContent,
  current: { hidden: els.current.hidden, label: els["current-label"].textContent,
             summary: els["current-summary"].textContent, preview: els["current-preview"].textContent,
             previewHidden: els["current-preview"].hidden },
  confirm: { hidden: els.confirm.hidden, prompt: els["confirm-prompt"].textContent,
             detailHidden: els["confirm-detail"].hidden, detail: els["confirm-detail-text"].textContent },
  notice: els.notice.hidden ? "" : els.notice.textContent,
}));
