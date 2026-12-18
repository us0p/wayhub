// Small progressive enhancements (no inline scripts: the CSP forbids them, D37).

// Interview composer: on a computer Enter sends the message and Shift+Enter adds a line. On a
// phone (touch screen) Enter always adds a line and only the send button sends.
const touchScreen = window.matchMedia("(pointer: coarse)");
document.addEventListener("keydown", (event) => {
  const target = event.target;
  if (target.id !== "texto" || event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  const attached = document.getElementById("anexo")?.value;
  if (touchScreen.matches || target.disabled || !(target.value.trim() || attached)) return;
  const button = target.closest("#composer")?.querySelector("[data-send]");
  if (!button || button.disabled) return;
  event.preventDefault();
  button.click();
});

// Help tooltips (`.tip`, templates/components/ui.html): Escape closes the one in focus.
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && document.activeElement?.classList.contains("tip")) {
    document.activeElement.blur();
  }
});

// Interview attachments (D92): a paste that would push the message past the field's limit
// becomes an attachment chip instead of being cut, so a whole CV or LinkedIn section can be
// sent; the user can still type a short message next to it. One per message. The strings
// come from #attachment's data attributes (templates/components/chat.html).
const formatNumber = (n) => n.toLocaleString("pt-BR");
const attachmentError = (box, message) => {
  const error = box.querySelector("[data-attachment-error]");
  error.textContent = message || "";
  error.classList.toggle("hidden", !message);
};
const setAttachment = (box, text) => {
  const field = box.querySelector("#anexo");
  field.value = text;
  box.hidden = !text;
  if (!text) return;
  const parts = Number(box.dataset.charsPerMessage) || 4000;
  const cost = Math.ceil(text.length / parts);
  const costText =
    cost === 1 ? box.dataset.costOne : box.dataset.costMany.replace("{n}", formatNumber(cost));
  box.querySelector("[data-attachment-label]").textContent =
    `${box.dataset.label.replace("{n}", formatNumber(text.length))} · ${costText}`;
};
document.addEventListener("paste", (event) => {
  const field = event.target;
  const box = document.getElementById("attachment");
  if (field.id !== "texto" || !box || field.disabled) return;
  const pasted = event.clipboardData?.getData("text/plain") ?? "";
  const kept = field.value.length - (field.selectionEnd - field.selectionStart);
  if (kept + pasted.length <= field.maxLength) return; // fits: a normal paste
  event.preventDefault();
  if (box.querySelector("#anexo").value) {
    box.hidden = false;
    attachmentError(box, box.dataset.onlyOne);
  } else if (pasted.trim().length > Number(box.dataset.max)) {
    box.hidden = false;
    attachmentError(box, box.dataset.tooLong);
  } else {
    attachmentError(box, "");
    setAttachment(box, pasted.trim());
  }
});
document.addEventListener("click", (event) => {
  if (!event.target.closest("[data-attachment-remove]")) return;
  const box = document.getElementById("attachment");
  attachmentError(box, "");
  setAttachment(box, "");
  document.getElementById("texto")?.focus();
});

// The message's character counter: shown near the limit, so the field's maxlength never cuts
// a typed message without the user seeing it.
const COUNTER_FROM = 0.9;
document.addEventListener("input", (event) => {
  const field = event.target;
  const counter = field.id === "texto" && document.getElementById("texto-counter");
  if (!counter) return;
  const near = field.value.length >= field.maxLength * COUNTER_FROM;
  counter.classList.toggle("invisible", !near);
  const full = field.value.length >= field.maxLength;
  counter.classList.toggle("text-danger", full);
  counter.classList.toggle("text-taupe-strong", !full);
  counter.textContent = near
    ? counter.dataset.template.replace("{n}", formatNumber(field.value.length))
    : "";
});

