document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll("[data-timezone-form]").forEach((form) => {
    const inputs = form.querySelectorAll("[data-local-input]");
    const updateOffset = (input) => {
      const target = document.getElementById(input.dataset.offsetTarget);
      if (target && input.value) {
        target.value = String(new Date(input.value).getTimezoneOffset());
      }
    };
    inputs.forEach((input) => {
      input.addEventListener("change", () => updateOffset(input));
      updateOffset(input);
    });
    form.addEventListener("submit", () => inputs.forEach(updateOffset));
  });

  document.querySelectorAll("[data-local-range]").forEach((element) => {
    const start = new Date(element.dataset.start);
    const end = new Date(element.dataset.end);
    const dateOptions = { weekday: "short", month: "short", day: "numeric" };
    const timeOptions = { hour: "numeric", minute: "2-digit" };
    element.textContent = `${start.toLocaleTimeString([], timeOptions)} – ${end.toLocaleTimeString([], timeOptions)}`;
    const date = element.parentElement.querySelector("[data-local-date]");
    if (date) date.textContent = start.toLocaleDateString([], dateOptions);
  });
});
