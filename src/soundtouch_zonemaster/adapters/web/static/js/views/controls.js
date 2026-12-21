// The buttons that act on the whole house: its power, one station back or on, and its volume. Each
// shows what the last status said and asks the house; none of them guesses what comes of it.
import { api } from "../api.js";
import { el } from "../dom.js";
import { follow, lastStatus, lookAgain } from "../house.js";
import { t } from "../i18n.js";
import { icon } from "../icons.js";
import { oncePerDoubleTap } from "../press.js";
import { sayFailure } from "../toast.js";
import { allOff, step } from "./play.js";
import { volumeSlider } from "../volume.js";

const REPORTED_BY_MS = [600, 2500]; // the speakers say their new level, the slowest one a little later

// Every speaker in multiroom to standby; it is pressed while one of them is on. The house's switch is
// not the page's to write, so the button never switches the house on: a speaker is switched on.
export function powerButton(className) {
  const press = oncePerDoubleTap(() => allOff());
  const button = el("button", { type: "button", class: className, "aria-label": t("main.power"), onclick: press }, icon("power"));
  follow(button, (status) => {
    const on = Boolean(status?.house_on) && status.speakers.some((one) => one.state === "in_multiroom");
    button.setAttribute("aria-pressed", on ? "true" : "false");
  });
  return button;
}

export function stepButton(steps) {
  const back = steps < 0;
  return el("button", { type: "button", class: "step", "aria-label": t(back ? "main.prev" : "main.next"), onclick: () => step(steps) }, icon(back ? "prev" : "next"));
}

// One press moves every speaker in multiroom by the step the house is set to, and the slider by
// as much as it was moved; the level shown is their mean, "-" while none of them is in it.
export function houseVolume() {
  const value = el("span", { class: "volume-value" });
  const level = el("div", { class: "volume-level" });
  const slider = volumeSlider({ value, level, label: t("main.houseVolume"), send: (steps) => api.volume(steps) });
  const press = (direction) => {
    slider.stop();
    turn(direction);
  };
  const card = el(
    "section",
    { class: "card volume-card" },
    el("div", { class: "card-head" }, el("h2", { class: "card-title" }, t("main.houseVolume")), value),
    el(
      "div",
      { class: "volume-row" },
      el("button", { type: "button", class: "volume-step", "aria-label": t("main.volDown"), onclick: () => press(-1) }, "−"),
      slider.track,
      el("button", { type: "button", class: "volume-step", "aria-label": t("main.volUp"), onclick: () => press(1) }, "+"),
    ),
    el("p", { class: "muted small" }, t("main.volNote")),
  );
  follow(card, (status) => slider.paint(status?.volume ?? null));
  return card;
}

async function turn(direction) {
  const status = lastStatus();
  if (!status) return sayFailure(null); // no answer from the house yet, so its step is not known
  try {
    await api.volume(direction * status.volume_step);
  } catch (error) {
    sayFailure(error);
  }
  lookAgain(...REPORTED_BY_MS);
}
