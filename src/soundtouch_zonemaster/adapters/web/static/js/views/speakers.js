// Speakers: one card per box the house knows, named and described by /api/v1/status. Its power,
// multiroom or on its own, and volume act on that speaker alone; a console the house keeps out of
// the page's reach (protected) is listed with no buttons.
import { api } from "../api.js";
import { add, el, paintBusy, replace } from "../dom.js";
import { icon } from "../icons.js";
import { t } from "../i18n.js";
import { header, mount, sayError, statusLine } from "../chrome.js";
import { follow, loadStatus, lookAgain } from "../house.js";
import { goingOn } from "../pausing.js";
import { oncePerDoubleTap } from "../press.js";
import { sayFailure } from "../toast.js";
import { pressVolume, slideVolume, speakerLevel, turning, volumeKey } from "../turns.js";
import { drop, granted, leftAsItIs, speakerKey, speakerWish, spins } from "../wishes.js";
import { volumeSlider } from "../volume.js";
import { speakerPressed } from "./play.js";

const REPORTED_BY_MS = [600, 2500]; // a box says what it did a moment after the house answered

// A list with one node for each speaker the house names, kept for as long as it names the same ones
// (the same ids, names and protection): only ``paint`` follows the status, so a press or the
// keyboard's focus on one is not lost to it. ``build(speaker)`` gives {node, paint(speaker)};
// ``none`` is what the list shows for no speaker.
export function eachSpeaker(attrs, build, none = null) {
  const list = el("div", attrs);
  let named = null;
  let built = [];
  follow(list, (status) => {
    if (status === null) return;
    const names = JSON.stringify(status.speakers.map((one) => [one.id, one.name, Boolean(one.protected)]));
    if (names !== named) {
      named = names;
      built = status.speakers.map(build);
      replace(list, built.length ? built.map(({ node }) => node) : none);
    }
    for (const [index, speaker] of status.speakers.entries()) built[index].paint(speaker);
  });
  return list;
}

// What a speaker's buttons ask the house: the speaker shows as asked for (or its button turns a
// spinner) until a status says so, because the box shows what it did only in a later one. A refusal
// takes it back and is said, unless a later press has replaced it. What is asked already is not
// asked again.
async function ask(wanted, request) {
  if (wanted === null) return;
  speakerPressed();
  try {
    const { changed } = await request();
    (changed ? granted : leftAsItIs)(wanted);
  } catch (error) {
    if (drop(wanted)) sayFailure(error);
  }
  lookAgain(...REPORTED_BY_MS);
}

// Into multiroom, which ends a pause when the speaker slept; one that plays already joins it quietly.
// The house takes the speaker in first and ends its pause only then, so the pause has no time of its
// own before the speaker is in, or is given up.
function wake(speaker, request) {
  return speaker.power === "on" ? request() : goingOn(request, (answer) => answer.changed, speakerKey(speaker.id));
}

export function switchSpeaker(speaker) {
  const on = speaker.power !== "on";
  const request = () => api.speakerPower(speaker.id, on);
  return ask(speakerWish(speaker, on ? "on" : "off", "power"), on ? () => wake(speaker, request) : request);
}

export function putSpeaker(speaker, mode) {
  const alone = mode === "alone";
  const request = () => api.speakerMode(speaker.id, mode);
  return ask(speakerWish(speaker, alone ? "alone" : "on", mode), alone ? request : () => wake(speaker, request));
}

export const turnSpeaker = (speaker, direction) => pressVolume(speakerLevel(speaker), direction);

/** Whether a button of this speaker turns its spinner; ``by`` are the presses that are its own, none for any. */
export const speakerSpins = (speaker, ...by) => spins(speakerKey(speaker.id), ...by);

/** ``node`` shown only while ``on``: the attribute, which the stylesheet and a browser both honour. */
export function showWhile(node, on) {
  if (on) node.removeAttribute("hidden");
  else node.setAttribute("hidden", "");
}

export async function renderSpeakers() {
  const view = mount("speakers");
  const summary = el("p", { class: "page-sub" });
  const line = statusLine();
  add(view.root, header(t("speakers.title"), summary), eachSpeaker({ class: "speaker-cards" }, card, el("p", { class: "muted empty" }, t("speakers.none"))), line);
  follow(summary, (status) => {
    summary.textContent = status ? summaryOf(status.speakers) : "";
  });
  try {
    await loadStatus();
  } catch (error) {
    if (view.alive()) sayError(line, error);
  }
}

