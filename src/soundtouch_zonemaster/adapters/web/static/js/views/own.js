// Own channels and favourites are one screen with two halves (#/own and #/favourites): the
// house's own channel list, and the library stations somebody starred.
import { api } from "../api.js";
import { add, el, replace } from "../dom.js";
import { icon } from "../icons.js";
import { t } from "../i18n.js";
import { backHeader, mount, sayError, statusLine } from "../chrome.js";
import { lastStatus } from "../house.js";
import { soon } from "./overlay.js";

export function switcher(active) {
  const half = (name, href, label) => el("a", { class: "segment", href, "aria-current": active === name ? "page" : false }, label);
  return el("nav", { class: "segments" }, half("own", "#/own", t("own.own")), half("favourites", "#/favourites", t("own.fav")));
}

export async function renderOwn() {
  const view = mount("own");
  const rows = el("div", { class: "rows" });
  const line = statusLine();
  add(view.root, backHeader(), switcher("own"), el("p", { class: "muted intro" }, t("own.ownIntro")), rows, line);
  let body;
  try {
    body = await api.channels();
  } catch (error) {
    if (view.alive()) sayError(line, error);
    return;
  }
  if (!view.alive()) return;
  const on = lastStatus()?.now.number;
  replace(rows, body.channels.length ? body.channels.map((channel) => channelRow(channel, channel.number === on)) : el("p", { class: "muted empty" }, t("own.none")));
}

function channelRow(channel, playing) {
  return el(
    "div",
    { class: playing ? "row-station is-playing" : "row-station" },
    el(
      "div",
      { class: "row-main" },
      el("span", { class: "rank wide" }, channel.number),
      el("span", { class: "row-text" }, el("span", { class: "row-name" }, channel.name), el("span", { class: "row-meta" }, t(channel.kind === "mpd" ? "own.music" : "own.radio"))),
      soon({ class: "play", "aria-label": t(playing ? "play.playing" : "play.label", { name: channel.name }) }, icon(playing ? "bars" : "play")),
    ),
  );
}
