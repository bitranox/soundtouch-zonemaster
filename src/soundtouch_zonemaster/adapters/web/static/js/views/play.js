// The one Play button of every station and channel the page shows, and the words for what came of
// it. The house asks a library station for audio before it plays it, so an answer may take some
// seconds: the page says "Asking ..." until it has the real result, and never guesses one.
import { api } from "../api.js";
import { el, replace } from "../dom.js";
import { follow, lookAgain, repaint, zonePlays } from "../house.js";
import { t } from "../i18n.js";
import { icon } from "../icons.js";
import { notIntegrated, say, sayFailure } from "../toast.js";

const JOINED_BY_MS = 3000; // a speaker taken in for the play shows in the status about then

// The newest play under way. An older one is overtaken in the house already, so only this one's
// number is shown busy and only its answer is said.
let newest = null;

export function beingAsked(number) {
  return newest !== null && newest.number === number;
}

export async function play(number, name) {
  if (beingAsked(number)) return;
  const mine = { number };
  newest = mine;
  repaint();
  say(t("play.asking", { name }), { stay: true });
  let tell;
  try {
    const answer = await api.play(number);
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

// What a person reads for each outcome; ``name`` is the station tapped, for an answer naming none.
function outcomeText(answer, tapped) {
  const name = answer.name ?? tapped;
  const texts = {
    playing: () => t(answer.instead ? "play.instead" : "play.playing", { name }),
    waiting: () => t("play.waiting", { name }),
    no_audio: () => t("play.noAudio", { name }),
    overtaken: () => t("play.overtaken"),
    switched_off: () => t("play.switchedOff"),
    still_asking: () => t("play.stillAsking", { name }),
  };
  return [answer.switched_on ? t("play.switchedOn") : null, texts[answer.outcome]()].filter(Boolean).join(" ");
}

// ``plays(now)`` says whether what the house is on is this row's station; ``number`` is the one to
// ask for, null for a station that left the library, which nothing can play.
export function playButton({ number, name, plays }) {
  let playing = false;
  const button = el("button", {
    type: "button",
    class: "play",
    disabled: number === null,
    onclick: () => (playing ? notIntegrated() : play(number, name)),
  });
  follow(button, (status) => {
    playing = zonePlays(status) && plays(status.now);
    button.setAttribute("aria-label", t(playing ? "play.playing" : "play.label", { name }));
    button.setAttribute("aria-busy", beingAsked(number) ? "true" : "false");
    replace(button, icon(playing ? "bars" : "play"));
  });
  return button;
}

// The main button: it plays the selected number while nothing plays.
export function playStopButton() {
  let now = null;
  let playing = false;
  const button = el(
    "button",
    {
      type: "button",
      class: "play-stop",
      "aria-label": t("main.playStop"),
      onclick: () => (playing || !now?.number ? notIntegrated() : play(now.number, now.name ?? now.number)),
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
