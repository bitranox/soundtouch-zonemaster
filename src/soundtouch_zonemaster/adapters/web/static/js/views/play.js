// The one Play button of every station and channel the page shows, what a step and the house's
// switch do beside it, and the words for what came of each. The house asks a library station for
// audio before it plays it, so an answer may take some seconds: the page says "Asking ..." until
// it has the real result, and never guesses one.
import { api } from "../api.js";
import { el, replace } from "../dom.js";
import { follow, lookAgain, repaint, zonePlays } from "../house.js";
import { t } from "../i18n.js";
import { icon } from "../icons.js";
import { say, sayFailure } from "../toast.js";

const JOINED_BY_MS = 3000; // a speaker taken in for the play shows in the status about then
const SWITCHED_BY_MS = [1500, 4000]; // the service has seen the switch, then its speakers have followed

// The newest play or step under way, with the number it asks for (null for a step). An older one is
// overtaken in the house already, so only this one's number is shown busy and only its answer is said.
let newest = null;

export function beingAsked(number) {
  return newest !== null && number !== null && newest.number === number;
}

export function play(number, name) {
  if (!beingAsked(number)) wish({ number, name, asking: t("play.asking", { name }), ask: () => api.play(number) });
}

// Next (1) or previous (-1). A second tap is a second step, so nothing here is busy.
export function step(steps) {
  wish({ number: null, name: null, asking: t("step.asking"), ask: () => api.step(steps) });
}

async function wish({ number, name, asking, ask }) {
  const mine = { number };
  newest = mine;
  repaint();
  say(asking, { stay: true });
  let tell;
  try {
    const answer = await ask();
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

// The house on or off. Off is the page's stop as well: every speaker in multiroom goes quiet.
export async function switchHouse(on) {
  newest = null; // a play still being asked is settled by the switch; its answer would be old news
  repaint();
  try {
    await api.switchHouse(on);
    say(t(on ? "play.switchedOn" : "switch.off"));
  } catch (error) {
    sayFailure(error);
  }
  lookAgain(...SWITCHED_BY_MS);
}

// What a person reads for each outcome; ``tapped`` is the station tapped, for an answer naming none,
// and null for a step, which names none before it has found one.
function outcomeText(answer, tapped) {
  const name = answer.name ?? tapped;
  const texts = {
    playing: () => t(answer.instead ? "play.instead" : "play.playing", { name }),
    waiting: () => t("play.waiting", { name }),
    no_audio: () => t("play.noAudio", { name }),
    overtaken: () => t("play.overtaken"),
    switched_off: () => t(tapped === null ? "step.houseOff" : "play.switchedOff"),
    still_asking: () => (name === null ? t("step.stillAsking") : t("play.stillAsking", { name })),
    stepped: () => t("step.stepped", { name }),
    nowhere: () => t("step.nowhere"),
    nobody: () => t("step.nobody"),
    not_ready: () => t("step.notReady"),
  };
  return [answer.switched_on ? t("play.switchedOn") : null, texts[answer.outcome]()].filter(Boolean).join(" ");
}

// ``plays(now)`` says whether what the house is on is this row's station; ``number`` is the one to
// ask for, null for a station that left the library, which nothing can play. While its station
// plays, the button stops the house.
export function playButton({ number, name, plays }) {
  let playing = false;
  const button = el("button", {
    type: "button",
    class: "play",
    disabled: number === null,
    onclick: () => (playing ? switchHouse(false) : play(number, name)),
  });
  follow(button, (status) => {
    playing = zonePlays(status) && plays(status.now);
    button.setAttribute("aria-label", t(playing ? "play.stop" : "play.label", { name }));
    button.setAttribute("aria-busy", beingAsked(number) ? "true" : "false");
    replace(button, icon(playing ? "bars" : "play"));
  });
  return button;
}

// The main button: it stops the house while something plays and plays the selected number while
// nothing does. A house nobody has chosen a number for yet is only switched on.
export function playStopButton() {
  let now = null;
  let playing = false;
  const button = el(
    "button",
    {
      type: "button",
      class: "play-stop",
      "aria-label": t("main.playStop"),
      onclick: () => {
        if (playing) switchHouse(false);
        else if (now?.number) play(now.number, now.name ?? now.number);
        else switchHouse(true);
      },
    },
    icon("stop"),
    icon("play"),
  );
  follow(button, (status) => {
    now = status?.now ?? null;
    playing = zonePlays(status);
    button.setAttribute("aria-busy", now && beingAsked(now.number) ? "true" : "false");
  });
  return button;
}
