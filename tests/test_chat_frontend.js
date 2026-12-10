const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const source = fs.readFileSync("static/js/chat.js", "utf8");

function bootChat({ connected = false, socketAvailable = true } = {}) {
  const listeners = {};
  const socketEvents = [];
  let fallbackSubmits = 0;
  let prevented = false;

  const status = { textContent: "", classList: { toggle() {} } };
  const history = {
    querySelectorAll: () => [],
    querySelector: () => null,
    scrollHeight: 0,
    scrollTop: 0,
  };
  const input = {
    value: "",
    addEventListener: (name, handler) => { listeners["input:" + name] = handler; },
    focus() {},
  };
  const button = {};
  const form = {
    addEventListener: (name, handler) => { listeners["form:" + name] = handler; },
    requestSubmit: () => listeners["form:submit"]({ preventDefault() { prevented = true; } }),
    submit: () => { fallbackSubmits += 1; },
  };
  const error = { textContent: "", hidden: true };
  const elements = {
    "[data-chat-connection]": status,
    "[data-chat-history]": history,
    "[data-chat-form]": form,
    "[data-chat-input]": input,
    "[data-chat-send]": button,
    "[data-chat-error]": error,
  };
  const root = {
    dataset: { bookingId: "7", currentUserId: "3" },
    querySelector: (selector) => elements[selector],
  };
  let ready;
  const document = {
    addEventListener: (_name, handler) => { ready = handler; },
    querySelector: () => root,
  };
  const socket = {
    connected,
    on() {},
    emit: (name, payload) => socketEvents.push({ name, payload }),
  };
  const window = socketAvailable ? { io: () => socket } : {};

  vm.runInNewContext(source, { document, window, Intl, Date, Number, String });
  ready();
  return {
    listeners, socketEvents, input, fallbackCount: () => fallbackSubmits,
    error, status, keydown(event) {
      listeners["input:keydown"]({
        key: event.key,
        shiftKey: Boolean(event.shiftKey),
        isComposing: Boolean(event.isComposing),
        preventDefault() { prevented = true; },
      });
      return prevented;
    },
  };
}

const live = bootChat({ connected: true });
live.input.value = "  Hello from Enter  ";
assert.equal(live.keydown({ key: "Enter" }), true);
assert.equal(JSON.stringify(live.socketEvents), JSON.stringify([
  { name: "send_message", payload: { message: "Hello from Enter" } },
]));
assert.equal(live.input.value, "");
assert.equal(live.fallbackCount(), 0);

const multiline = bootChat({ connected: true });
assert.equal(multiline.keydown({ key: "Enter", shiftKey: true }), false);
assert.equal(multiline.socketEvents.length, 0);

const disconnected = bootChat({ connected: false });
disconnected.input.value = "Send over HTTP";
disconnected.listeners["form:submit"]({ preventDefault() {} });
assert.equal(disconnected.fallbackCount(), 1);

const unavailable = bootChat({ socketAvailable: false });
unavailable.input.value = "Send without socket client";
unavailable.keydown({ key: "Enter" });
assert.equal(unavailable.fallbackCount(), 1);
assert.match(unavailable.status.textContent, /Offline/);

console.log("PASS: Enter sends over Socket.IO, Shift+Enter keeps a newline, and offline sends use the HTTP form.");
