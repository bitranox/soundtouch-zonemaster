// The settings: an overview, and one screen for the whole house, for each kind of setting and for each
// speaker. What the house can do today works; everything planned is laid out where it will be, says
// that it is not built, and shows no value, because none is set.
import { add, el, replace } from "../dom.js";
import { backHeader, header, mount, sayError, statusLine } from "../chrome.js";
import { decimal, language, languageName, offeredLanguages, plural, t, use } from "../i18n.js";
import { icon } from "../icons.js";
import { lastStatus, loadStatus } from "../house.js";
import { inTheRoom, LAYOUTS } from "../layouts.js";
import { oncePerDoubleTap } from "../press.js";
import { consolePlays, consoles, letConsolePlay, loadSettings, putAllBack, runningVersion, settingsKnown, shownValue, stepped, STEPPERS, stepSetting, watchSettings } from "../settings.js";
import { PRESS_MODES, pressMode, usePressMode } from "../pressmode.js";
import { SLIDER_MODES, sliderMode, useSliderMode } from "../slidermode.js";
import { say, sayFailure } from "../toast.js";
import { soon } from "./overlay.js";
import { eachSpeaker } from "./speakers.js";

const IDLE = "membership.idle_off_min";
const UNSET = "-";
const OVERVIEW = "#/settings";

const PAGES = new Map([
  ["house", housePage],
  ["display", displayPage],
  ["sound", soundPage],
  ["alarm", alarmPage],
  ["group", groupPage],
  ["speaker", speakerPage],
]);

export function renderSettings({ parts }) {
  const [name, about] = parts;
  return (PAGES.get(name) ?? overviewPage)(about);
}

// ``back`` is [where, its name]; answers the screen's root, its status line and whether it is still open.
function frame(title, sub, back = [OVERVIEW, t("settings.title")]) {
  const view = mount("settings");
  add(view.root, el("div", { class: "settings-head" }, backHeader(...back), header(title, sub)));
  return { ...view, line: statusLine() };
}

async function readSettings({ alive, line }) {
  try {
    await loadSettings();
    if (alive()) line.textContent = "";
  } catch (error) {
    if (alive()) sayError(line, error);
  }
}

// ---- the overview ----

async function overviewPage() {
  const page = frame(t("settings.title"), t("settings.intro"), ["#/", t("nav.playing")]);
  const house = el("span", { class: "row-meta" });
  const release = el("p", { class: "settings-note settings-version" });
  const languages = languageGroup();
  const sliders = sliderGroup();
  const presses = pressGroup();
  const speakers = new Map(); // by id: paints the speaker's line from the settings
  const speakerRow = (speaker) => {
    const meta = el("span", { class: "row-meta" });
    speakers.set(speaker.id, () => {
      meta.textContent = speakerLine(speaker);
      meta.classList.toggle("is-later", !isConsole(speaker));
    });
    speakers.get(speaker.id)();
    return { node: row(`${OVERVIEW}/speaker/${encodeURIComponent(speaker.id)}`, speaker.name, meta), paint: () => {} };
  };
  add(
    page.root,
    group(t("settings.wholeHouse"), row(`${OVERVIEW}/house`, t("settings.house"), house), planned("display"), planned("sound"), planned("alarm")),
    group(t("settings.eachSpeaker"), eachSpeaker({ class: "settings-rows" }, speakerRow), planned("group")),
    group(t("settings.sources"), el("div", { class: "settings-later" }, el("p", {}, t("settings.sources.later")), badge())),
    sliders.node,
    presses.node,
    languages.node,
    release,
    page.line,
  );
  returnToChoice({ slider: sliders, press: presses }[picked?.group]?.current ?? languages.current);
  watchSettings(() => {
    house.textContent = houseLine();
    const running = runningVersion();
    release.textContent = running === null ? "" : t("settings.version", { version: running });
    for (const paint of speakers.values()) paint();
  });
  await readSettings(page);
}

// A row of buttons of which one is chosen, with the name a screen reader gives it.
const choice = (name, title, buttons) => el("div", { class: name, role: "group", "aria-label": title }, buttons);

const group = (title, ...rows) => el("section", { class: "settings-group" }, el("h2", { class: "settings-group-title" }, title), ...rows);

function row(href, name, meta) {
  return el("a", { class: "settings-row", href }, el("span", { class: "row-text" }, el("span", { class: "row-name" }, name), meta), icon("forward"));
}

const planned = (name) => row(`${OVERVIEW}/${name}`, t(`settings.${name}`), el("span", { class: "row-meta is-later" }, t("toast.notIntegrated")));

