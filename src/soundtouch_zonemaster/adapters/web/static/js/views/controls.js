// The buttons that act on the whole house: its power, one station back or on, and its volume. Each
// shows what was asked for until the house reports what came of it (wishes.js).
import { el, paintBusy } from "../dom.js";
import { follow } from "../house.js";
import { t } from "../i18n.js";
import { icon } from "../icons.js";
import { oncePerDoubleTap } from "../press.js";
import { HOUSE_VOLUME, houseLevel, pressVolume, slideVolume, turning } from "../turns.js";
import { volumeSlider } from "../volume.js";
import { allOff, housePowerSpins, step, stepping } from "./play.js";

// Every speaker in multiroom to standby; it is pressed while one of them is on. The house's switch is
// not the page's to write, so the button never switches the house on: a speaker is switched on.
export function powerButton(className) {
  const press = oncePerDoubleTap(() => allOff());
  const button = el("button", { type: "button", class: className, "aria-label": t("main.power"), onclick: press }, icon("power"));
  follow(button, (status) => {
    const on = Boolean(status?.house_on) && status.speakers.some((one) => one.state === "in_multiroom");
    button.setAttribute("aria-pressed", on ? "true" : "false");
    paintBusy(button, housePowerSpins(status));
  });
  return button;
}

export function stepButton(steps) {
  const back = steps < 0;
  const button = el("button", { type: "button", class: "step", "aria-label": t(back ? "main.prev" : "main.next"), onclick: () => step(steps) }, icon(back ? "prev" : "next"));
  follow(button, () => paintBusy(button, stepping(steps)));
  return button;
}

// One press moves every speaker in multiroom by the step the house is set to, and the slider by
// as much as it was moved; the level shown is their mean, "-" while none of them is in it.
export function houseVolume() {
  const value = el("span", { class: "volume-value" });
  const level = el("div", { class: "volume-level" });
  const slider = volumeSlider({ key: HOUSE_VOLUME, value, level, label: t("main.houseVolume"), send: (step) => slideVolume(houseLevel(), step) });
  const press = (direction) => {
    slider.stop();
    pressVolume(houseLevel(), direction);
  };
  const down = el("button", { type: "button", class: "volume-step", "aria-label": t("main.volDown"), onclick: () => press(-1) }, "\u2212");
  const up = el("button", { type: "button", class: "volume-step", "aria-label": t("main.volUp"), onclick: () => press(1) }, "+");
  const card = el(
    "section",
    { class: "card volume-card" },
    el("div", { class: "card-head" }, el("h2", { class: "card-title" }, t("main.houseVolume")), value),
    el(
      "div",
      { class: "volume-row" },
      down,
      slider.track,
      up,
    ),
    el("p", { class: "muted small" }, t("main.volNote")),
  );
  follow(card, (status) => {
    slider.paint(status?.volume ?? null);
    paintBusy(down, turning(HOUSE_VOLUME, -1));
    paintBusy(up, turning(HOUSE_VOLUME, 1));
  });
  return card;
}
