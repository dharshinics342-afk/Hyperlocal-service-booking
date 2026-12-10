document.addEventListener("DOMContentLoaded", () => {
  const root = document.querySelector("[data-chat-root]");
  if (!root) return;

  const status = root.querySelector("[data-chat-connection]");
  const history = root.querySelector("[data-chat-history]");
  const form = root.querySelector("[data-chat-form]");
  const input = root.querySelector("[data-chat-input]");
  const sendButton = root.querySelector("[data-chat-send]");
  const error = root.querySelector("[data-chat-error]");
  const bookingId = root.dataset.bookingId;
  const currentUserId = Number(root.dataset.currentUserId);

  const setStatus = (text, connected) => {
    status.textContent = text;
    status.classList.toggle("is-connected", connected);
  };

  const showError = (message) => {
    error.textContent = message;
    error.hidden = !message;
  };

  const appendMessage = (message) => {
    if (history.querySelector(`[data-message-id="${message.id}"]`)) return;
    const emptyState = history.querySelector("[data-chat-empty]");
    if (emptyState) emptyState.remove();

    const item = document.createElement("li");
    item.className = "chat-message";
    item.dataset.messageId = String(message.id);
    if (Number(message.sender_id) === currentUserId) item.classList.add("chat-message-own");

    const author = document.createElement("span");
    author.className = "chat-message-author";
    author.textContent = Number(message.sender_id) === currentUserId ? "You" : message.sender_name;
    const body = document.createElement("p");
    body.textContent = message.message;
    const time = document.createElement("time");
    time.dataset.chatTime = "";
    time.dateTime = message.sent_at;
    time.textContent = formatTime(message.sent_at);
    item.append(author, body, time);
    history.append(item);
    history.scrollTop = history.scrollHeight;
  };

  const formatTime = (value) => {
    const parsed = new Date(value.includes("T") ? value : value.replace(" ", "T") + "Z");
    if (Number.isNaN(parsed.getTime())) return value;
    return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(parsed);
  };

  history.querySelectorAll("[data-chat-time]").forEach((time) => {
    time.textContent = formatTime(time.dateTime || time.getAttribute("datetime"));
  });
  history.scrollTop = history.scrollHeight;

  let socket = null;
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const message = input.value.trim();
    if (!message) {
      showError("Enter a message before sending.");
      input.focus();
      return;
    }
    if (message.length > 1000) {
      showError("Messages must be 1000 characters or fewer.");
      input.focus();
      return;
    }
    showError("");
    if (socket?.connected) {
      socket.emit("send_message", { message });
      input.value = "";
      input.focus();
      return;
    }
    // Preserve sending and server-side broadcasting if Socket.IO is still connecting or unavailable.
    form.submit();
  });

  input.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
    event.preventDefault();
    form.requestSubmit(sendButton);
  });

  if (!window.io) {
    setStatus("Offline · messages will send when submitted", false);
    return;
  }

  socket = window.io("/chat", { query: { booking_id: bookingId } });
  socket.on("connect", () => {
    setStatus("Connected", true);
    showError("");
  });
  socket.on("disconnect", () => setStatus("Reconnecting…", false));
  socket.on("connect_error", () => {
    setStatus("Offline · messages will send when submitted", false);
  });
  socket.on("new_message", appendMessage);
  socket.on("chat_error", (payload) => showError(payload?.error || "Your message could not be sent."));
});