function houseLine() {
  const minutes = shownValue(IDLE);
  if (minutes === null) return t("settings.forHouse");
  return minutes === 0 ? t("settings.idle.neverEnds") : t("settings.idle.ends", { time: timeText(IDLE, minutes) });
}

// A console let into the house is no longer kept from the page, so the settings say what it is.
const isConsole = (speaker) => Boolean(speaker.protected) || consoles().some((one) => one.id === speaker.id);

function speakerLine(speaker) {
  if (!isConsole(speaker)) return t("toast.notIntegrated");
  return t(consolePlays(speaker.id) ? "settings.console.in" : "settings.console.out");
}

let picked = null; // {group, y}: a language or one of the two ways below was just chosen, and where the page was scrolled to

function languageGroup() {
  const choose = async (code) => {
    picked = { group: "language", y: window.scrollY };
    await use(code);
    document.dispatchEvent(new Event("languagechange"));
  };
  const button = (code) => {
    const here = code === language();
    return el("button", { type: "button", class: "lang-button", lang: code, "aria-pressed": here ? "true" : "false", onclick: () => choose(code) }, languageName(code));
  };
  const offered = offeredLanguages();
  const buttons = offered.map(button);
  return { node: group(t("settings.language"), choice("lang-buttons", t("settings.language"), buttons)), current: buttons[offered.indexOf(language())] };
}

// How the volume bars on this page are moved, and what a pressed button shows while the house is at
// it; both kept by this browser, like the language.
const sliderGroup = () => modeGroup({ name: "slider", modes: SLIDER_MODES, current: sliderMode(), use: useSliderMode });
const pressGroup = () => modeGroup({ name: "press", modes: PRESS_MODES, current: pressMode(), use: usePressMode });

// One button per mode; a press tells the page with the event "<name>modechange" (main.js).
function modeGroup({ name, modes, current, use }) {
  const choose = (mode) => {
    picked = { group: name, y: window.scrollY };
    use(mode);
    document.dispatchEvent(new Event(`${name}modechange`));
  };
  const button = (mode) =>
    el("button", { type: "button", class: "mode-button", "aria-pressed": mode === current ? "true" : "false", onclick: () => choose(mode) }, t(`settings.${name}.${mode}`));
  const buttons = modes.map(button);
  const node = group(t(`settings.${name}`), choice("mode-buttons", t(`settings.${name}`), buttons), el("p", { class: "settings-note" }, t(`settings.${name}.hint`)));
  return { node, current: buttons[modes.indexOf(current)] };
}

// A choice that builds the screen anew: the person stays where they were, at the button they pressed.
function returnToChoice(button) {
  if (!picked) return;
  window.scrollTo(0, picked.y);
  picked = null;
  button?.focus({ preventScroll: true });
}

// ---- the whole house: playing and the remote control ----

async function housePage() {
  const page = frame(t("settings.house"), t("settings.forHouse"));
  const playing = [stepper(IDLE, "settings.idle"), stepper("mpd.rewind_s", "settings.rewind"), stepper("volume.fade_s", "settings.fade")];
  const remote = [stepper("dialling.window_s", "settings.window"), stepper("dialling.hold_threshold_s", "settings.hold")];
  const kept = consoleCards();
  const reset = el("button", { type: "button", class: "more-button reset-button", onclick: oncePerDoubleTap(everythingBack) }, t("settings.reset"));
  add(page.root, card(t("settings.playing"), ...playing.map(({ node }) => node)), card(t("settings.remote"), ...remote.map(({ node }) => node)), kept.node, reset, page.line);
  watchSettings(() => {
    for (const one of [...playing, ...remote, kept]) one.paint();
  });
  await readSettings(page);
}

const card = (title, ...body) => el("section", { class: "card settings-card" }, el("div", { class: "card-head" }, el("h2", { class: "card-title" }, title)), ...body);

const SAID_UNKNOWN = { code: "unavailable" };

async function everythingBack() {
  if (!settingsKnown()) return sayFailure(SAID_UNKNOWN);
  const came = await putAllBack();
  if (came !== "failed") say(t(came === "done" ? "settings.reset.done" : "settings.reset.nothing"));
}

function timeText(name, value) {
  if (name === IDLE) return value === 0 ? t("settings.never") : t("settings.minutes", { value: decimal(value) });
  return t("settings.seconds", { value: decimal(value, STEPPERS[name].step < 1 ? 1 : 0) });
}

