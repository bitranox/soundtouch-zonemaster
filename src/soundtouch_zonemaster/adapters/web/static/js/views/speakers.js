// Speakers: one card per box the house knows, named and described by /api/v1/status. Every control
// on it (power, multiroom or on its own, volume) shows the "Not integrated yet" notice in M3.
import { add, el, replace } from "../dom.js";
import { icon } from "../icons.js";
import { plural, t } from "../i18n.js";
import { header, mount, sayError, statusLine } from "../chrome.js";
import { lastStatus, loadStatus } from "../house.js";
import { soon } from "./overlay.js";

export async function renderSpeakers() {
  const view = mount("speakers");
  const head = el("div");
  const cards = el("div", { class: "speaker-cards" });
  const line = statusLine();
  add(view.root, head, cards, line);
  const paint = (status) => {
    replace(head, header(t("speakers.title"), plural("speakers.summary", status.speakers.filter((one) => one.state === "in_multiroom").length)));
    replace(cards, status.speakers.length ? status.speakers.map(card) : el("p", { class: "muted empty" }, t("speakers.none")));
  };
  if (lastStatus()) paint(lastStatus());
  else replace(head, header(t("speakers.title")));
  try {
    const status = await loadStatus();
    if (view.alive()) paint(status);
  } catch (error) {
    if (view.alive()) sayError(line, error);
  }
}

function card(speaker) {
  const name = speaker.name;
  const pressed = (state) => (speaker.state === state ? "true" : "false");
  return el(
    "section",
    { class: `speaker-card state-${speaker.state}` },
    el(
      "div",
      { class: "speaker-card-head" },
      el("div", { class: "speaker-text" }, el("h2", { class: "speaker-card-name" }, name), el("span", { class: "speaker-state" }, t(`speakers.state.${speaker.state}`))),
      soon({ class: "power-pill", "aria-label": t("speakers.power", { name }) }, icon("power")),
    ),
    el(
      "div",
      { class: "segment-pair" },
      soon({ class: "pair-button is-group", "aria-pressed": pressed("in_multiroom") }, t("speakers.state.in_multiroom")),
      soon({ class: "pair-button is-alone", "aria-pressed": pressed("on_its_own") }, t("speakers.state.on_its_own")),
    ),
    el(
      "div",
      { class: "volume-row" },
      soon({ class: "volume-step", "aria-label": t("speakers.down", { name }) }, "\u2212"),
      el("div", { class: "volume-meter" }, el("div", { class: "volume-label" }, el("span", {}, t("speakers.volume")), el("span", { class: "volume-value" }, "-")), el("div", { class: "volume-track" })),
      soon({ class: "volume-step", "aria-label": t("speakers.up", { name }) }, "+"),
    ),
  );
}
