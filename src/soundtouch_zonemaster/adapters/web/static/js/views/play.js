// The one Play button of every station and channel the page shows, what a step, a pause and the
// power button do beside it, and the words for what came of each. The house asks a library station for
// audio before it plays it, so an answer may take some seconds: the page says "Asking ..." until
// it has the real result, and never guesses one.
import { api } from "../api.js";
import { el, replace } from "../dom.js";
import { follow, houseAnswered, lastStatus, loadStatus, lookAgain, repaint, zonePlays } from "../house.js";
import { t } from "../i18n.js";
import { icon } from "../icons.js";
import { oncePerDoubleTap } from "../press.js";
import { say, sayFailure } from "../toast.js";

const JOINED_BY_MS = 3000; // a speaker taken in for the play shows in the status about then
const FOLLOWED_BY_MS = [1500, 4000]; // the speakers have taken a pause or a power off, then reported it

// The newest play or step under way, with the number it asks for (null for a step). An older one is
// overtaken in the house already, so only this one's number is shown busy and only its answer is said.
let newest = null;
let changes = 0; // counts every pause, power off and answered play: the last one is what the page shows
let taps = 0; // counts every tap that asks the house for something: a pause answered after a later tap stands in for nothing

export function beingAsked(number) {
  return newest !== null && number !== null && newest.number === number;
}

export function play(number, name) {
  if (!beingAsked(number)) wish({ number, name, asking: t("play.asking", { name }), ask: (boundS) => api.play(number, boundS) });
}

// Next (1) or previous (-1). A second tap is a second step, so nothing here is busy.
export function step(steps) {
  wish({ number: null, name: null, asking: t("step.asking"), ask: (boundS) => api.step(steps, boundS) });
}

// The outcomes that end a pause: the house is on a number again, or a step moved inside its channel.
const ENDS_A_PAUSE = new Set(["playing", "waiting", "stepped"]);

async function wish({ number, name, asking, ask }) {
  const mine = { number };
  const changesSoFar = changes;
  taps += 1;
  newest = mine;
  repaint();
  say(asking, { stay: true });
  let tell;
  try {
    // Only the house knows how long it may ask stations; a page that has not heard from it yet asks.
    const { play_bound_s: boundS } = lastStatus() ?? (await loadStatus());
    const answer = await ask(boundS);
    const fields = {
      ...(answer.switched_on ? { house_on: true } : {}),
      ...(ENDS_A_PAUSE.has(answer.outcome) && lastStatus()?.paused ? { paused: false } : {}),
    };
    if (Object.keys(fields).length > 0 && changesSoFar === changes) {
      changes += 1; // also for a play a later one has overtaken: it did change the house
      houseAnswered(fields);
    }
    tell = () => say(outcomeText(answer, name));
  } catch (error) {
    tell = () => sayFailure(error);
  }
  if (newest !== mine) return;
  newest = null;
  repaint();
  tell();
  lookAgain(0, JOINED_BY_MS);
}

// The page's stop: every speaker in multiroom goes quiet and keeps its place, and Play goes on from
// there. It also ends a play still being asked, whose answer would be old news. The house's switch is
// never the page's to write.
export async function pauseHouse() {
  newest = null;
  const mine = ++changes;
  const tap = ++taps;
  repaint();
  let tell;
  try {
    const { changed } = await api.pause();
    if (changed && mine === changes && tap === taps) houseAnswered({ paused: true }); // of two taps the later one holds
    tell = () => say(t(changed ? "pause.done" : "pause.nothing"));
  } catch (error) {
    tell = () => sayFailure(error);
  }
  if (tap === taps) tell(); // an answer that comes back after a later tap's would say the older news last
  lookAgain(...FOLLOWED_BY_MS);
}

