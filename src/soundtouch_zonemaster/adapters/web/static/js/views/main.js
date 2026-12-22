// Now playing: the house line, the dialled number and station, the transport, the house volume and
// the speakers. The same now-card and speaker list fill the tablet's right-hand column.
import { add, el, paintBusy, replace } from "../dom.js";
import { icon } from "../icons.js";
import { ago, language, plural, t } from "../i18n.js";
import { header, heart, mount, sayError, settingsButton, statusLine } from "../chrome.js";
import { follow, lastStatus, loadFavourites, loadShelves, loadStatus, shelfName, zonePlays } from "../house.js";
import { houseVolume, powerButton, stepButton } from "./controls.js";
import { oncePerDoubleTap, tapOrHold } from "../press.js";
import { spinning } from "../pressmode.js";
import { playStopButton } from "./play.js";
import { turning, volumeKey } from "../turns.js";
import { eachSpeaker, paintPower, paintState, putSpeaker, showWhile, speakerSpins, stateWords, switchSpeaker, turnSpeaker } from "./speakers.js";

// Both are built once and then only painted: whatever a person can press in them keeps the press and
// the keyboard's focus it had when the next status arrives. A press is down and up, and a button or
// a link exchanged in between gets neither.
let shown = null; // the Main screen's regions while it is on screen
let column = null; // the tablet's right-hand column, with the language it was built in

export async function renderMain() {
  const view = mount("main");
  const house = el("p", { class: "page-sub" });
  const library = el("p", { class: "muted small" });
  const line = statusLine();
  shown = { view, line, house, library };
  const head = header(t("main.title"), house, settingsButton(), powerButton("power"));
  add(view.root, head, nowCard(), transport(), houseVolume(), speakersSection(eachSpeaker({ class: "speaker-grid" }, speakerTile)), library, line);
  if (lastStatus()) paintMain(lastStatus());
  await Promise.allSettled([loadFavourites(), loadShelves()]);
  await refreshStatus();
}

/** Reads the status; a failure is said in the status line and given back, null when there was none. */
export async function refreshStatus() {
  try {
    await loadStatus();
    if (shown?.view.alive()) shown.line.textContent = "";
    if (column) column.line.textContent = "";
    return null;
  } catch (error) {
    if (shown?.view.alive()) sayError(shown.line, error);
    return error;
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
  document.body.classList.toggle("press-spinner", spinning()); // how the stylesheet shows a busy button
  if (shown?.view.alive()) paintMain(status);
  if (column?.language !== language()) column = buildColumn();
}

function paintMain(status) {
  shown.house.textContent = houseLine(status);
  shown.library.textContent = status.library && status.library.age_s !== null ? t("main.library", { when: ago(status.library.age_s) }) : t("main.noLibrary");
}

function houseLine(status) {
  if (!status.house_on) return t("main.houseOff");
  return plural("main.inGroupN", status.speakers.filter((one) => one.state === "in_multiroom").length);
}

function nowLabel(status) {
  if (!status.house_on) return t("main.stopped");
  if (status.asking) return t("main.asking"); // the name beside it is still the station before
  if (status.paused) return t("main.paused");
  return t(zonePlays(status) ? "main.nowPlaying" : "main.selected");
}

// What the house is on, with the heart of a library station. Nothing is shown before the first status.
function nowCard() {
  const number = el("span", { class: "dial-number" });
  const label = el("span", { class: "now-label" });
  const name = el("span", { class: "now-name" });
  const meta = el("span", { class: "now-meta" });
  const card = el(
    "section",
    { class: "now-card" },
    el("div", { class: "dial-box" }, el("span", { class: "dial-label" }, t("main.dial")), number),
    el("div", { class: "now-text" }, label, el("div", { class: "now-name-row" }, name, heart(stationOn)), meta),
  );
  follow(card, (status) => {
    card.hidden = status === null;
    if (status === null) return;
    const now = status.now;
    number.textContent = now.number ?? "-";
    label.textContent = nowLabel(status);
    name.textContent = nameOn(now);
    meta.textContent = now.shelf ? shelfName(now.shelf) : "";
  });
  return card;
}

function nameOn(now) {
  return now.name ?? t("main.nothing");
}

// The library station the house is on, which is all a heart can mark; null for an own channel.
function stationOn(status) {
  const now = status?.now;
  return now?.station && now.shelf ? { station: now.station, shelf: now.shelf, name: nameOn(now) } : null;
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
    el("div", { class: "section-head" }, el("h2", { class: "section-title" }, t("main.speakers")), manageButton()),
    el("p", { class: "muted small tile-hint" }, t("main.tileHint")),
    grid,
  );
}