// Confirmation modal: a button with data-confirm="message" opens it; "yes" fires the button's
// `confirmed` event, which its hx-trigger listens for.
let pendingConfirm = null;
document.addEventListener("click", (event) => {
  const dialog = document.getElementById("confirm-dialog");
  if (!dialog) return;
  const trigger = event.target.closest("[data-confirm]");
  if (trigger) {
    pendingConfirm = trigger;
    dialog.querySelector("[data-confirm-message]").textContent = trigger.dataset.confirm;
    dialog.showModal();
  } else if (event.target.closest("[data-confirm-yes]")) {
    dialog.close();
    if (pendingConfirm) window.htmx.trigger(pendingConfirm, "confirmed");
    pendingConfirm = null;
  } else if (event.target === dialog || event.target.closest("[data-confirm-no]")) {
    dialog.close();
    pendingConfirm = null;
  }
});

// A dialog marked data-auto-open opens as soon as htmx swaps it in (e.g. the interview's end).
document.body.addEventListener("htmx:load", (event) => {
  const root = event.target;
  const dialog = root.matches?.("dialog[data-auto-open]")
    ? root
    : root.querySelector?.("dialog[data-auto-open]");
  if (dialog && !dialog.open) dialog.showModal();
});

// Toast: a passing message in #toast (pointer-events: none, so it never gets in the way).
// Each message stays at least MIN_TOAST_SECONDS; a newer one waits its turn (only the latest
// of the waiting ones is kept) so a quick "reconnected" never hides "reconnecting" at once.
const MIN_TOAST_SECONDS = 3;
let toastTimer = null;
let toastFreeAt = 0;
let toastNext = null;
const paintToast = ({ message, seconds }) => {
  const toast = document.getElementById("toast");
  if (!toast) return;
  toast.textContent = message;
  toast.hidden = false;
  const shown = Math.max(seconds, MIN_TOAST_SECONDS);
  toastFreeAt = Date.now() + MIN_TOAST_SECONDS * 1000;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    toast.hidden = true;
    toastNext = null;
  }, shown * 1000);
};
window.showToast = (message, seconds = 4) => {
  const wait = toastFreeAt - Date.now();
  toastNext = { message, seconds };
  if (wait <= 0) return paintToast(toastNext);
  setTimeout(() => {
    if (toastNext?.message === message) paintToast(toastNext);
  }, wait);
};
document.addEventListener("DOMContentLoaded", () => {
  const message = document.getElementById("toast")?.dataset.show;
  if (message) window.showToast(message, 7);
});

// File inputs with data-file-list="<ul id>" list the chosen files' names (the input is hidden
// behind a styled label). textContent only: names are never parsed as HTML.
document.addEventListener("change", (event) => {
  const input = event.target;
  const list = input.dataset?.fileList && document.getElementById(input.dataset.fileList);
  if (!list) return;
  list.replaceChildren(
    ...[...input.files].map((file) => {
      const item = document.createElement("li");
      item.textContent = `📎 ${file.name}`;
      return item;
    }),
  );
});

