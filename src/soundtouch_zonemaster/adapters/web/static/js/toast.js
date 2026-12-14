// "Not integrated yet": above the bottom bar, polite, 2.5 s, a tap hides it, a second press restarts it.
// The live region (#toast, role="status") stays in the page the whole time and only its content
// comes and goes: a region that is itself shown and hidden is not announced reliably.
import { el, replace } from "./dom.js";
import { t } from "./i18n.js";
import { icon } from "./icons.js";

const SHOW_MS = 2500;
let timer = null;
let showing = 0; // which press the region belongs to; a hide in between wins over a late frame

export function notIntegrated() {
  const region = document.getElementById("toast");
  clearTimeout(timer);
  const mine = ++showing;
  replace(region); // an emptied region announces the same text again on a second press
  const card = el(
    "div",
    { class: "toast" },
    el("span", { class: "toast-icon" }, icon("tool")),
    el("span", { class: "toast-text" }, el("span", { class: "toast-head" }, t("toast.notIntegrated")), el("span", { class: "toast-sub" }, t("toast.sub"))),
  );
  requestAnimationFrame(() => {
    if (mine === showing) replace(region, card);
  }); // a fresh node restarts the entry animation
  timer = setTimeout(hide, SHOW_MS);
}

export function hide() {
  clearTimeout(timer);
  showing += 1;
  replace(document.getElementById("toast"));
}

export function wireToast() {
  document.getElementById("toast").addEventListener("click", hide);
}
