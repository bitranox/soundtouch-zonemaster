// The frame every screen shares: the screen's own root, its header and status line, the language
// chip, the heart, and the bottom bar (phone) or the rail (tablet).
import { el, replace } from "./dom.js";
import { icon } from "./icons.js";
import { language, nextLanguage, t, use } from "./i18n.js";
import { beingStarred, follow, isFavourite, toggleFavourite } from "./house.js";
import { oncePerDoubleTap } from "./press.js";
import { hide as hideToast } from "./toast.js";
import { powerButton } from "./views/controls.js";
import { soon } from "./views/overlay.js";

const TAB_OF_SCREEN = { main: "main", speakers: "speakers" };

// A fresh root for screen ``name``; ``alive()`` turns false once another screen replaced it, so an
// answer that arrives late never paints over the screen the person moved on to. A "Not integrated
// yet" notice belongs to the button pressed on the screen being left, so it goes with that screen.
export function mount(name) {
  hideToast();
  document.body.dataset.screen = name;
  const root = el("div", { class: `view view-${name}` });
  replace(document.getElementById("app"), root);
  paintChrome();
  window.scrollTo(0, 0);
  return { root, alive: () => root.isConnected };
}

export function langChip() {
  return el("button", { type: "button", class: "chip-lang", "aria-label": t("lang.label"), onclick: switchLanguage }, language().toUpperCase());
}

async function switchLanguage() {
  await use(nextLanguage());
  document.dispatchEvent(new Event("languagechange"));
}

// ``sub`` is a text, or an element whose text its maker keeps up to date.
export function header(title, sub = null, ...after) {
  return el(
    "header",
    { class: "page-head" },
    el("div", { class: "page-head-text" }, el("h1", { class: "page-title" }, title), sub && (sub instanceof Node ? sub : el("p", { class: "page-sub" }, sub))),
    langChip(),
    ...after,
  );
}

export function backHeader() {
  return el(
    "div",
    { class: "back-row" },
    el("a", { class: "back-link", href: "#/browse" }, icon("back"), t("nav.browse")),
    langChip(),
  );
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
// at that moment. While the house has not answered it is busy and not disabled, because a browser
// takes the keyboard's focus away from a button it disables.
export function heart(marks, line) {
  let marked = null;
  const press = oncePerDoubleTap(async () => {
    try {
      await toggleFavourite(marked.station, marked.shelf);
      line.textContent = "";
    } catch (error) {
      sayError(line, error);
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
    button.setAttribute("aria-busy", beingStarred(marked.station, marked.shelf) ? "true" : "false");
  });
  return button;
}

function tab(href, name, iconName, label) {
  const active = TAB_OF_SCREEN[document.body.dataset.screen] ?? "browse";
  return el("a", { class: "tab", href, "aria-current": active === name ? "page" : false }, icon(iconName), el("span", {}, label));
}

export function paintChrome() {
  replace(
    document.getElementById("tabs"),
    tab("#/", "main", "radio", t("nav.playing")),
    tab("#/browse", "browse", "grid", t("nav.browse")),
    tab("#/speakers", "speakers", "speaker", t("nav.speakers")),
  );
  replace(
    document.getElementById("rail"),
    powerButton("power power-rail"),
    tab("#/", "main", "radio", t("nav.playing")),
    tab("#/browse", "browse", "grid", t("nav.browse")),
    soon({ class: "tab tab-books" }, icon("book"), el("span", {}, t("nav.books"))),
    soon({ class: "tab tab-phone" }, icon("phone"), el("span", {}, t("nav.phone"))),
    el("div", { class: "rail-lang" }, langChip()),
  );
}
