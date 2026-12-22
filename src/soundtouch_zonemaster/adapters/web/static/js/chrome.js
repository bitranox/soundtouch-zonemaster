// The frame every screen shares: the screen's own root, its header and status line, the heart, the
// way into the settings, and the bottom bar (phone) or the rail (tablet).
import { el, paintBusy, replace } from "./dom.js";
import { icon } from "./icons.js";
import { t } from "./i18n.js";
import { beingStarred, follow, isFavourite, toggleFavourite } from "./house.js";
import { oncePerDoubleTap } from "./press.js";
import { hide as hideToast, sayFailure } from "./toast.js";
import { powerButton } from "./views/controls.js";
import { soon } from "./views/overlay.js";

// The bottom bar's tabs, in its order; a swipe across a phone's screen goes through them the same way.
// The settings belong to no tab; every other screen that is not one of these belongs to the browse tab.
export const TABS = [
  { name: "main", href: "#/", icon: "radio", label: "nav.playing" },
  { name: "browse", href: "#/browse", icon: "grid", label: "nav.browse" },
  { name: "speakers", href: "#/speakers", icon: "speaker", label: "nav.speakers" },
];

export function tabOf(screen) {
  if (screen === "settings") return null;
  return TABS.some((one) => one.name === screen) ? screen : "browse";
}

let entering = null; // the side the next screen comes in from, after a swipe

/** The next screen mounted comes in from ``side`` ("left" or "right"), as the finger moved it. */
export function enterFrom(side) {
  entering = side;
}

// A fresh root for screen ``name``; ``alive()`` turns false once another screen replaced it, so an
// answer that arrives late never paints over the screen the person moved on to. A "Not integrated
// yet" notice belongs to the button pressed on the screen being left, so it goes with that screen.
export function mount(name) {
  hideToast();
  document.body.dataset.screen = name;
  const root = el("div", { class: entering ? `view view-${name} enter-from-${entering}` : `view view-${name}` });
  entering = null;
  replace(document.getElementById("app"), root);
  paintChrome();
  window.scrollTo(0, 0);
  return { root, alive: () => root.isConnected };
}

export function settingsButton() {
  const here = document.body.dataset.screen === "settings";
  return el("a", { class: "settings-button", href: "#/settings", "aria-label": t("settings.title"), "aria-current": here ? "page" : false }, icon("tune"));
}

// ``sub`` is a text, or an element whose text its maker keeps up to date.
export function header(title, sub = null, ...after) {
  return el(
    "header",
    { class: "page-head" },
    el("div", { class: "page-head-text" }, el("h1", { class: "page-title" }, title), sub && (sub instanceof Node ? sub : el("p", { class: "page-sub" }, sub))),
    ...after,
  );
}

export function backHeader(href = "#/browse", label = t("nav.browse")) {
  return el("div", { class: "back-row" }, el("a", { class: "back-link", href }, icon("back"), label));
}

// The screen's status line: one polite live region whose text is a request's failure, never its raw code.
export function statusLine() {
  return el("p", { class: "status-line", role: "status", "aria-live": "polite" });
}

export function sayError(line, error) {
  line.textContent = t(`error.${error && error.code ? error.code : "unavailable"}`);
}

// The star button of one station. ``marks(status)`` names the station it stands beside as
// {station, shelf, name}, or null while there is none to star. A press acts on the station it names
// at that moment. A refusal is said in the notice, because the heart may be far from the screen's
// status line. With a spinner it is busy and not disabled until the house has answered, because a
// browser takes the keyboard's focus away from a button it disables.
export function heart(marks) {
  let marked = null;
  const press = oncePerDoubleTap(async () => {
    try {
      await toggleFavourite(marked.station, marked.shelf);
    } catch (error) {
      sayFailure(error);
    }
  });
  const button = el("button", { type: "button", class: "heart", onclick: press }, icon("heart"));
  follow(button, (status) => {
    marked = marks(status);
    button.hidden = marked === null;
    if (marked === null) return;
    const on = isFavourite(marked.station, marked.shelf);
    button.setAttribute("aria-pressed", on ? "true" : "false");
    button.setAttribute("aria-label", t(on ? "fav.remove" : "fav.add", { name: marked.name }));
    paintBusy(button, beingStarred(marked.station, marked.shelf));
  });
  return button;
}

function tab({ href, name, icon: iconName, label }) {
  const active = tabOf(document.body.dataset.screen);
  return el("a", { class: "tab", href, "aria-current": active === name ? "page" : false }, icon(iconName), el("span", {}, t(label)));
}

export function paintChrome() {
  replace(document.getElementById("tabs"), ...TABS.map(tab));
  // The tablet shows the speakers in its own column, so its rail leads to the other two tabs only.
  replace(
    document.getElementById("rail"),
    powerButton("power power-rail"),
    ...TABS.filter((one) => one.name !== "speakers").map(tab),
    soon({ class: "tab tab-books" }, icon("book"), el("span", {}, t("nav.books"))),
    soon({ class: "tab tab-phone" }, icon("phone"), el("span", {}, t("nav.phone"))),
    el("div", { class: "rail-settings" }, settingsButton()),
  );
}
