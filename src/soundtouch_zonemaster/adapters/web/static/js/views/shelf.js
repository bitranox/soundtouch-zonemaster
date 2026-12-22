// One shelf, a style or a country: its top six by default, or one filter of it ("Country" on a
// genre shelf, "Genre" on a country shelf). A filtered list shows each station's permanent number;
// the short numbers always name the whole shelf's top six.
import { api } from "../api.js";
import { add, el, paintBusy, replace } from "../dom.js";
import { icon } from "../icons.js";
import { countryName, plural, t } from "../i18n.js";
import { backHeader, heart, mount, sayError, statusLine } from "../chrome.js";
import { go } from "../router.js";
import { follow, knownShelves, lastStatus, loadFavourites, styleName, topSix } from "../house.js";
import { soon } from "./overlay.js";
import { pauseHouse, pausing, playButton, pressesItsPlay, rowPlays } from "./play.js";

const SEP = " \u00b7 ";

export async function renderShelf({ parts, query }) {
  const [kind, key] = parts;
  const only = query.get("only") || "";
  const view = mount("shelf");
  const line = statusLine();
  add(view.root, backHeader(), line);
  let page;
  try {
    [page] = await Promise.all([api.shelf(kind, key, only, 0), knownShelves(), loadFavourites().catch(() => null)]);
  } catch (error) {
    if (view.alive()) sayError(line, error);
    return;
  }
  if (!view.alive()) return;
  const shelf = { kind, key };
  const rows = el("div", { class: "rows" });
  const more = el("div", { class: "more" });
  const filtered = Boolean(page.only);
  line.remove();
  add(view.root, 
    shelfHead(page),
    filterPicker(page),
    kind === "style" ? playOn() : null,
    rows,
    more,
    filtered || kind === "country" ? el("p", { class: "muted small" }, numbersNote(page)) : null,
    line,
  );
  appendRows(page, { shelf, rows, more, line, view });
}

function shelfHead(page) {
  const s = page.shelf;
  const title = s.kind === "style" ? el("h1", { class: "page-title big" }, s.name) : el("div", { class: "country-title" }, el("span", { class: "country-code big" }, s.code ?? s.name), el("h1", { class: "page-title big" }, countryName(s.name)));
  return el("div", { class: "shelf-head" }, title, el("p", { class: "page-sub" }, shelfSub(page)));
}

function shelfSub(page) {
  const s = page.shelf;
  if (!page.only) {
    const values = { stations: plural("count.stations", s.stations), ...topSix(s.number) };
    return t(s.kind === "style" ? "stations.subAll" : "country.subAll", values);
  }
  const head = s.kind === "style" ? t("stations.subOne", { shelf: s.name, country: countryName(page.only) }) : t("country.subOne", { genre: styleName(page.only) || page.only });
  return head + SEP + plural("count.stations", page.total);
}

function numbersNote(page) {
  const values = { shelf: page.shelf.name, ...topSix(page.shelf.number) };
  return t(page.shelf.kind === "style" ? "stations.numbersNote" : "country.numbersNote", values);
}

function facetName(page, value) {
  return page.shelf.kind === "style" ? countryName(value) : styleName(value) || value;
}

function filterPicker(page) {
  const label = t(page.shelf.kind === "style" ? "stations.country" : "country.genre");
  const allText = t(page.shelf.kind === "style" ? "stations.allC" : "country.all");
  const list = el("div", { class: "options", role: "listbox", "aria-label": label, hidden: true });
  const toggle = el(
    "button",
    { type: "button", class: page.only ? "picker is-filtered" : "picker", "aria-expanded": "false", "aria-haspopup": "listbox" },
    el("span", { class: "muted" }, label),
    el("span", { class: "picker-value" }, page.only ? facetName(page, page.only) : allText),
    icon("chevron"),
  );
  toggle.addEventListener("click", () => {
    const open = toggle.getAttribute("aria-expanded") !== "true";
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    list.hidden = !open;
  });
  const choose = (value) => go(`#/shelf/${page.shelf.kind}/${page.shelf.key}${value ? `?only=${encodeURIComponent(value)}` : ""}`);
  replace(list, option(t("filter.all"), "", String(page.shelf.stations), !page.only, () => choose("")), page.facets.map((facet) =>
    option(facetName(page, facet.value), page.shelf.kind === "style" ? facet.value : "", String(facet.stations), facet.value === page.only, () => choose(facet.value))));
  return el("div", { class: "picker-wrap" }, toggle, list);
}

function option(name, code, count, selected, onclick) {
  return el(
    "button",
    { type: "button", role: "option", class: "option", "aria-selected": selected ? "true" : "false", onclick },
    code ? el("span", { class: "option-code" }, code) : null,
    el("span", { class: "option-name" }, name),
    el("span", { class: "muted small" }, count),
  );
}

function playOn() {
  const speakers = lastStatus()?.speakers ?? [];
  return el(
    "div",
    { class: "play-on" },
    el("span", { class: "muted small" }, t("stations.playOn")),
    el("div", { class: "chips" }, soon({ class: "chip is-selected", "aria-pressed": "true" }, t("stations.group")), speakers.map((one) => soon({ class: "chip", "aria-pressed": "false" }, one.name))),
  );
}

function appendRows(page, target) {
  const start = target.rows.childElementCount;
  if (!page.rows.length && !start) target.rows.append(el("p", { class: "muted empty" }, t("shelf.empty")));
  target.rows.append(...page.rows.map((row, index) => stationRow({
    station: row.station, name: row.name, shelf: target.shelf, number: row.number, rank: String(start + index + 1), stop: target.shelf.kind === "style",
    meta: [target.shelf.kind === "style" ? countryName(row.country) : "", t("dial.number", { number: row.short ?? row.number })].filter(Boolean).join(SEP),
  })));
  replace(target.more, page.next_after === null ? null : el("button", { type: "button", class: "more-button", onclick: () => more(page, target) }, t("shelf.more")));
}

async function more(page, target) {
  try {
    const next = await api.shelf(target.shelf.kind, target.shelf.key, page.only || "", page.next_after);
    if (target.view.alive()) appendRows(next, target);
  } catch (error) {
    if (target.view.alive()) sayError(target.line, error);
  }
}

// One station row, the same on a shelf, in search and in favourites: rank, name, meta, heart, play.
// ``number`` is the station's own, never its rank in the top six: a rank goes to another station
// when the library is updated, and an open page would play that one under this name.
export function stationRow({ station, name, shelf, number, rank = null, meta = "", dimmed = false, stop = false }) {
  const plays = (now) => now.station === station;
  const keep = heart(() => ({ station, shelf, name }));
  const play = playButton({ number, name, plays });
  const row = el(
    "div",
    { class: "row-main" },
    rank === null ? null : el("span", { class: "rank" }, rank),
    el("span", { class: "row-text" }, el("span", { class: "row-name" }, name), el("span", { class: "row-meta" }, meta)),
    keep,
    play,
  );
  pressesItsPlay(row, play, keep);
  const actions = el("div", { class: "row-actions" });
  const card = el("div", { class: dimmed ? "row-station is-dimmed" : "row-station" }, row, stop ? actions : null);
  const stopping = el("button", { type: "button", class: "stop-button", onclick: () => pauseHouse() }, t("stations.stop"));
  let playing = false;
  follow(card, (status) => {
    const before = playing;
    playing = rowPlays(status, number, plays);
    paintBusy(stopping, playing && pausing());
    card.classList.toggle("is-playing", playing);
    if (playing !== before) replace(actions, playing ? stopping : null); // left alone, it keeps its press
  });
  return card;
}
