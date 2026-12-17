// Now playing: the house line, the dialled number and station, the transport, the house volume and
// the speakers. The same now-card and speaker list fill the tablet's right-hand column.
import { add, el, replace } from "../dom.js";
import { icon } from "../icons.js";
import { ago, language, plural, t } from "../i18n.js";
import { header, heart, mount, sayError, statusLine } from "../chrome.js";
import { follow, lastStatus, loadFavourites, loadShelves, loadStatus, shelfName, zonePlays } from "../house.js";
import { houseVolume, powerButton, stepButton } from "./controls.js";
import { soon } from "./overlay.js";
import { playStopButton } from "./play.js";

// Both are built once and then only painted: their buttons keep the press and the keyboard's focus
// they had when the next status arrives. A press is down and up, and a button exchanged in between
// gets neither.
let shown = null; // the Main screen's regions while it is on screen
let column = null; // the tablet's right-hand column, with the language it was built in

export async function renderMain() {
  const view = mount("main");
  const house = el("p", { class: "page-sub" });
  const regions = { now: el("div"), speakers: el("div", { class: "speaker-grid" }), library: el("p", { class: "muted small" }) };
  const line = statusLine();
  shown = { view, line, house, ...regions };
  const head = header(t("main.title"), house, powerButton("power"));
  add(view.root, head, regions.now, transport(), houseVolume(), speakersSection(regions.speakers), regions.library, line);
  if (lastStatus()) paintMain(lastStatus());
  await Promise.allSettled([loadFavourites(), loadShelves()]);
  await refreshStatus();
}

export async function refreshStatus() {
  try {
    await loadStatus();
    if (shown?.view.alive()) shown.line.textContent = "";
    if (column) column.line.textContent = "";
  } catch (error) {
    if (shown?.view.alive()) sayError(shown.line, error);
  }
}

// From here on every status read, and every answer that says more than the last one, is painted.
export function followHouse() {
  follow(document.body, (status) => {
    if (status) paintAll(status);
  });
}

function paintAll(status) {
  document.body.classList.toggle("house-on", status.house_on);
  document.body.classList.toggle("zone-plays", zonePlays(status));
  if (shown?.view.alive()) paintMain(status);
  paintColumn(status);
}

function paintMain(status) {
  shown.house.textContent = houseLine(status);
  replace(shown.now, nowCard(status, shown.line));
  replace(shown.speakers, status.speakers.map(speakerTile));
  shown.library.textContent = status.library && status.library.age_s !== null ? t("main.library", { when: ago(status.library.age_s) }) : t("main.noLibrary");
}

function houseLine(status) {
  if (!status.house_on) return t("main.houseOff");
  return plural("main.inGroupN", status.speakers.filter((one) => one.state === "in_multiroom").length);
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
    stepButton(-1),
    playStopButton(),
    stepButton(1),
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
function paintColumn(status) {
  if (column?.language !== language()) column = buildColumn();
  replace(column.now, nowCard(status, column.line));
  replace(column.speakers, status.speakers.map(speakerRow));
}

function buildColumn() {
  const regions = { now: el("div"), speakers: el("div", { class: "speaker-list" }), line: statusLine() };
  replace(
    document.getElementById("aside"),
    regions.now,
    transport(),
    houseVolume(),
    el("div", { class: "section-head" }, el("h2", { class: "section-title" }, t("main.speakers")), el("a", { class: "section-link", href: "#/speakers" }, t("main.manage"))),
    regions.speakers,
    regions.line,
  );
  return { language: language(), ...regions };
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