// Daily charts (admin cost and error pages, D105): a bubble for the day under the mouse, under a
// tap, or reached with the arrow keys, in place of the browser's slow native <title> bubble. The
// figures are on each bar's data-* attributes, already formatted (and translated) by the server;
// this only places and fills the bubble. Without JavaScript the <title> stays as the fallback.
const dayName = new Intl.DateTimeFormat("pt-BR", {
  weekday: "long", day: "numeric", month: "long", year: "numeric", timeZone: "UTC",
});
function initChart(root) {
  const svg = root.querySelector("svg");
  const tip = root.querySelector("[data-chart-tip]");
  const live = root.querySelector("[data-chart-live]");
  const rowTemplate = root.querySelector("template[data-chart-row]");
  const box = tip.parentElement; // the positioned box that holds the bars and the bubble
  const hits = [...svg.querySelectorAll(".hit")];
  const cols = [...svg.querySelectorAll(".col")];
  const peak = Number(root.dataset.peak) || 1;
  svg.querySelectorAll("title").forEach((title) => title.remove());
  let current = -1;

  const hide = () => {
    delete tip.dataset.open;
    delete svg.dataset.active;
    hits.forEach((hit) => hit.classList.remove("on"));
    cols.forEach((col) => col.classList.remove("on"));
    current = -1;
  };

  const show = (index, announce = false) => {
    const i = Math.max(0, Math.min(hits.length - 1, index));
    const hit = hits[i];
    current = i;
    hits.forEach((other, n) => other.classList.toggle("on", n === i));
    cols.forEach((col, n) => col.classList.toggle("on", n === i));
    svg.dataset.active = "";

    const value = Number(hit.dataset.value);
    const name = dayName.format(new Date(`${hit.dataset.day}T00:00:00Z`));
    const day = name.charAt(0).toUpperCase() + name.slice(1); // "sexta-feira, 27 de ..." -> "Sexta-feira, ..."
    const share = Math.round((value / peak) * 100);
    tip.querySelector("[data-tip-day]").textContent = day;
    tip.querySelector("[data-tip-value]").textContent = hit.dataset.text;
    tip.querySelector("[data-tip-share]").style.scale = `${value ? Math.max(share, 3) / 100 : 0} 1`;
    tip.querySelector("[data-tip-share-text]").textContent = value
      ? root.dataset.share.replace("{p}", share)
      : root.dataset.empty;
    const list = tip.querySelector("[data-tip-rows]");
    const rows = value ? JSON.parse(hit.dataset.rows) : [];
    list.replaceChildren(
      ...rows.map(([label, text, tone]) => {
        const row = rowTemplate.content.firstElementChild.cloneNode(true);
        row.querySelector("dt").textContent = label;
        row.querySelector("dd").textContent = text;
        if (tone) row.dataset.tone = tone;
        return row;
      }),
    );
    list.hidden = rows.length === 0;
    if (announce) live.textContent = `${day}: ${hit.dataset.text}`; // for a screen reader (keyboard use)

    // Beside the day, on the side with more room, so it never covers the bar it describes.
    tip.dataset.open = "";
    const area = box.getBoundingClientRect();
    const bar = hit.getBoundingClientRect();
    const middle = bar.left + bar.width / 2 - area.left;
    const gap = 10;
    const narrow = area.width < 420; // a phone: beside the day there is no room, so go above the chart
    const left = narrow
      ? middle - tip.offsetWidth / 2
      : middle < area.width / 2 ? middle + bar.width / 2 + gap : middle - bar.width / 2 - gap - tip.offsetWidth;
    tip.style.left = `${Math.max(0, Math.min(area.width - tip.offsetWidth, left))}px`;
    tip.style.top = narrow ? `${-tip.offsetHeight - gap}px` : "0px";
  };

  hits.forEach((hit, i) => {
    hit.addEventListener("pointerover", (event) => event.pointerType !== "touch" && show(i));
    hit.addEventListener("click", () => show(i, true)); // a tap, which has no hover to leave
  });
  svg.addEventListener("pointerleave", (event) => event.pointerType !== "touch" && hide());
  document.addEventListener("pointerdown", (event) => {
    if (current >= 0 && !root.contains(event.target)) hide();
  });
  root.addEventListener("focus", () => current < 0 && show(hits.length - 1, true));
  root.addEventListener("blur", hide);
  root.addEventListener("keydown", (event) => {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (step) show((current < 0 ? hits.length - 1 : current) + step, true);
    else if (event.key === "Home") show(0, true);
    else if (event.key === "End") show(hits.length - 1, true);
    else if (event.key === "Escape") hide();
    else return;
    event.preventDefault();
  });
}
document.querySelectorAll("[data-chart]").forEach(initChart);