// The way to every speaker's own buttons: a button, because a person looks for it there.
function manageButton() {
  return el("a", { class: "manage-button", href: "#/speakers" }, icon("tune"), el("span", {}, t("main.manage")));
}

// The whole tile is the speaker's switch: a tap switches it into the house or off, a hold plays it
// on its own (held again while it is, back into the house). The console the page may not operate
// is shown and does nothing.
function speakerTile(first) {
  const dot = el("span");
  const state = el("span", { class: "speaker-state" });
  const text = el("span", { class: "speaker-text" }, el("span", { class: "speaker-name" }, first.name), state);
  let speaker = first;
  const tile = first.protected ? el("div", { class: "speaker-tile is-kept" }, dot, text) : el("button", { type: "button", class: "speaker-tile" }, dot, text);
  if (!first.protected) {
    tapOrHold(tile, {
      tap: () => switchSpeaker(speaker),
      hold: () => putSpeaker(speaker, speaker.state === "on_its_own" ? "multiroom" : "alone"),
    });
  }
  const paint = (now) => {
    speaker = now;
    // A speaker taken out of multiroom keeps on_its_own while it sleeps, so that the house does not
    // take it back at its next wake; the dot and the edge say whether it plays, so they follow its
    // power first, as its words do. The console's power always reaches the page as unknown, so it keeps its state.
    const shown = !now.protected && now.power !== "on" ? "off" : now.state;
    dot.className = `state-dot state-${shown}`;
    state.textContent = stateWords(now);
    tile.dataset.state = shown;
    if (now.protected) return;
    paintPower(tile, now);
    paintBusy(tile, speakerSpins(now));
  };
  return { node: tile, paint };
}

// The tablet's right-hand column: hidden by the stylesheet on a phone, and on the Main screen,
// whose own body already shows all of it. It is built again only in another language.
function buildColumn() {
  const line = statusLine();
  replace(
    document.getElementById("aside"),
    nowCard(),
    transport(),
    houseVolume(),
    el("div", { class: "section-head" }, el("h2", { class: "section-title" }, t("main.speakers")), manageButton()),
    eachSpeaker({ class: "speaker-list" }, speakerRow),
    line,
  );
  return { language: language(), line };
}

// One row per speaker, with the card's controls in small: quieter and louder while it is on, the
// multiroom button (which takes it out when it is in, and in otherwise), and its power.
function speakerRow(first) {
  const { name } = first;
  const state = el("span", { class: "speaker-state" });
  const text = el("span", { class: "speaker-text" }, el("span", { class: "speaker-name" }, name), state);
  if (first.protected) {
    const row = el("div", {}, text);
    return { node: row, paint: (speaker) => paintState(row, state, "speaker-row", speaker) };
  }
  let speaker = first;
  const turn = (direction, key, glyph) => el("button", { type: "button", class: "mini", "aria-label": t(key, { name }), onclick: () => turnSpeaker(speaker, direction) }, glyph);
  const [down, up] = [turn(-1, "speakers.down", "\u2212"), turn(1, "speakers.up", "+")];
  const group = el("button", { type: "button", class: "mini group", onclick: oncePerDoubleTap(() => putSpeaker(speaker, speaker.state === "in_multiroom" ? "alone" : "multiroom")) }, icon("group"));
  const power = el("button", { type: "button", class: "mini", onclick: oncePerDoubleTap(() => switchSpeaker(speaker)) }, icon("power"));
  const row = el("div", {}, text, down, up, group, power);
  const paint = (now) => {
    speaker = now;
    paintState(row, state, "speaker-row", now);
    group.setAttribute("aria-label", t(now.state === "in_multiroom" ? "speakers.leave" : "speakers.join", { name }));
    paintPower(power, now);
    paintBusy(group, speakerSpins(now, "multiroom", "alone"));
    paintBusy(power, speakerSpins(now, "power", "all"));
    for (const [step, direction] of [[down, -1], [up, 1]]) {
      showWhile(step, now.power === "on");
      paintBusy(step, turning(volumeKey(now.id), direction));
    }
  };
  return { node: row, paint };
}
