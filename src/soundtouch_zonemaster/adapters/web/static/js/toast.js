// The notice above the bottom bar: "Not integrated yet", or what the house is doing for a tap and
// what came of it. Polite, gone after a few seconds, a tap hides it, the next one replaces it.
// The live region (#toast, role="status") stays in the page the whole time and only its content
// comes and goes: a region that is itself shown and hidden is not announced reliably.
import { el, replace } from "./dom.js";
import { t } from "./i18n.js";
import { icon } from "./icons.js";

const SHOW_MS = 2500;
const READ_MS = 5000; // an answer is a sentence or two, and what a person tapped for
let timer = null;
let showing = 0; // which press the region belongs to; a hide in between wins over a late frame

export function notIntegrated() {
  const card = el(
    "div",
    { class: "toast" },
    el("span", { class: "toast-icon" }, icon("tool")),
    el("span", { class: "toast-text" }, el("span", { class: "toast-head" }, t("toast.notIntegrated")), el("span", { class: "toast-sub" }, t("toast.sub"))),
  );
  put(card, SHOW_MS);
}

// ``stay`` keeps the text until the next one: what the house is still doing has no time of its own.
// Gives what takes this text down again; it leaves one said since alone.
export function say(text, { stay = false } = {}) {
  return put(el("div", { class: "toast" }, el("span", { class: "toast-text" }, el("span", { class: "toast-head" }, text))), stay ? null : READ_MS);
}

export function sayFailure(error) {
  say(t(`error.${error && error.code ? error.code : "unavailable"}`));
}

function put(card, ms) {
  const region = document.getElementById("toast");
  clearTimeout(timer);
  const mine = ++showing;
  replace(region); // an emptied region announces the same text again on a second press
  requestAnimationFrame(() => {
    if (mine === showing) replace(region, card);
  }); // a fresh node restarts the entry animation
  if (ms !== null) timer = setTimeout(hide, ms);
  return () => {
    if (mine === showing) hide();
  };
}

export function hide() {
  clearTimeout(timer);
  showing += 1;
  replace(document.getElementById("toast"));
}

export function wireToast() {
  document.getElementById("toast").addEventListener("click", hide);
}