// One number with its two buttons. A button at its end stays in place, because a browser takes the
// keyboard's focus away from a button it disables.
function stepper(name, key) {
  const label = t(key);
  const value = el("span", { class: "stepper-value" });
  const press = (direction) => {
    if (!settingsKnown()) return sayFailure(SAID_UNKNOWN);
    value.setAttribute("aria-live", "polite"); // from the first press on: the values just read are no news
    stepSetting(name, direction);
  };
  const button = (direction) => el("button", { type: "button", class: "stepper-button", "aria-label": t(direction < 0 ? "settings.less" : "settings.more", { name: label }), onclick: () => press(direction) }, direction < 0 ? "−" : "+");
  const [less, more] = [button(-1), button(1)];
  const paint = () => {
    const shown = shownValue(name);
    value.textContent = shown === null ? UNSET : timeText(name, shown);
    for (const [node, direction] of [[less, -1], [more, 1]]) node.setAttribute("aria-disabled", shown === null || stepped(name, shown, direction) === null ? "true" : "false");
  };
  return { node: stepperRow(label, t(`${key}.hint`), less, value, more), paint };
}

function stepperRow(label, hint, less, value, more) {
  return el("div", { class: "stepper", role: "group", "aria-label": label }, el("div", { class: "stepper-row" }, el("span", { class: "stepper-label" }, label), less, value, more), el("p", { class: "settings-hint" }, hint));
}

// One card for each console the house knows, built again only when it names other ones.
function consoleCards() {
  const node = el("div", { class: "settings-cards" });
  let named = "";
  let switches = [];
  const paint = () => {
    const names = JSON.stringify(consoles().map(({ id, name }) => [id, name]));
    if (names !== named) {
      named = names;
      switches = consoles().map(({ id, name }) => ({ name, ...consoleSwitch(id, name) }));
      replace(node, switches.map((one) => card(one.name, one.node)));
    }
    for (const one of switches) one.paint();
  };
  return { node, paint };
}

function consoleSwitch(id, name) {
  const press = oncePerDoubleTap(() => {
    if (!settingsKnown()) return sayFailure(SAID_UNKNOWN);
    letConsolePlay(id, !consolePlays(id));
  });
  const button = el("button", { type: "button", class: "switch-button", role: "switch", "aria-label": `${name}: ${t("settings.console.plays")}`, onclick: press });
  const text = el("div", { class: "row-text" }, el("span", { class: "stepper-label" }, t("settings.console.plays")), el("p", { class: "settings-hint" }, t("settings.console.hint")));
  const paint = () => {
    const plays = consolePlays(id);
    button.setAttribute("aria-checked", plays ? "true" : "false");
    button.textContent = t(plays ? "speakers.pill.on" : "speakers.pill.standby");
  };
  return { node: el("div", { class: "switch-row" }, text, button), paint };
}

// ---- one speaker ----

async function speakerPage(id) {
  const asked = location.hash;
  let failed = null;
  try {
    if (!lastStatus()) await loadStatus();
  } catch (error) {
    failed = error;
  }
  if (location.hash !== asked) return; // the person went on while the house was asked who it is
  const speaker = lastStatus()?.speakers.find((one) => encodeURIComponent(one.id) === id);
  if (!speaker) {
    const page = frame(t(failed ? "settings.title" : "error.no_such_speaker"), null);
    add(page.root, page.line);
    if (failed) sayError(page.line, failed);
    return;
  }
  const page = frame(speaker.name, null);
  const body = el("div", { class: "settings-cards" });
  add(page.root, body, page.line);
  await readSettings(page);
  if (!page.alive()) return;
  if (isConsole(speaker)) {
    const { node, paint } = consoleSwitch(speaker.id, speaker.name);
    replace(body, card(t("settings.wholeHouse"), node));
    watchSettings(paint);
    return;
  }
  replace(
    body,
    el("p", { class: "settings-note" }, t("settings.speaker.intro")),
    plannedCard(t("settings.display"), plannedChoice("settings.likeHouse", "settings.ownValues"), nightTimes(), ...brightness()),
    plannedCard(t("settings.sound"), plannedChoice("settings.likeHouse", "settings.ownValues"), plannedLevel("settings.bass"), hint("settings.bass.hint")),
    plannedCard(t("settings.room"), hint("settings.room.alone"), plannedButton("settings.room.combine")),
  );
}

// ---- what is planned ----

const badge = () => el("span", { class: "planned-badge" }, t("toast.notIntegrated"));
const hint = (key) => el("p", { class: "settings-hint" }, t(key));
const plannedCard = (title, ...body) => el("section", { class: "card settings-card" }, el("div", { class: "card-head" }, el("h2", { class: "card-title" }, title), badge()), ...body);
const plannedButton = (key) => soon({ class: "more-button is-planned" }, t(key));
const plannedChoice = (...keys) => el("div", { class: "segment-pair" }, keys.map((key) => soon({ class: "pair-button is-planned" }, t(key))));

