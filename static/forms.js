document.querySelectorAll('input[name="phone"][pattern="[0-9]{10}"]').forEach((input) => {
  input.addEventListener("input", () => {
    const start = input.selectionStart;
    const beforeCursor = input.value.slice(0, start).replace(/[^0-9]/g, "").slice(0, 10);
    input.value = input.value.replace(/[^0-9]/g, "").slice(0, 10);
    input.setSelectionRange(beforeCursor.length, beforeCursor.length);
  });
});

document.querySelectorAll("[data-check-stock]").forEach((button) => {
  const form = button.closest("form");
  const message = form.querySelector("[data-stock-message]");
  const prompt = form.querySelector("[data-stock-prompt]");
  const start = form.querySelector('[name="start_date"]');
  const end = form.querySelector('[name="end_date"]');

  button.addEventListener("click", async () => {
    if (!start.value || !end.value || end.value < start.value) {
      message.textContent = button.dataset.invalid;
      return;
    }

    button.disabled = true;
    message.textContent = button.dataset.loading;
    try {
      const url = new URL(button.dataset.url, window.location.href);
      url.search = new URLSearchParams({
        start_date: start.value,
        end_date: end.value
      });
      const response = await fetch(url, {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
        cache: "no-store"
      });
      if (response.redirected || !response.headers.get("content-type")?.includes("application/json")) {
        throw new Error(button.dataset.failed);
      }
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || button.dataset.failed);

      form.querySelectorAll("[data-stock-available]").forEach((item) => {
        const quantity = result.available[item.dataset.stockAvailable];
        if (!Number.isInteger(quantity)) throw new Error(button.dataset.failed);
        item.textContent = button.dataset.availableTemplate.replace("{n}", quantity);
        item.hidden = false;
        item.style.color = quantity === 0 ? "var(--red)" : "var(--green)";
      });
      prompt.hidden = true;
      message.textContent = button.dataset.loaded;
    } catch (error) {
      message.textContent = error instanceof Error ? error.message : button.dataset.failed;
    } finally {
      button.disabled = false;
    }
  });
});

document.querySelectorAll("[data-password-toggle]").forEach((button) => {
  const input = document.getElementById(button.getAttribute("aria-controls"));
  if (!input || input.type !== "password") return;
  button.hidden = false;
  button.addEventListener("click", () => {
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    const label = show ? button.dataset.hide : button.dataset.show;
    button.setAttribute("aria-label", label);
    button.setAttribute("title", label);
    button.classList.toggle("is-visible", show);
    button.setAttribute("aria-pressed", String(show));
  });
});

document.querySelectorAll("[data-history-back]").forEach((link) => {
  const sameOriginReferrer = document.referrer.startsWith(`${window.location.origin}/`);
  if (!sameOriginReferrer || window.history.length <= 1) return;
  link.addEventListener("click", (event) => {
    event.preventDefault();
    window.history.back();
  });
});
