// Now playing: the house line, the dialled number and station, the transport, the house volume and
// the speakers. The same now-card and speaker list fill the tablet's right-hand column.
import { add, el, replace } from "../dom.js";
import { icon } from "../icons.js";
import { ago, plural, t } from "../i18n.js";
import { header, heart, mount, sayError, statusLine } from "../chrome.js";
import { lastStatus, loadFavourites, loadShelves, loadStatus, shelfName } from "../house.js";
import { soon } from "./overlay.js";

let shown = null; // the Main screen's regions while it is on screen

export async function renderMain() {
  const view = mount("main");
  const regions = { head: el("div"), now: el("div"), speakers: el("div", { class: "speaker-grid" }), library: el("p", { class: "muted small" }) };
  const line = statusLine();
  shown = { view, line, ...regions };
  add(view.root, regions.head, regions.now, transport(), houseVolume(), speakersSection(regions.speakers), regions.library, line);
  if (lastStatus()) paintMain(lastStatus());
  await Promise.allSettled([loadFavourites(), loadShelves()]);
  await refreshStatus();
}

export async function refreshStatus() {
  try {
    const status = await loadStatus();
    if (shown?.view.alive()) shown.line.textContent = "";
    paintAll(status);
  } catch (error) {
    if (shown?.view.alive()) sayError(shown.line, error);
  }
}

function paintAll(status) {
  document.body.classList.toggle("house-on", status.house_on);
  document.body.classList.toggle("zone-plays", zonePlays(status));
  if (shown?.view.alive()) paintMain(status);
  paintAside(status);
}

function paintMain(status) {
  replace(shown.head, header(t("main.title"), houseLine(status), soon({ class: "power", "aria-label": t("main.power") }, icon("power"))));
  replace(shown.now, nowCard(status, shown.line));
  replace(shown.speakers, status.speakers.map(speakerTile));
  shown.library.textContent = status.library && status.library.age_s !== null ? t("main.library", { when: ago(status.library.age_s) }) : t("main.noLibrary");
}

function houseLine(status) {
  if (!status.house_on) return t("main.houseOff");
  return plural("main.inGroupN", status.speakers.filter((one) => one.state === "in_multiroom").length);
}

/** Whether the zone is audible: the house is on and at least one box is in multiroom. A box on its
 * own plays its own channel, never the zone's, so it does not count. */
export function zonePlays(status) {
  return status.house_on && status.speakers.some((one) => one.state === "in_multiroom");
}

function nowLabel(status) {
  if (!status.house_on) return t("main.stopped");
  return t(zonePlays(status) ? "main.nowPlaying" : "main.selected");
}

export function nowCard(status, line) {
  const now = status.now;
  const name = now.name ?? t("main.nothing");
  return el(
    "section",
    { class: "now-card" },
    el("div", { class: "dial-box" }, el("span", { class: "dial-label" }, t("main.dial")), el("span", { class: "dial-number" }, now.number ?? "-")),
    el(
      "div",
      { class: "now-text" },
      el("span", { class: "now-label" }, nowLabel(status)),
      el("div", { class: "now-name-row" }, el("span", { class: "now-name" }, name), now.station && now.shelf ? heart(now.station, now.shelf, name, line) : null),
      el("span", { class: "now-meta" }, now.shelf ? shelfName(now.shelf) : ""),
    ),
  );
}

function transport() {
  return el(
    "div",
    { class: "transport" },
    soon({ class: "step", "aria-label": t("main.prev") }, icon("prev")),
    soon({ class: "play-stop", "aria-label": t("main.playStop") }, icon("stop"), icon("play")),
    soon({ class: "step", "aria-label": t("main.next") }, icon("next")),
  );
}

function houseVolume() {
  return el(
    "section",
    { class: "card volume-card" },
    el("div", { class: "card-head" }, el("h2", { class: "card-title" }, t("main.houseVolume")), el("span", { class: "volume-value" }, "-")),
    el(
      "div",
      { class: "volume-row" },
      soon({ class: "volume-step", "aria-label": t("main.volDown") }, "\u2212"),
      el("div", { class: "volume-track" }),
      soon({ class: "volume-step", "aria-label": t("main.volUp") }, "+"),
    ),
    el("p", { class: "muted small" }, t("main.volNote")),
  );
}

function speakersSection(grid) {
  return el(
    "section",
    { class: "speakers-section" },
    el("div", { class: "section-head" }, el("h2", { class: "section-title" }, t("main.speakers")), el("a", { class: "section-link", href: "#/speakers" }, t("main.manage"))),
    grid,
  );
}

function speakerTile(speaker) {
  return el(
    "a",
    { class: "speaker-tile", href: "#/speakers" },
    el("span", { class: `state-dot state-${speaker.state}` }),
    el("span", { class: "speaker-text" }, el("span", { class: "speaker-name" }, speaker.name), el("span", { class: "speaker-state" }, t(`speakers.state.${speaker.state}`))),
  );
}

// The tablet's right-hand column: hidden by the stylesheet on a phone, and on the Main screen,
// whose own body already shows all of it.
function paintAside(status) {
  const aside = document.getElementById("aside");
  const line = statusLine();
  replace(
    aside,
    nowCard(status, line),
    transport(),
    houseVolume(),
    el("div", { class: "section-head" }, el("h2", { class: "section-title" }, t("main.speakers")), el("a", { class: "section-link", href: "#/speakers" }, t("main.manage"))),
    el("div", { class: "speaker-list" }, status.speakers.map(speakerRow)),
    line,
  );
}

function speakerRow(speaker) {
  return el(
    "div",
    { class: `speaker-row state-${speaker.state}` },
    el("span", { class: "speaker-text" }, el("span", { class: "speaker-name" }, speaker.name), el("span", { class: "speaker-state" }, t(`speakers.state.${speaker.state}`))),
    soon({ class: "mini", "aria-label": t("speakers.down", { name: speaker.name }) }, "\u2212"),
    soon({ class: "mini", "aria-label": t("speakers.up", { name: speaker.name }) }, "+"),
    soon({ class: "mini group", "aria-label": t(speaker.state === "in_multiroom" ? "speakers.leave" : "speakers.join", { name: speaker.name }) }, icon("group")),
    soon({ class: "mini", "aria-label": t("speakers.power", { name: speaker.name }) }, icon("power")),
  );
}
