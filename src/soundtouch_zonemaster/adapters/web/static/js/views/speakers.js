// Speakers: one card per box the house knows, named and described by /api/v1/status. Every control
// on it (power, multiroom or on its own, volume) shows the "Not integrated yet" notice in M3.
import { add, el, replace } from "../dom.js";
import { icon } from "../icons.js";
import { plural, t } from "../i18n.js";
import { header, mount, sayError, statusLine } from "../chrome.js";
import { follow, loadStatus } from "../house.js";
import { soon } from "./overlay.js";

// A list with one node for each speaker the house names, kept for as long as it names the same ones:
// only ``paint`` follows the status, so a press or the keyboard's focus on one is not lost to it.
// ``build(speaker)`` gives {node, paint(speaker)}; ``none`` is what the list shows for no speaker.
export function eachSpeaker(attrs, build, none = null) {
  const list = el("div", attrs);
  let named = null;
  let built = [];
  follow(list, (status) => {
    if (status === null) return;
    const names = JSON.stringify(status.speakers.map(({ name }) => name));
    if (names !== named) {
      named = names;
      built = status.speakers.map(build);
      replace(list, built.length ? built.map(({ node }) => node) : none);
    }
    for (const [index, speaker] of status.speakers.entries()) built[index].paint(speaker);
  });
  return list;
}

export async function renderSpeakers() {
  const view = mount("speakers");
  const summary = el("p", { class: "page-sub" });
  const line = statusLine();
  add(view.root, header(t("speakers.title"), summary), eachSpeaker({ class: "speaker-cards" }, card, el("p", { class: "muted empty" }, t("speakers.none"))), line);
  follow(summary, (status) => {
    summary.textContent = status ? plural("speakers.summary", status.speakers.filter((one) => one.state === "in_multiroom").length) : "";
  });
  try {
    await loadStatus();
  } catch (error) {
    if (view.alive()) sayError(line, error);
  }
}

function card({ name }) {
  const state = el("span", { class: "speaker-state" });
  const group = soon({ class: "pair-button is-group" }, t("speakers.state.in_multiroom"));
  const alone = soon({ class: "pair-button is-alone" }, t("speakers.state.on_its_own"));
  const node = el(
    "section",
    {},
    el(
      "div",
      { class: "speaker-card-head" },
      el("div", { class: "speaker-text" }, el("h2", { class: "speaker-card-name" }, name), state),
      soon({ class: "power-pill", "aria-label": t("speakers.power", { name }) }, icon("power")),
    ),
    el("div", { class: "segment-pair" }, group, alone),
    el(
      "div",
      { class: "volume-row" },
      soon({ class: "volume-step", "aria-label": t("speakers.down", { name }) }, "\u2212"),
      el("div", { class: "volume-meter" }, el("div", { class: "volume-label" }, el("span", {}, t("speakers.volume")), el("span", { class: "volume-value" }, "-")), el("div", { class: "volume-track" })),
      soon({ class: "volume-step", "aria-label": t("speakers.up", { name }) }, "+"),
    ),
  );
  const paint = (speaker) => {
    node.className = `speaker-card state-${speaker.state}`;
    state.textContent = t(`speakers.state.${speaker.state}`);
    group.setAttribute("aria-pressed", speaker.state === "in_multiroom" ? "true" : "false");
    alone.setAttribute("aria-pressed", speaker.state === "on_its_own" ? "true" : "false");
  };
  return { node, paint };
}