function card(first) {
  const state = el("span", { class: "speaker-state" });
  const text = el("div", { class: "speaker-text" }, el("h2", { class: "speaker-card-name" }, first.name), state);
  if (first.protected) {
    const node = el("section", {}, el("div", { class: "speaker-card-head" }, text), el("p", { class: "muted small" }, t("speakers.protected")));
    return { node, paint: (speaker) => paintState(node, state, "speaker-card", speaker) };
  }
  let speaker = first; // the buttons act on the speaker as the last status described it
  const name = first.name;
  const word = el("span", { class: "power-word" });
  const power = el("button", { type: "button", class: "power-pill", onclick: oncePerDoubleTap(() => switchSpeaker(speaker)) }, icon("power"), word);
  const group = el("button", { type: "button", class: "pair-button is-group", onclick: () => putSpeaker(speaker, "multiroom") }, t("speakers.state.in_multiroom"));
  const alone = el("button", { type: "button", class: "pair-button is-alone", onclick: () => putSpeaker(speaker, "alone") }, t("speakers.state.on_its_own"));
  const value = el("span", { class: "volume-value" });
  const level = el("div", { class: "volume-level" });
  const slider = volumeSlider({ key: volumeKey(first.id), value, level, label: t("speakers.volumeOf", { name }), send: (step) => slideVolume(speakerLevel(speaker), step) });
  const press = (direction) => {
    slider.stop();
    turnSpeaker(speaker, direction);
  };
  const down = el("button", { type: "button", class: "volume-step", "aria-label": t("speakers.down", { name }), onclick: () => press(-1) }, "\u2212");
  const up = el("button", { type: "button", class: "volume-step", "aria-label": t("speakers.up", { name }), onclick: () => press(1) }, "+");
  const volume = el(
    "div",
    { class: "volume-row" },
    down,
    el("div", { class: "volume-meter" }, el("div", { class: "volume-label" }, el("span", {}, t("speakers.volume")), value), slider.track),
    up,
  );
  const node = el("section", {}, el("div", { class: "speaker-card-head" }, text, power), el("div", { class: "segment-pair" }, group, alone), volume);
  const paint = (now) => {
    speaker = now;
    paintState(node, state, "speaker-card", now);
    paintPower(power, now, word);
    paintBusy(power, speakerSpins(now, "power", "all"));
    paintBusy(group, speakerSpins(now, "multiroom"));
    paintBusy(alone, speakerSpins(now, "alone"));
    paintBusy(down, turning(volumeKey(now.id), -1));
    paintBusy(up, turning(volumeKey(now.id), 1));
    group.setAttribute("aria-pressed", now.state === "in_multiroom" ? "true" : "false");
    alone.setAttribute("aria-pressed", now.state === "on_its_own" ? "true" : "false");
    showWhile(volume, now.power === "on"); // a speaker that is off has no level to move
    slider.paint(now.volume ?? null);
  };
  return { node, paint };
}

/** "N on, M in multiroom": the two things the board says of the house, as the cards below show them. */
function summaryOf(speakers) {
  const count = (keep) => speakers.filter(keep).length;
  return t("speakers.summary", { on: count((one) => one.power === "on"), multiroom: count((one) => one.state === "in_multiroom") });
}

// The words for a speaker's power, by the status's ``power``: the pill's, and the state line's for a
// speaker that is not on. Spelled out, so that every key the page uses can be found in its text.
const PILL_WORDS = { on: "speakers.pill.on", standby: "speakers.pill.standby", unknown: "speakers.pill.unknown" };
const NOT_ON_WORDS = { standby: "speakers.power.standby", unknown: "speakers.power.unknown" };

/** What a speaker's state line says: Off, or not heard from, while it is not on; where it plays otherwise. */
export function stateWords(speaker) {
  const notOn = speaker.protected ? undefined : NOT_ON_WORDS[speaker.power];
  return t(notOn ?? `speakers.state.${speaker.state}`);
}

/** The class, the power and the state's words, which every speaker's card, tile and row show the same way. */
export function paintState(node, state, kind, speaker) {
  node.className = `${kind} state-${speaker.state}`;
  node.setAttribute("data-power", speaker.power);
  state.textContent = stateWords(speaker);
}

/**
 * A power button: on, off or not known for the stylesheet, pressed while on, and a label that says what
 * a press asks (a speaker that is not on is asked to come on). ``word`` is the pill's own word, if any.
 */
export function paintPower(button, speaker, word = null) {
  const on = speaker.power === "on";
  button.setAttribute("data-power", speaker.power);
  button.setAttribute("aria-pressed", on ? "true" : "false");
  button.setAttribute("aria-label", t(on ? "speakers.switch_off" : "speakers.switch_on", { name: speaker.name }));
  if (word) word.textContent = t(PILL_WORDS[speaker.power] ?? PILL_WORDS.unknown);
}
