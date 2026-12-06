// Script-writing prompt box (home page, tests page, and selected screenwriting skill pages):
// carries the one-sentence idea to write.shortdramaskills.com in the URL hash (#idea=...)
// so it is never sent to any server; the destination site pre-fills the input without auto-starting.
// Without JS, the form still passes `from` (and `lang`) and the fallback link beside the button works.
for (const form of document.querySelectorAll("form[data-write]")) {
  const box = form.querySelector("textarea");
  const go = () => {
    const text = box.value.trim();
    if (!text) {
      box.focus();
      return;
    }
    const query = new URLSearchParams(new FormData(form)).toString();
    window.location.href = `${form.action}?${query}#idea=${encodeURIComponent(text)}`;
  };
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    go();
  });
  // Submit on Enter; Shift+Enter inserts a newline; ignore IME composition Enter events.
  box.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      go();
    }
  });
}
