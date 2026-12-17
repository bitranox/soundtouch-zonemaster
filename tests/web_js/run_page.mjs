// Runs one scenario of the page's real scripts under node and prints what the page showed, as JSON.
//   node run_page.mjs <static dir> <answers.json> <scenario>
// <static dir> is a copy of the page's static files beside a package.json saying "type": "module";
// <answers.json> maps an API path (without its query) to the body the house answers it with.
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

import { installDom, Refusal, settle } from "./fake_dom.mjs";

const [staticDir, answersPath, scenario] = process.argv.slice(2);
const answers = JSON.parse(await readFile(answersPath, "utf-8"));

const asked = []; // every request but a read: [method, path, type, body], as the house would get it
let house = () => ({}); // what the house answers such a request with; a scenario sets its own

const regions = installDom(async (path, { method = "GET", headers = {}, body } = {}) => {
  if (path.startsWith("/static/")) return JSON.parse(await readFile(join(staticDir, path.slice("/static/".length)), "utf-8"));
  if (method === "GET") return answers[path.split("?")[0]];
  const sent = body === undefined ? null : JSON.parse(body);
  asked.push([method, path, headers["Content-Type"], sent]);
  return house(path, sent);
});

const page = (name) => import(pathToFileURL(join(staticDir, "js", name)).href);
const { startI18n, language } = await page("i18n.js");
const { langChip } = await page("chrome.js");
const { route, show } = await page("router.js");
const { renderSearch } = await page("views/search.js");
const { renderBrowse } = await page("views/browse.js");
const { nowCard } = await page("views/main.js");
const { zonePlays } = await page("house.js");

async function settled() {
  for (let turn = 0; turn < 5; turn += 1) await settle();
}

async function open(hash) {
  location.hash = hash;
  show();
  await settled();
}

// The whole page, started the way the browser starts it, with the house in ``status``.
async function startPage(status, hash) {
  answers["/api/v1/status"] = status;
  location.hash = hash;
  await page("main.js");
  await settled();
}

const PLAYING = { house_on: true, speakers: [{ name: "Room1", state: "in_multiroom" }] };
const SILENT = { house_on: true, speakers: [{ name: "Room1", state: "not_in_multiroom" }] };

function statusOf(zone, now = {}) {
  return { library: null, languages: ["en"], now: { number: null, name: null, station: null, shelf: null, ...now }, ...zone };
}

const played = (outcome, more = {}) => ({ outcome, number: "31211", name: "Wahl", instead: false, switched_on: false, ...more });
const pressed = (node) => node.getAttribute("aria-pressed");

// Holds back every timer of half a second or more and answers the list of their delays.
function heldTimers() {
  const later = [];
  const sleep = globalThis.setTimeout;
  globalThis.setTimeout = (run, ms, ...rest) => (ms >= 500 ? later.push(ms) : sleep(run, ms, ...rest));
  return later;
}

const button = (node) => ({ label: node.getAttribute("aria-label"), busy: node.getAttribute("aria-busy") });
const toast = () => regions.toast.textContent;