// Admin pill pickers (D106): the dark pill glides to the new choice on the design system's spring
// (`--spring`, input.css) instead of one button going out and the other coming on.
// - Period picker: the figures below it are swapped in place (fetch the same URL, replace
//   [data-period-body], push the URL), so the pill really moves and nothing reloads. If anything
//   fails it navigates to the URL as a plain link would.
// - Section tabs are separate pages: a browser that animates navigation (CSSViewTransitionRule)
//   moves the pill from CSS; for the others the pill glides here and the page loads on arrival.
// A click with a modifier key (new tab) and reduced motion navigate as usual.
const slidesNatively = "CSSViewTransitionRule" in window;
const PILL_ON = ["bg-ink", "text-cream", "shadow-sm"];
const PILL_OFF = ["text-taupe-strong", "hover:text-ink"];
const SPRING_MS = 450;
let periodPushed = false;

// A pill under `from` that glides to `to`; `done` resolves when it arrives.
function glidePill(nav, from, to) {
  const frame = (el) => ({
    left: `${el.offsetLeft}px`, top: `${el.offsetTop}px`,
    width: `${el.offsetWidth}px`, height: `${el.offsetHeight}px`,
  });
  const pill = document.createElement("span");
  pill.className = "pill-slider";
  pill.setAttribute("aria-hidden", "true");
  Object.assign(pill.style, frame(from));
  nav.prepend(pill);
  nav.classList.add("pill-moving");
  to.classList.add("pill-target");
  const spring = getComputedStyle(document.documentElement).getPropertyValue("--spring").trim();
  const glide = pill.animate([frame(from), frame(to)], {
    duration: SPRING_MS, easing: spring || "cubic-bezier(.2, .7, .2, 1)", fill: "forwards",
  });
  return { pill, done: glide.finished.catch(() => {}) };
}

function resetPill() {
  document.querySelectorAll("[data-pill-nav].pill-moving").forEach((nav) => {
    nav.classList.remove("pill-moving");
    nav.querySelector(".pill-slider")?.remove();
    nav.querySelector(".pill-target")?.classList.remove("pill-target");
  });
}
window.addEventListener("pageshow", (event) => event.persisted && resetPill()); // back button
window.addEventListener("popstate", () => periodPushed && window.location.reload());

async function changePeriod(nav, link) {
  const current = nav.querySelector('[aria-current="page"]');
  const body = document.querySelector("[data-period-body]");
  nav.dataset.busy = "";
  body.classList.add("period-busy");
  const { pill, done } = glidePill(nav, current, link);
  const page = fetch(link.href, { headers: { Accept: "text/html" }, credentials: "same-origin" }).then((r) => {
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.text();
  });
  try {
    const [html] = await Promise.all([page, done]);
    const next = new DOMParser().parseFromString(html, "text/html").querySelector("[data-period-body]");
    if (!next) throw new Error("no period body");
    current.removeAttribute("aria-current");
    current.classList.remove(...PILL_ON);
    current.classList.add(...PILL_OFF);
    link.setAttribute("aria-current", "page");
    link.classList.remove(...PILL_OFF, "pill-target");
    link.classList.add(...PILL_ON);
    body.replaceWith(next);
    next.classList.add("period-enter");
    window.history.pushState(null, "", link.href);
    periodPushed = true;
    next.querySelectorAll("[data-chart]").forEach(initChart);
  } catch {
    window.location.href = link.href;
  } finally {
    pill.remove();
    nav.classList.remove("pill-moving");
    delete nav.dataset.busy;
  }
}

document.addEventListener("click", (event) => {
  if (event.defaultPrevented || event.button !== 0) return;
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const link = event.target.closest?.("[data-pill-nav] a:not([aria-current])");
  if (!link || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const nav = link.closest("[data-pill-nav]");
  if (nav.dataset.busy !== undefined || nav.classList.contains("pill-moving")) {
    event.preventDefault(); // a glide is under way: ignore the extra click
    return;
  }
  if (nav.dataset.pillNav === "period" && document.querySelector("[data-period-body]")) {
    event.preventDefault();
    changePeriod(nav, link);
    return;
  }
  const current = nav.querySelector('[aria-current="page"]');
  if (slidesNatively || !current) return;
  event.preventDefault();
  glidePill(nav, current, link).done.then(() => { window.location.href = link.href; });
});