// A field, or a level with its empty bar: one button each, so that a tap anywhere on it says it is not built.
const plannedField = (key) => soon({ class: "planned-field is-planned" }, el("span", { class: "planned-label" }, t(key)), el("span", { class: "planned-value" }, UNSET));
const plannedLevel = (key) =>
  soon({ class: "planned-level is-planned" }, el("span", { class: "planned-level-head" }, el("span", { class: "stepper-label" }, t(key)), el("span", { class: "planned-value" }, UNSET)), el("span", { class: "planned-track" }));

function plannedStepper(key) {
  const label = t(key);
  const button = (glyph, more) => soon({ class: "stepper-button is-planned", "aria-label": t(more, { name: label }) }, glyph);
  return stepperRow(label, t(`${key}.hint`), button("−", "settings.less"), el("span", { class: "stepper-value planned-value" }, UNSET), button("+", "settings.more"));
}

const nightTimes = () => el("div", { class: "planned-fields" }, plannedField("settings.night.from"), plannedField("settings.night.to"));
const brightness = () => ["settings.light.day", "settings.light.night", "settings.light.playing"].map(plannedLevel);

function displayPage() {
  const page = frame(t("settings.display"), t("settings.forOthers"));
  add(
    page.root,
    plannedCard(t("settings.night"), nightTimes()),
    plannedCard(t("settings.light"), ...brightness(), hint("settings.light.hint")),
    el("p", { class: "settings-note" }, t("settings.light.alarm")),
  );
}

function soundPage() {
  const page = frame(t("settings.sound"), t("settings.forOthers"));
  const presets = ["neutral", "speech", "hall", "bass", "evening", "own"].map((name) => `settings.preset.${name}`);
  const bands = ["low", "lowMid", "mid", "highMid", "high"].map((name) => plannedLevel(`settings.band.${name}`));
  add(page.root, plannedCard(t("settings.presets"), plannedChoice(...presets)), plannedCard(t("settings.equalizer"), ...bands, hint("settings.equalizer.hint")));
}

function alarmPage() {
  const page = frame(t("settings.alarm"), t("settings.alarm.intro"));
  add(
    page.root,
    plannedCard(t("settings.wake"), plannedStepper("settings.snooze"), plannedStepper("settings.rise")),
    plannedCard(t("settings.alarmOff"), plannedField("settings.code"), hint("settings.code.hint")),
    plannedCard(t("settings.fallback"), plannedChoice("settings.fallback.music", "settings.fallback.bell"), hint("settings.fallback.hint")),
    el("p", { class: "settings-note" }, t("settings.alarm.note")),
  );
}

function groupPage() {
  const page = frame(t("settings.group"), t("settings.group.intro"));
  add(
    page.root,
    plannedCard(t("settings.layout"), ...layoutChoice(), hint("settings.place.hint")),
    plannedCard(t("settings.newSpeaker"), plannedField("settings.newSpeaker.name"), plannedButton("settings.combine"), plannedButton("settings.separate")),
  );
}

// The layouts and the plan of the room, which draws the one that is chosen. The choice is for looking
// only, and starts at stereo with every visit: there is no combined speaker yet that could keep it.
function layoutChoice() {
  const plan = el("div", { class: "room-plan", role: "group" });
  const said = el("p", { class: "settings-hint layout-said", "aria-live": "polite" });
  const buttons = LAYOUTS.map((layout) => el("button", { type: "button", class: "pair-button layout-button", onclick: () => choose(layout) }, layoutName(layout)));
  const choose = (layout) => {
    buttons.forEach((button, index) => button.setAttribute("aria-pressed", LAYOUTS[index] === layout ? "true" : "false"));
    const text = `${layoutName(layout)}, ${plural("settings.layout.speakers", layout.places.length)}`;
    plan.setAttribute("aria-label", text);
    said.textContent = text;
    replace(plan, inTheRoom(layout).map(roomCell));
  };
  choose(LAYOUTS[0]);
  return [choice("layout-buttons", t("settings.layout"), buttons), said, plan];
}

const layoutName = ({ number }) => (number === "2.0" ? t("settings.stereo") : number);

function roomCell(name) {
  const cell = `at-${name.replace(/[A-Z]/g, (letter) => `-${letter.toLowerCase()}`)}`;
  if (name === "seat") return el("span", { class: `place-seat ${cell}` }, t("settings.place.you"));
  return soon({ class: `place is-planned ${cell}` }, t(`settings.place.${name}`));
}