const scenarios = {
  // The meta line of every search hit, as the row shows it.
  async search() {
    await open("#/search?q=wahl");
    return { metas: regions.app.byClass("row-meta").map((meta) => meta.textContent) };
  },
  // The "Not integrated yet" notice raised on one screen, then the person moves to another.
  async toast() {
    await open("#/search");
    const [books] = regions.rail.byClass("tab-books");
    books.click();
    await settle();
    const raised = regions.toast.textContent;
    await open("#/browse");
    return { raised, after: regions.toast.textContent };
  },
  // A person who chose German comes back while the house cannot say which languages it offers,
  // then again once it can; then taps the language chip.
  async language() {
    localStorage.setItem("zonemaster.language", "de");
    await startI18n(["en"]);
    const unanswered = { shown: language(), kept: localStorage.getItem("zonemaster.language") };
    await startI18n(["en", "de", "ru"]);
    const recovered = { shown: language(), kept: localStorage.getItem("zonemaster.language") };
    langChip().click();
    for (let turn = 0; turn < 5; turn += 1) await settle();
    return { unanswered, recovered, picked: { shown: language(), kept: localStorage.getItem("zonemaster.language") } };
  },
  // A tap on the first hit while nothing plays: what is asked, and what the page shows while the
  // house asks the station, after a second tap on the same button, and once it has answered.
  async playHit() {
    const later = heldTimers();
    await startPage(statusOf(SILENT), "#/search?q=wahl");
    let answer;
    house = () => new Promise((resolve) => (answer = resolve));
    const [first] = regions.app.byClass("play");
    const before = button(first);
    first.click();
    await settled();
    const asking = { ...button(first), toast: toast() };
    first.click();
    await settled();
    answers["/api/v1/status"] = statusOf(PLAYING, { number: "31211", name: "Wahl", station: "s1" });
    later.length = 0;
    answer(played("playing"));
    await settled();
    const row = regions.app.byClass("row-station")[0].classList.contains("is-playing");
    return { asked, before, asking, after: { ...button(first), toast: toast(), row }, later };
  },
  // What a person reads for every answer the house can give.
  async playTexts() {
    await startPage(statusOf(SILENT), "#/search?q=wahl");
    const texts = {};
    const cases = {
      playing: played("playing"),
      instead: played("playing", { name: "Second", instead: true }),
      waiting: played("waiting"),
      switchedOn: played("waiting", { switched_on: true }),
      no_audio: played("no_audio"),
      overtaken: played("overtaken"),
      switched_off: played("switched_off"),
      still_asking: played("still_asking", { name: null }),
      no_such_number: new Refusal(404, "no_such_number"),
      busy: new Refusal(429, "busy"),
    };
    for (const [name, answer] of Object.entries(cases)) {
      house = () => answer;
      regions.app.byClass("play")[0].click();
      await settled();
      texts[name] = toast();
    }
    return texts;
  },
  // Two stations tapped one after the other: the first answer, "overtaken", is not worth a word.
  async playTwo() {
    await startPage(statusOf(SILENT), "#/search?q=wahl");
    const answer = {};
    house = (_path, { number }) => new Promise((resolve) => (answer[number] = resolve));
    const [first, second] = regions.app.byClass("play");
    first.click();
    second.click();
    await settled();
    const busy = [button(first).busy, button(second).busy];
    answer["31211"](played("overtaken"));
    await settled();
    const between = toast();
    answer["21112"](played("playing", { name: "Second" }));
    await settled();
    return { busy, between, after: toast() };
  },
  // Every other Play button: an own channel, a shelf's top six by the station's own number, a favourite that has none any
  // more, the main button on the selected number.
  async playEverywhere() {
    await startPage(statusOf(SILENT, { number: "12", name: "Twelve" }), "#/own");
    house = () => played("waiting");
    const press = async (hash, name) => {
      await open(hash);
      regions.app.byClass(name)[0].click();
      await settled();
    };
    await press("#/own", "play");
    await press("#/shelf/style/11", "play");
    await press("#/favourites", "play");
    await press("#/", "play-stop");
    return asked.map(([, , , body]) => body.number);
  },
  // The power button of the main screen and of the tablet's rail: pressed while the house is on,
  // what a tap asks for in each state, and when the status is read again.
  async power() {
    const later = heldTimers();
    await startPage(statusOf(PLAYING), "#/");
    house = () => ({ changed: true });
    const [main] = regions.app.byClass("power");
    const [rail] = regions.rail.byClass("power");
    const on = [pressed(main), pressed(rail)];
    later.length = 0;
    main.click();
    await settled();
    const said = [toast()];
    const looks = [...later];
    answers["/api/v1/status"] = statusOf({ ...PLAYING, house_on: false });
    await open("#/");
    const off = [pressed(regions.app.byClass("power")[0]), pressed(regions.rail.byClass("power")[0])];
    regions.rail.byClass("power")[0].click();
    await settled();
    said.push(toast());
    return { on, off, asked: asked.map(([, path, , body]) => [path, body]), said, looks };
  },
  // Every button that stops: the main one, a playing row's and the one under it; then the main
  // button of a house that is on no number yet, which only switches it on.
  async stop() {
    const now = { number: "21117", name: "Wahl", station: "s2", shelf: { kind: "style", key: "11" } };
    await startPage(statusOf(PLAYING, now), "#/");
    house = () => ({ changed: true });
    regions.app.byClass("play-stop")[0].click();
    await open("#/shelf/style/11");
    const { label } = button(regions.app.byClass("play")[0]);
    regions.app.byClass("play")[0].click();
    regions.app.byClass("stop-button")[0].click();
    await settled();
    answers["/api/v1/status"] = statusOf({ ...SILENT, house_on: false });
    await open("#/");
    regions.app.byClass("play-stop")[0].click();
    await settled();
    return { label, asked: asked.map(([, path, , body]) => [path, body]), toast: toast() };
  },
  // Previous and next: what they ask for, and what a person reads for every answer.
  async steps() {
    await startPage(statusOf(PLAYING, { number: "12", name: "Twelve" }), "#/");
    const [previous, next] = regions.app.byClass("step");
    const labels = [button(previous).label, button(next).label];
    const texts = {};
    const cases = {
      playing: played("playing"),
      stepped: played("stepped", { name: "Book" }),
      nowhere: played("nowhere", { name: null }),
      nobody: played("nobody", { name: "Book" }),
      not_ready: played("not_ready", { name: "Book" }),
      switched_off: played("switched_off", { name: null }),
      still_asking: played("still_asking", { name: null }),
    };
    for (const [name, answer] of Object.entries(cases)) {
      let give;
      house = () => new Promise((resolve) => (give = resolve));
      (name === "nowhere" ? previous : next).click();
      await settled();
      texts.asking = toast();
      give(answer);
      await settled();
      texts[name] = toast();
    }
    return { labels, asked: asked.map(([, path, , body]) => [path, body.steps]), texts };
  },
  // The volume: the level shown, with and without one, and what + and - ask for.
  async volume() {
    const later = heldTimers();
    await startPage({ ...statusOf(PLAYING), volume: 24, volume_step: 3 }, "#/");
    const shown = () => [regions.app.byClass("volume-value")[0].textContent, regions.app.byClass("volume-level")[0].properties.get("--level")];
    const level = shown();
    const [down, up] = regions.app.byClass("volume-step");
    house = () => ({});
    later.length = 0;
    down.click();
    await settled();
    const looks = [...later];
    house = () => new Refusal(409, "nobody");
    up.click();
    await settled();
    const refused = toast();
    answers["/api/v1/status"] = { ...statusOf(SILENT), volume: null, volume_step: 3 };
    await open("#/");
    return { level, none: shown(), asked: asked.map(([, path, , body]) => [path, body.step]), looks, refused };
  },
  // The now card's label and whether the zone counts as playing, for the house off, on with no
  // box in multiroom, and on with one box in multiroom.
  async nowLabel() {
    const now = { number: "6", name: "Radio", station: null, shelf: null };
    const speakers = (states) => states.map((state, index) => ({ name: `Box ${index}`, state }));
    const cases = {
      off: { house_on: false, now, speakers: speakers(["in_multiroom"]) },
      nobody: { house_on: true, now, speakers: speakers(["not_in_multiroom", "on_its_own"]) },
      one: { house_on: true, now, speakers: speakers(["not_in_multiroom", "in_multiroom"]) },
    };
    const shown = {};
    for (const [key, status] of Object.entries(cases)) {
      shown[key] = { label: nowCard(status, null).byClass("now-label")[0].textContent, plays: zonePlays(status) };
    }
    return shown;
  },
};

// Scenarios that start the language themselves.
const ownStart = new Set(["language", "playHit", "playTexts", "playTwo", "playEverywhere", "power", "stop", "steps", "volume"]);

if (!ownStart.has(scenario)) await startI18n(["en"]);
route("search", renderSearch);
route("browse", renderBrowse);
const shown = await scenarios[scenario]();
process.stdout.write(`${JSON.stringify(shown)}\n`);
process.exit(0);