// The power button: every speaker in multiroom goes to standby, each keeping its level; a speaker
// playing on its own is left alone. Like a pause it ends a play still being asked.
export async function allOff() {
  newest = null;
  changes += 1;
  const tap = ++taps;
  repaint();
  let tell;
  try {
    const { changed } = await api.allOff();
    tell = () => say(t(changed ? "off.done" : "off.nothing"));
  } catch (error) {
    tell = () => sayFailure(error);
  }
  if (tap === taps) tell(); // as for a pause: only the newest tap's answer is said
  lookAgain(...FOLLOWED_BY_MS);
}

// Why nobody hears a number the house is on, by the answer's ``waiting_for``: each names what helps.
// While another program holds a port the zone needs, nothing done to a speaker does.
const WAITING_WORDS = { no_speaker: "play.waiting", not_in_multiroom: "play.waitingMultiroom", zone_port_held: "play.waitingPort" };

// What a person reads for each outcome; ``tapped`` is the station tapped, for an answer naming none,
// and null for a step, which names none before it has found one.
function outcomeText(answer, tapped) {
  const name = answer.name ?? tapped;
  const texts = {
    playing: () => t(answer.instead ? "play.instead" : "play.playing", { name }),
    waiting: () => t(WAITING_WORDS[answer.waiting_for] ?? "play.waiting", { name }), // nobody hears it yet
    no_audio: () => t("play.noAudio", { name }),
    overtaken: () => t("play.overtaken"),
    switched_off: () => t(tapped === null ? "step.houseOff" : "play.switchedOff"),
    stopped: () => t("play.stopped"),
    still_asking: () => (name === null ? t("step.stillAsking") : t("play.stillAsking", { name })),
    stepped: () => t("step.stepped", { name }),
    nowhere: () => t("step.nowhere"),
    nobody: () => t("step.nobody"),
    not_ready: () => t("step.notReady"),
  };
  return [answer.switched_on ? t("play.switchedOn") : null, texts[answer.outcome]()].filter(Boolean).join(" ");
}

// A station row that a tap anywhere plays or pauses, as its play button does; a tap on the play
// button itself, or on ``keep`` (the heart), is theirs alone. A row whose button cannot play stays
// as it is.
export function pressesItsPlay(row, play, keep = null) {
  if (play.disabled) return;
  row.classList.add("is-pressable");
  row.addEventListener("click", (event) => {
    if (play.contains(event.target) || keep?.contains(event.target)) return;
    play.click();
  });
}

// ``plays(now)`` says whether what the house is on is this row's station; ``number`` is the one to
// ask for, null for a station that left the library, which nothing can play. While its station
// plays, the button pauses the house.
export function playButton({ number, name, plays }) {
  let playing = false;
  const button = el(
    "button",
    {
      type: "button",
      class: "play",
      disabled: number === null,
      onclick: oncePerDoubleTap(() => (playing ? pauseHouse() : play(number, name))),
    },
    icon("play"),
  );
  follow(button, (status) => {
    const before = playing;
    playing = zonePlays(status) && plays(status.now);
    if (playing !== before) replace(button, icon(playing ? "pause" : "play")); // never under a finger for nothing
    button.setAttribute("aria-label", t(playing ? "play.stop" : "play.label", { name }));
    button.setAttribute("aria-busy", beingAsked(number) ? "true" : "false");
  });
  return button;
}

// The main button: it pauses the house while something plays and plays the selected number while
// nothing does, a paused house going on from its place. With no number chosen yet it asks nothing.
export function playStopButton() {
  let now = null;
  let playing = false;
  const button = el(
    "button",
    {
      type: "button",
      class: "play-stop",
      "aria-label": t("main.playStop"),
      onclick: oncePerDoubleTap(() => {
        if (playing) pauseHouse();
        else if (now?.number) play(now.number, now.name ?? now.number);
        else say(t("play.nothingChosen"));
      }),
    },
    icon("pause"),
    icon("play"),
  );
  follow(button, (status) => {
    now = status?.now ?? null;
    playing = zonePlays(status);
    button.setAttribute("aria-busy", now && beingAsked(now.number) ? "true" : "false");
  });
  return button;
}
