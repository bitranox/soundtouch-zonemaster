// Runs one scenario of the page's real scripts under node and prints what the page showed, as JSON.
//   node run_page.mjs <static dir> <answers.json> <scenario>
// <static dir> is a copy of the page's static files beside a package.json saying "type": "module";
// <answers.json> maps an API path (without its query) to the body the house answers it with.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

import { installDom, passTime, Refusal, settle } from "./fake_dom.mjs";

const [staticDir, answersPath, scenario] = process.argv.slice(2);
const answers = JSON.parse(readFileSync(answersPath, "utf-8"));

const asked = []; // every request but a read: [method, path, type, body], as the house would get it
let house = () => ({}); // what the house answers such a request with; a scenario sets its own

const regions = installDom(async (path, { method = "GET", headers = {}, body } = {}) => {
  // Read at once: settled() counts turns, and a read left to node's thread pool takes as long as the machine is busy.
  if (path.startsWith("/static/")) return JSON.parse(readFileSync(join(staticDir, path.slice("/static/".length)), "utf-8"));
  if (method === "GET") return answers[path.split("?")[0]];
  const sent = body === undefined ? null : JSON.parse(body);
  asked.push([method, path, headers["Content-Type"], sent]);
  return house(path, sent);
});

const page = (name) => import(pathToFileURL(join(staticDir, "js", name)).href);
const { startI18n, language, plural, t, use } = await page("i18n.js");
const { route, show } = await page("router.js");
const { renderSearch } = await page("views/search.js");
const { renderBrowse } = await page("views/browse.js");
const { refreshStatus } = await page("views/main.js");
const { play, pauseHouse } = await page("views/play.js");
const { api } = await page("api.js");
const { lastStatus, zonePlays } = await page("house.js");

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
  return { library: null, languages: ["en"], now: { number: null, name: null, station: null, shelf: null, ...now }, play_bound_s: 20, ...zone };
}

const played = (outcome, more = {}) => ({ outcome, number: "31211", name: "Wahl", instead: false, switched_on: false, ...more });
const pressed = (node) => node.getAttribute("aria-pressed");
const nowOn = (station, number, name) => ({ number, name, station, shelf: { kind: "style", key: "11" } });

// A finger or the mouse on the volume bar of ``slider``, as a browser delivers it: a bar that is
// dragged by its handle takes the presses itself (its stylesheet hides the browser's own slider from
// them), any other leaves them to that slider, which jumps to the finger at once.
function fingerOn(slider, pointerId = 1) {
  const track = slider.parentNode;
  const fire = (type, clientX, more = {}) => {
    const dragged = track.classList.contains("is-drag");
    (dragged ? track : slider).fire(type, { pointerId, button: 0, clientX, ...more });
    if (dragged || !["pointerdown", "pointermove"].includes(type)) return;
    slider.value = String(Math.round((100 * clientX) / slider.box.width));
    slider.fire("input");
  };
  return {
    down: (x, more) => fire("pointerdown", x, more),
    move: (x) => fire("pointermove", x),
    up: (x) => {
      fire("pointerup", x);
      if (!track.classList.contains("is-drag")) slider.fire("change");
    },
    cancel: (x) => fire("pointercancel", x), // the browser took the gesture for a scroll
    lose: (x) => fire("lostpointercapture", x),
  };
}
const placeBar = (slider, box = { left: 0, right: 200, width: 200 }) => (slider.box = slider.parentNode.box = box);
const barLevel = (slider) => slider.parentNode.byClass("volume-level")[0].properties.get("--level");
const heartOf = (node) => [node.getAttribute("aria-label"), pressed(node), node.getAttribute("aria-busy")];

// Holds back every timer of half a second or more: ``delays()`` are the ones still to come, in the
// order they were set, ``forget()`` drops them all, ``pass(ms)`` is the moment those of ``ms`` fire.
function heldTimers(from = 500) {
  const held = new Map();
  const { setTimeout: sleep, clearTimeout: wake } = globalThis;
  let count = 0;
  globalThis.setTimeout = (run, ms, ...rest) => {
    if (!(ms >= from)) return sleep(run, ms, ...rest);
    count += 1;
    held.set(`held-${count}`, { run, ms });
    return `held-${count}`;
  };
  globalThis.clearTimeout = (timer) => (held.delete(timer) ? undefined : wake(timer));
  return {
    delays: () => [...held.values()].map(({ ms }) => ms),
    forget: () => held.clear(),
    async pass(ms) {
      for (const [timer, one] of [...held]) {
        if (one.ms !== ms || !held.delete(timer)) continue;
        one.run();
      }
      await settled();
    },
    // Only the one of ``ms`` that was set first.
    async passOne(ms) {
      const [timer, one] = [...held].find(([, waiting]) => waiting.ms === ms);
      held.delete(timer);
      one.run();
      await settled();
    },
  };
}

const box = (index, state) => ({ id: `AABBCC0000A${index}`, name: `Room${index}`, state, power: "on", volume: 20, protected: false });

// The house's settings as configured, but for each ``name, value`` pair somebody set.
function settingsWith(...set) {
  const settings = structuredClone(answers["configured settings"]);
  for (let at = 0; at < set.length; at += 2) Object.assign(settings.settings[set[at]], { value: set[at + 1], set_by: "app" });
  return settings;
}

const never = () => new Promise(() => {}); // a house that takes the request and never answers it
const askedFor = () => asked.map(([, path, , body]) => [path, body]);

const button = (node) => ({ label: node.getAttribute("aria-label"), busy: node.getAttribute("aria-busy") });
const toast = () => regions.toast.textContent;

// A fetch whose request the house takes and never answers; it ends only by the page's own abort.
function unanswering(path, options, answering) {
  if (path.startsWith("/static/")) return answering(path, options);
  return new Promise((_resolve, reject) => options.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))));
}

// A house that does at once what it is asked, and says so in its next status.
function quickHouse(now) {
  return (path) => {
    if (path.endsWith("/pause")) answers["/api/v1/status"] = { ...answers["/api/v1/status"], paused: true };
    if (path.endsWith("/off")) answers["/api/v1/status"] = statusOf(SILENT, now);
    if (path.endsWith("/play")) answers["/api/v1/status"] = statusOf(PLAYING, now);
    return path.endsWith("/play") ? played("playing") : { changed: true };
  };
}

// Three speakers of one house: the first in multiroom, the others off; each argument changes one of them.
function roomsZone(...changes) {
  const off = { state: "not_in_multiroom", power: "standby", volume: null };
  const rooms = [box(1, "in_multiroom"), { ...box(2), ...off }, { ...box(3), ...off }];
  return { house_on: true, volume: 20, volume_step: 2, speakers: rooms.map((one, index) => ({ ...one, ...changes[index] })) };
}

// The house takes every request and answers it only when the scenario says so: the next one in the
// order they came, one by its place, or the last.
function heldAnswers() {
  const open = [];
  house = () => new Promise((resolve) => open.push({ resolve, waiting: true }));
  const at = async (index, answer) => {
    open[index].waiting = false;
    open[index].resolve(answer);
    await settled();
  };
  return {
    at,
    next: (answer) => at(open.findIndex(({ waiting }) => waiting), answer),
    last: (answer) => at(open.length - 1, answer),
    refuse: (index) => at(index, new Refusal(503, "unavailable")),
  };
}

// Status reads that come back only when the scenario says so, by their order.
function heldReads() {
  const open = [];
  const answering = globalThis.fetch;
  globalThis.fetch = (path, options) => (path === "/api/v1/status" ? new Promise((resolve) => open.push(resolve)) : answering(path, options));
  return {
    begun: () => open.length,
    async answer(index, status) {
      open[index]({ ok: true, status: 200, json: async () => status });
      await settled();
    },
  };
}

// The one speaker in multiroom at ``level``, which is then the house's too.
const roomAt = (level) => ({ ...roomsZone({ volume: level }), volume: level });

async function read(zone, now) {
  answers["/api/v1/status"] = statusOf(zone, now);
  await refreshStatus();
  await settled();
}

async function tapTile(index) {
  passTime(1000);
  regions.app.byClass("speaker-tile")[index].click();
  await settled();
}

const keepPressMode = (mode) => localStorage.setItem("zonemaster.pressFeedback", mode);
// The main button holds both icons, and the stylesheet shows the one the body's class asks for.
function playIcon(node) {
  if (node.classList.contains("play-stop")) return document.body.classList.contains("zone-plays") ? "pause" : "play";
  return node.byClass("icon-pause").length ? "pause" : "play";
}
const busyOf = (node) => node.getAttribute("aria-busy") === "true";

// What the main screen shows of one speaker: its tile, its row in the tablet's column, and the
// house's line and power button.
function roomLook(index) {
  const tile = regions.app.byClass("speaker-tile")[index];
  const row = regions.aside.byClass("speaker-row")[index];
  return {
    tile: [tile.dataset.state, pressed(tile), busyOf(tile)],
    row: [row.className, pressed(row.byClass("mini")[3]), busyOf(row.byClass("mini")[3])],
    house: [regions.app.byClass("page-sub")[0].textContent, pressed(regions.app.byClass("power")[0])],
  };
}

// The same of its card on the speakers screen: the state line, the power pill and the two buttons, with the summary.
function cardLook(index) {
  const card = regions.app.byClass("speaker-card")[index];
  const buttons = ["power-pill", "is-group", "is-alone"].map((name) => card.byClass(name)[0]);
  return { state: card.byClass("speaker-state")[0].textContent, buttons: buttons.map((one) => [pressed(one), busyOf(one)]), summary: regions.app.byClass("page-sub")[0].textContent };
}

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
  // then again once it can; then picks another.
  async language() {
    localStorage.setItem("zonemaster.language", "de");
    await startI18n(["en"]);
    const unanswered = { shown: language(), kept: localStorage.getItem("zonemaster.language") };
    await startI18n(["en", "de", "fr", "ru"]);
    const recovered = { shown: language(), kept: localStorage.getItem("zonemaster.language") };
    await use("fr");
    return { unanswered, recovered, picked: { shown: language(), kept: localStorage.getItem("zonemaster.language"), says: t("meta.name") } };
  },
  // A counted text in each of the languages whose plural rule has a form of its own for whole millions.
  async millions() {
    await startI18n(["en", "es", "fr", "it"]);
    const counted = {};
    for (const code of ["es", "fr", "it"]) {
      await use(code);
      counted[code] = [0, 1, 2, 1000000].map((count) => plural("count.stations", count));
    }
    return counted;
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
    later.forget();
    answer(played("playing"));
    await settled();
    const row = regions.app.byClass("row-station")[0].classList.contains("is-playing");
    const icons = ["icon-pause", "icon-stop", "icon-bars", "icon-play"].filter((name) => first.byClass(name).length);
    return { asked, before, asking, after: { ...button(first), toast: toast(), row }, icons, later: later.delays() };
  },
  // What a person reads for every answer the house can give.
  async playTexts() {
    await startPage(statusOf(SILENT), "#/search?q=wahl");
    const texts = {};
    const cases = {
      playing: played("playing"),
      instead: played("playing", { name: "Second", instead: true }),
      waiting: played("waiting", { waiting_for: "no_speaker" }),
      waitingPort: played("waiting", { waiting_for: "zone_port_held" }),
      waitingMultiroom: played("waiting", { waiting_for: "not_in_multiroom" }),
      switchedOn: played("waiting", { switched_on: true, waiting_for: "no_speaker" }),
      no_audio: played("no_audio"),
      overtaken: played("overtaken"),
      switched_off: played("switched_off"),
      stopped: played("stopped"),
      still_asking: played("still_asking", { name: null }),
      no_such_number: new Refusal(404, "no_such_number"),
      busy: new Refusal(429, "busy"),
    };
    for (const [name, answer] of Object.entries(cases)) {
      house = () => answer;
      passTime(1000);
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
  // The power button of the main screen and of the tablet's rail: pressed while a speaker is in
  // multiroom, what a tap asks for and what is said, and when the status is read again.
  async power() {
    const later = heldTimers();
    await startPage(statusOf(PLAYING), "#/");
    house = () => ({ changed: true });
    const [main] = regions.app.byClass("power");
    const [rail] = regions.rail.byClass("power");
    const on = [pressed(main), pressed(rail)];
    later.forget();
    main.click();
    await settled();
    const said = [toast()];
    const looks = later.delays();
    answers["/api/v1/status"] = statusOf(SILENT);
    await open("#/");
    const off = [pressed(regions.app.byClass("power")[0]), pressed(regions.rail.byClass("power")[0])];
    house = () => ({ changed: false });
    passTime(1000);
    regions.rail.byClass("power")[0].click();
    await settled();
    said.push(toast());
    return { on, off, asked: askedFor(), said, looks };
  },
  // Two quick taps on the power button, then two pauses with a play between them, whose answers come back the
  // other way round: the later tap's answer is said, and the older one, which comes last, is not.
  async lateAnswers() {
    await startPage(statusOf(PLAYING), "#/");
    const said = {};
    for (const [name, region, cls] of [["off", regions.app, "power"], ["pause", regions.app, "play-stop"]]) {
      if (name === "pause") {
        for (const zone of [SILENT, PLAYING]) await read(zone, { number: "6", name: "Radio" }); // off, as asked, and on again
      }
      const held = [];
      house = () => new Promise((resolve) => held.push(resolve));
      region.byClass(cls)[0].click();
      await settled();
      passTime(1000);
      if (name === "pause") {
        region.byClass(cls)[0].click(); // it shows paused, so this plays
        await settled();
        passTime(1000);
      }
      await refreshStatus();
      region.byClass(cls)[0].click();
      await settled();
      held.at(-1)({ changed: false }); // the later tap: nothing was left to switch off or pause
      await settled();
      const newest = toast();
      held[0]({ changed: true });
      await settled();
      said[name] = { newest, last: toast(), asked: held.length };
      passTime(1000);
    }
    return said;
  },
  // Every button that stops: the main one, a playing row's and the one under it; then the main
  // button of a house that is on no number yet and plays nothing, which asks for nothing.
  async stop() {
    const now = { number: "21117", name: "Wahl", station: "s2", shelf: { kind: "style", key: "11" } };
    await startPage(statusOf(PLAYING, now), "#/");
    house = () => ({ changed: true });
    // The house showed its pause, and somebody played on: there is something to pause again.
    const playsAgain = async () => {
      await settled();
      for (const paused of [true, false]) {
        answers["/api/v1/status"] = statusOf({ ...PLAYING, paused }, now);
        await refreshStatus();
      }
    };
    regions.app.byClass("play-stop")[0].click();
    await playsAgain();
    await open("#/shelf/style/11");
    const { label } = button(regions.app.byClass("play")[0]);
    regions.app.byClass("play")[0].click();
    await playsAgain();
    regions.app.byClass("stop-button")[0].click();
    await settled();
    const paused = toast();
    answers["/api/v1/status"] = statusOf(SILENT);
    await open("#/");
    passTime(1000);
    regions.app.byClass("play-stop")[0].click();
    await settled();
    return { label, asked: askedFor(), paused, toast: toast() };
  },
  // A paused house: nothing counts as playing, the card says so, a row offers Play, and the main
  // button plays the number the house is on.
  async paused() {
    const now = { number: "21117", name: "Wahl", station: "s2", shelf: { kind: "style", key: "11" } };
    await startPage(statusOf({ ...PLAYING, paused: true }, now), "#/");
    house = () => played("playing", { number: "21117" });
    const shown = { plays: document.body.classList.contains("zone-plays"), label: regions.app.byClass("now-label")[0].textContent };
    await open("#/shelf/style/11");
    shown.row = button(regions.app.byClass("play")[0]).label;
    shown.stops = regions.app.byClass("stop-button").length;
    await open("#/");
    regions.app.byClass("play-stop")[0].click();
    await settled();
    return { ...shown, asked: askedFor() };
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
      stopped: played("stopped", { name: null }),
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
    later.forget();
    down.click();
    await settled();
    const looks = later.delays();
    house = () => new Refusal(409, "nobody");
    up.click();
    await settled();
    const refused = toast();
    answers["/api/v1/status"] = { ...statusOf(SILENT), volume: null, volume_step: 3 };
    await open("#/");
    return { level, none: shown(), asked: asked.map(([, path, , body]) => [path, body.step]), looks, refused };
  },
  // Every button of the main screen and of the tablet's column, held by the keyboard across a status
  // read that changes what they show; then the same for the two buttons of a playing row.
  async held() {
    const now = { number: "21117", name: "Wahl", station: "s2", shelf: { kind: "style", key: "11" } };
    const acrossARead = async (find, after) => {
      const before = find();
      const kept = [];
      for (const [index, node] of before.entries()) {
        node.focus();
        answers["/api/v1/status"] = { ...after, volume: index };
        await refreshStatus();
        await settled();
        kept.push(node.isConnected && find()[index] === node && document.activeElement === node);
      }
      return kept;
    };
    await startPage({ ...statusOf(PLAYING, now), volume: 24, volume_step: 3 }, "#/");
    const controls = (region) => ["power", "step", "play-stop", "volume-step"].flatMap((name) => region.byClass(name));
    const off = { ...statusOf(PLAYING, now), house_on: false };
    const main = await acrossARead(() => controls(regions.app), off);
    const column = await acrossARead(() => controls(regions.aside), off);
    const painted = [regions.app, regions.aside].map((region) => [region.byClass("volume-value")[0].textContent, region.byClass("now-label")[0].textContent]);
    const head = [regions.app.byClass("page-sub")[0].textContent, pressed(regions.app.byClass("power")[0])];
    answers["/api/v1/status"] = statusOf(PLAYING, now);
    await open("#/shelf/style/11");
    await refreshStatus();
    const [row] = regions.app.byClass("play");
    const [drawn] = row.childNodes;
    const rows = await acrossARead(() => ["play", "stop-button"].flatMap((name) => regions.app.byClass(name)), statusOf(PLAYING, now));
    return { main, column, painted, head, rows, picture: row.childNodes[0] === drawn };
  },
  // The heart beside the playing station, on the main screen and in the tablet's column: held by the
  // keyboard across a status read, then while another station comes on, then while none is on.
  async heartHeld() {
    const [first, second] = [nowOn("s2", "21117", "Wahl"), nowOn("s3", "21118", "Third")];
    await startPage(statusOf(PLAYING, first), "#/");
    house = () => ({});
    const hearts = () => [regions.app, regions.aside].map((region) => region.byClass("heart")[0]);
    const before = hearts();
    const reads = { same: statusOf({ ...PLAYING, house_on: false }, first), other: statusOf(PLAYING, second) };
    const shown = {};
    for (const [name, status] of Object.entries(reads)) {
      const kept = [];
      for (const [index, node] of before.entries()) {
        answers["/api/v1/status"] = index ? statusOf(PLAYING, first) : status;
        await refreshStatus();
        node.focus();
        answers["/api/v1/status"] = status;
        await refreshStatus();
        kept.push(hearts()[index] === node && document.activeElement === node);
      }
      shown[name] = { kept, hearts: before.map(heartOf) };
    }
    before[0].click();
    await settled();
    shown.asked = asked.map(([method, path]) => [method, path]);
    shown.focus = document.activeElement === before[1];
    answers["/api/v1/status"] = statusOf(PLAYING, { number: "12", name: "Twelve" });
    await refreshStatus();
    shown.none = before.map((node) => node.hidden);
    return shown;
  },
  // A star still on its way: what both hearts show, what another press asks for, and what the
  // keyboard is on; then its answer, after a status read that came first.
  async starSaved() {
    keepPressMode("spinner"); // the heart waits for the house; "heartAtOnce" is the other way
    await startPage(statusOf(PLAYING, nowOn("s2", "21117", "Wahl")), "#/");
    const answered = [];
    house = () => new Promise((resolve) => answered.push(resolve));
    const hearts = [regions.app, regions.aside].map((region) => region.byClass("heart")[0]);
    hearts[0].focus();
    hearts[0].click();
    await settled();
    const onItsWay = hearts.map(heartOf);
    for (const node of hearts) node.click();
    await refreshStatus();
    const focus = document.activeElement === hearts[0];
    answered[0]({});
    await settled();
    const saved = [regions.app, regions.aside].map((region) => heartOf(region.byClass("heart")[0]));
    return { onItsWay, focus, saved, asked: asked.length };
  },
  // A star whose answer comes while another station is on already, then the first one again.
  async starOvertaken() {
    const [first, second] = [nowOn("s2", "21117", "Wahl"), nowOn("s3", "21118", "Third")];
    await startPage(statusOf(PLAYING, first), "#/");
    let answer;
    house = () => new Promise((resolve) => (answer = resolve));
    const heart = () => heartOf(regions.app.byClass("heart")[0]);
    regions.app.byClass("heart")[0].click();
    await settled();
    answers["/api/v1/status"] = statusOf(PLAYING, second);
    await refreshStatus();
    const other = [heart()];
    answer({});
    await settled();
    other.push(heart());
    answers["/api/v1/status"] = statusOf(PLAYING, first);
    await refreshStatus();
    const again = heart();
    house = () => new Refusal(503, "unavailable");
    passTime(1000);
    regions.app.byClass("heart")[0].click();
    await settled();
    return { other, again, refused: [heart(), toast()] };
  },
  // A station starred in its row on a shelf while it plays: the heart in the tablet's column.
  async starInARow() {
    await startPage(statusOf(PLAYING, nowOn("s2", "21117", "Wahl")), "#/shelf/style/11");
    house = () => ({});
    regions.app.byClass("heart")[0].click();
    await settled();
    return [regions.app, regions.aside].map((region) => heartOf(region.byClass("heart")[0]));
  },
  // Everything a person can press that belongs to one speaker, held by the keyboard across a status
  // read that moves the speakers.
  async speakersHeld() {
    const box = (state, index) => ({ id: `AABBCC0000A${index + 1}`, name: `Room${index + 1}`, state, power: "on", volume: 20, protected: false });
    const speakers = (...states) => ({ house_on: true, volume_step: 2, speakers: states.map(box) });
    const [before, after] = [speakers("in_multiroom", "on_its_own"), speakers("not_in_multiroom", "in_multiroom")];
    const acrossARead = async (find) => {
      const kept = [];
      for (const [index, node] of find().entries()) {
        answers["/api/v1/status"] = statusOf(before);
        await refreshStatus();
        node.focus();
        answers["/api/v1/status"] = statusOf(after);
        await refreshStatus();
        kept.push(find()[index] === node && document.activeElement === node);
      }
      return kept;
    };
    const within = (region, ...names) => names.flatMap((name) => region.byClass(name));
    const states = (region, name) => within(region, name).map((node) => [node.className, node.byClass("speaker-state")[0].textContent]);
    await startPage(statusOf(before), "#/");
    const tiles = await acrossARead(() => within(regions.app, "speaker-tile"));
    const rows = await acrossARead(() => within(regions.aside, "mini"));
    const dots = within(regions.app, "state-dot").map((node) => node.className);
    const groups = within(regions.aside, "group").map((node) => node.getAttribute("aria-label"));
    const shown = { tiles: states(regions.app, "speaker-tile").map(([, text]) => text), rows: states(regions.aside, "speaker-row"), dots, groups };
    answers["/api/v1/status"] = statusOf(before);
    await refreshStatus();
    await open("#/speakers");
    const cards = await acrossARead(() => within(regions.app, "power-pill", "pair-button", "volume-step"));
    shown.cards = states(regions.app, "speaker-card");
    shown.pairs = within(regions.app, "pair-button").map(pressed);
    shown.summary = regions.app.byClass("page-sub")[0].textContent;
    answers["/api/v1/status"] = statusOf(speakers("in_multiroom"));
    await refreshStatus();
    const gone = [within(regions.app, "speaker-card").length, within(regions.aside, "speaker-row").length];
    return { tiles, rows, cards, shown, gone };
  },
  // Every button of a speaker, on its card and in its row: what each asks the house, which ones a
  // speaker that is off or kept out of reach shows, and what a refusal says.
  async speakerControls() {
    const later = heldTimers();
    const one = (index, more) => ({ id: `AABBCC0000A${index}`, name: `Room${index}`, protected: false, ...more });
    const zone = {
      house_on: true,
      volume_step: 2,
      speakers: [
        one(1, { state: "in_multiroom", power: "on", volume: 30 }),
        one(2, { state: "not_in_multiroom", power: "standby", volume: null }),
        one(3, { state: "not_in_multiroom", power: "unknown", volume: null, protected: true }),
      ],
    };
    await startPage(statusOf(zone), "#/speakers");
    house = (path) => (path.endsWith("/volume") ? {} : { changed: true });
    const cards = regions.app.byClass("speaker-card");
    const press = async (node) => {
      passTime(1000);
      node.click();
      await settled();
    };
    const [first, second, kept] = cards;
    const steps = {
      volumeShown: cards.map((card) => card.byClass("volume-row").map((row) => row.getAttribute("hidden") === null)),
      rowSteps: regions.aside.byClass("speaker-row").map((row) => row.byClass("mini").slice(0, 2).map((step) => step.getAttribute("hidden") === null)),
    };
    await press(first.byClass("power-pill")[0]);
    await press(first.byClass("is-alone")[0]);
    await press(first.byClass("volume-step")[1]);
    await press(first.byClass("volume-step")[0]);
    await press(second.byClass("is-group")[0]);
    await press(second.byClass("power-pill")[0]);
    const rows = regions.aside.byClass("speaker-row");
    await press(rows[0].byClass("group")[0]);
    await press(rows[1].byClass("mini")[3]);
    const shown = {
      asked: askedFor(),
      looks: later.delays().filter((ms) => ms < 3000), // the longer ones wait for what was asked to show
      ...steps,
      powered: [first, second].map((card) => card.byClass("power-pill")[0].getAttribute("aria-pressed")),
      keptButtons: [["power-pill", "pair-button", "volume-step"].flatMap((name) => kept.byClass(name)).length, rows[2].byClass("mini").length],
      keptText: kept.textContent,
    };
    house = () => new Refusal(409, "off");
    await press(first.byClass("volume-step")[1]);
    shown.refused = toast();
    return shown;
  },
  // Whether each speaker is on: on, off, and never heard from, on the card, in the row and on the
  // main screen's tile, with what a press of its power button says it will do.
  async speakerPower() {
    const one = (index, more) => ({ id: `AABBCC0000A${index}`, name: `Room${index}`, protected: false, volume: null, ...more });
    const zone = {
      house_on: true,
      volume_step: 2,
      speakers: [
        one(1, { state: "in_multiroom", power: "on", volume: 30 }),
        one(2, { state: "on_its_own", power: "standby" }),
        one(3, { state: "not_in_multiroom", power: "unknown" }),
      ],
    };
    await startPage(statusOf(zone), "#/");
    const tiles = regions.app.byClass("speaker-tile").map((tile) => tile.byClass("speaker-state")[0].textContent);
    await open("#/speakers");
    const button = (node) => [node.getAttribute("data-power"), node.getAttribute("aria-pressed"), node.getAttribute("aria-label")];
    const cards = regions.app.byClass("speaker-card").map((card) => {
      const pill = card.byClass("power-pill")[0];
      return [card.getAttribute("data-power"), card.byClass("speaker-state")[0].textContent, pill.byClass("power-word")[0].textContent, ...button(pill)];
    });
    const rows = regions.aside.byClass("speaker-row").map((row) => [row.getAttribute("data-power"), row.byClass("speaker-state")[0].textContent, ...button(row.byClass("mini")[3])]);
    return { tiles, cards, rows, summary: regions.app.byClass("page-sub")[0].textContent };
  },
  // The main screen's speaker tiles: a tap switches a speaker, a hold plays it on its own (or takes
  // it back in), a hold let go early is a tap, a double tap acts once, and the console does nothing.
  async speakerTiles() {
    const later = heldTimers();
    const one = (index, more) => ({ id: `AABBCC0000A${index}`, name: `Room${index}`, protected: false, volume: null, ...more });
    const zone = {
      house_on: true,
      volume_step: 2,
      speakers: [
        one(1, { state: "in_multiroom", power: "on", volume: 30 }),
        one(2, { state: "not_in_multiroom", power: "standby" }),
        one(3, { state: "on_its_own", power: "on", volume: 20 }),
        one(4, { state: "not_in_multiroom", power: "unknown", protected: true }),
        one(5, { state: "on_its_own", power: "standby" }),
        one(6, { state: "on_its_own", power: "unknown" }),
      ],
    };
    await startPage(statusOf(zone), "#/");
    house = () => ({ changed: true });
    const tiles = regions.app.byClass("speaker-tile");
    const look = {
      tags: tiles.map((tile) => tile.tagName),
      dots: regions.app.byClass("state-dot").map((dot) => dot.className),
      edges: tiles.map((tile) => tile.dataset.state),
      powered: tiles.map((tile) => tile.getAttribute("aria-pressed")),
      hint: regions.app.byClass("tile-hint")[0].textContent,
      manage: [regions.app, regions.aside].map((region) => {
        const link = region.byClass("manage-button")[0];
        return [link.tagName, link.getAttribute("href"), link.textContent];
      }),
    };
    const step = async (act) => {
      asked.length = 0;
      later.forget();
      passTime(1000);
      await act();
      await settled();
      return askedFor();
    };
    const hold = async (tile) => {
      tile.fire("pointerdown");
      const waiting = later.delays();
      await later.pass(600);
      tile.fire("pointerup");
      tile.click();
      return waiting;
    };
    const done = {
      tap: await step(() => tiles[1].click()),
      doubleTap: await step(() => {
        tiles[0].click();
        tiles[0].click();
      }),
      keyboard: await step(() => tiles[1].click(0)),
    };
    let waiting;
    done.hold = await step(async () => (waiting = await hold(tiles[0])));
    done.holdAlone = await step(() => hold(tiles[2]));
    done.letGoEarly = await step(async () => {
      tiles[2].fire("pointerdown");
      tiles[2].fire("pointerup");
      await later.pass(600);
      tiles[2].click();
    });
    done.kept = await step(async () => {
      tiles[3].click();
      tiles[3].fire("pointerdown");
      await later.pass(600);
    });
    return { look, done, waiting, menuStopped: tiles[0].fire("contextmenu") };
  },
  // A stroke across the phone's screen goes to the next tab or the one before it, round past the
  // ends, and the screen comes in from the side the finger moved it to; a short, slanted or slow
  // stroke, one from an edge, one on a slider, one of two fingers or one on a tablet goes nowhere. A
  // speaker tile a stroke starts on is neither held nor tapped by it.
  async swipeTabs() {
    const later = heldTimers();
    const speaker = { id: "AABBCC0000A1", name: "Room1", protected: false, state: "in_multiroom", power: "on", volume: 30 };
    await startPage(statusOf({ house_on: true, volume: 30, volume_step: 2, speakers: [speaker] }), "#/");
    house = () => ({ changed: true });
    const view = () => regions.app.childNodes[0];
    const touch = (x, y) => ({ clientX: x, clientY: y });
    const lift = (node, [x0, y0], [x1, y1], { ms = 200, fingers = 1 } = {}) => {
      node.fire("touchstart", { touches: Array.from({ length: fingers }, () => touch(x0, y0)) });
      passTime(ms);
      node.fire("touchend", { touches: [], changedTouches: [touch(x1, y1)] });
    };
    const stroke = async (from, to, more) => {
      lift(view(), from, to, more);
      show();
      await settled();
      return [location.hash, view().className];
    };
    const left = [[300, 400], [100, 410]];
    const right = [[100, 400], [300, 390]];
    const round = [];
    for (const way of [left, left, left, right, right]) round.push(await stroke(...way));
    await open("#/search");
    const fromSearch = await stroke(...left);
    await open("#/settings/house");
    const fromSettings = (await stroke(...left))[0];
    await open("#/");
    const none = {
      short: (await stroke([300, 400], [260, 400]))[0],
      slanted: (await stroke([300, 400], [200, 480]))[0],
      slow: (await stroke(...left, { ms: 900 }))[0],
      leftEdge: (await stroke([10, 400], [300, 400]))[0],
      rightEdge: (await stroke([380, 400], [100, 400]))[0],
      twoFingers: (await stroke(...left, { fingers: 2 }))[0],
    };
    lift(regions.app.byClass("volume-slider")[0], ...left);
    none.slider = location.hash;
    lift(regions.app.byClass("volume-track")[0], ...left); // what a finger lands on where the bar is dragged
    none.bar = location.hash;
    regions.tabs.style.display = "none";
    none.tablet = (await stroke(...left))[0];
    delete regions.tabs.style.display;
    asked.length = 0;
    const [tile] = regions.app.byClass("speaker-tile");
    tile.fire("pointerdown", { clientX: 300, clientY: 400 });
    tile.fire("pointermove", { clientX: 260, clientY: 402 });
    await later.pass(600);
    lift(tile, ...left);
    tile.click(); // the click a browser may still send at the stroke's end, before the next screen comes
    const onTile = { hash: location.hash, asked: askedFor() };
    await open("#/");
    passTime(500);
    regions.app.byClass("speaker-tile")[0].click();
    return { round, fromSearch, fromSettings, none, onTile, tapLater: askedFor() };
  },
  // The volume slider of the house and of a speaker: a drag shows its level and keeps it across a
  // status read, quieter goes at once, louder a step of at most 10 every 0.3 s, a - or + press or a
  // new release ends a climb, and with no level there is no slider to move.
  async volumeSlide() {
    const later = heldTimers(300);
    const speaker = { id: "AABBCC0000A1", name: "Room1", protected: false, state: "in_multiroom", power: "on", volume: 30 };
    await startPage(statusOf({ house_on: true, volume: 30, volume_step: 2, speakers: [speaker] }), "#/");
    house = () => ({ changed: true });
    const [slider] = regions.app.byClass("volume-slider");
    const [, up] = regions.app.byClass("volume-step");
    const value = () => regions.app.byClass("volume-value")[0].textContent;
    const sent = () => {
      const steps = asked.map(([, path, , body]) => `${path.replace("/api/v1/", "")} ${body.step}`);
      asked.length = 0;
      return steps;
    };
    const release = async (to) => {
      slider.value = String(to);
      slider.fire("input");
      slider.fire("change");
      await settled();
    };
    const climbs = () => later.delays().filter((ms) => ms === 300).length;
    const shown = { value: slider.value, label: slider.getAttribute("aria-label"), off: slider.disabled };
    slider.value = "45";
    slider.fire("input");
    await refreshStatus();
    const dragged = [slider.value, value()];
    slider.fire("change");
    await settled();
    const firstUp = [sent(), climbs()];
    await later.pass(300);
    const climbed = [sent(), climbs(), value()];
    await release(12);
    const quieter = [sent(), climbs()];
    await release(50);
    up.click();
    await settled();
    await later.pass(300);
    const pressedUp = [sent(), climbs()];
    await refreshStatus();
    await release(60);
    await release(30);
    await later.pass(300);
    const overtaken = [sent(), climbs()];
    await open("#/speakers");
    const [own] = regions.app.byClass("volume-slider");
    const speakerLabel = own.getAttribute("aria-label");
    own.value = "45";
    own.fire("input");
    own.fire("change");
    await settled();
    await later.pass(300);
    const oneSpeaker = sent();
    answers["/api/v1/status"] = statusOf({ house_on: true, volume: null, volume_step: 2, speakers: [{ ...speaker, state: "not_in_multiroom" }] });
    await open("#/");
    const [none] = regions.app.byClass("volume-slider");
    const nothing = [none.disabled, none.parentNode.classList.contains("is-off"), value()];
    return { shown, dragged, firstUp, climbed, quieter, pressedUp, overtaken, speakerLabel, oneSpeaker, nothing };
  },
  // A climb goes on when its screen is left. Back on the screen, a press of - there, on the slider built
  // anew, ends it: the steps asked for before, the level the new slider shows meanwhile, and the steps
  // by the press and after it, for the house and a speaker.
  async climbLeftBehind() {
    const later = heldTimers(300);
    const speaker = { id: "AABBCC0000A1", name: "Room1", protected: false, state: "in_multiroom", power: "on", volume: 30 };
    await startPage(statusOf({ house_on: true, volume: 30, volume_step: 2, speakers: [speaker] }), "#/");
    house = () => ({ changed: true });
    const sent = () => {
      const steps = asked.filter(([, path]) => path.includes("volume")).map(([, , , body]) => body.step);
      asked.length = 0;
      return steps;
    };
    const seen = [];
    for (const screen of ["#/", "#/speakers"]) {
      await open(screen);
      const [slider] = regions.app.byClass("volume-slider");
      slider.value = "80";
      slider.fire("input");
      slider.fire("change");
      await settled();
      await open("#/settings");
      await later.pass(300);
      const before = sent();
      await open(screen);
      const level = regions.app.byClass("volume-slider")[0].value;
      regions.app.byClass("volume-step")[0].click();
      await settled();
      const press = sent();
      await later.pass(300);
      seen.push([before, level, press, sent()]);
    }
    later.forget();
    return seen;
  },
  // Another tab of this browser makes its choice after this one did: what this one goes by then.
  // Without a storage each keeps its own for the visit.
  async modesOfTwoTabs() {
    const modes = [
      [await page("slidermode.js"), "zonemaster.volumeSlider", "tap", "drag"],
      [await page("pressmode.js"), "zonemaster.pressFeedback", "spinner", "immediate"],
    ];
    const seen = modes.map(([module, key, mine, theirs]) => {
      const [read, use] = [module.sliderMode ?? module.pressMode, module.useSliderMode ?? module.usePressMode];
      use(mine);
      const before = read();
      localStorage.setItem(key, theirs);
      const after = read();
      const { setItem } = localStorage;
      localStorage.setItem = () => {
        throw new Error("full");
      };
      use(mine);
      localStorage.setItem = setItem;
      return [before, after, read()];
    });
    return seen;
  },
  // The three ways a volume bar may be moved (backlog [311]), on the main screen, in the tablet's
  // column and on the speakers screen: whether the bar is shown, and what a tap away from the handle,
  // a drag that starts on it and the arrow keys ask for. The bar is 200 px wide; at 30 its handle
  // is at x 60. Every move is quieter, so it is asked at once, with no climb to wait for.
  async sliderModes() {
    const later = heldTimers(); // the status reads after a change; each gesture reads it itself
    const { sliderMode, useSliderMode } = await page("slidermode.js");
    const speaker = { id: "AABBCC0000A1", name: "Room1", protected: false, state: "in_multiroom", power: "on", volume: 30 };
    const status = statusOf({ house_on: true, volume: 30, volume_step: 2, speakers: [speaker] });
    const nothingKept = sliderMode();
    localStorage.setItem("zonemaster.volumeSlider", "sideways");
    const nonsenseKept = sliderMode();
    await startPage(status, "#/");
    house = () => ({ changed: true });
    const gesture = async (slider, from, to, keys = false) => {
      answers["/api/v1/status"] = status;
      for (const ms of [3000, 5000]) await later.pass(ms); // the bar follows the house again
      await refreshStatus();
      asked.length = 0;
      placeBar(slider);
      const finger = fingerOn(slider);
      if (keys) {
        slider.fire("keydown", { key: "ArrowLeft" });
        slider.value = String(to);
        slider.fire("input");
      } else {
        finger.down(from);
        finger.move(to);
      }
      const shown = barLevel(slider);
      if (keys) slider.fire("change");
      else finger.up(to);
      await settled();
      return { shown, back: slider.value, asked: asked.map(([, path, , body]) => `${path.replace("/api/v1/", "")} ${body.step}`) };
    };
    const hidden = (region) => region.byClass("volume-track").map((track) => track.getAttribute("hidden") !== null);
    const result = { nothingKept, nonsenseKept };
    for (const mode of ["buttons", "drag", "tap"]) {
      useSliderMode(mode);
      document.dispatchEvent(new Event("slidermodechange")); // what the settings page sends
      await open("#/");
      const one = { main: hidden(regions.app), column: hidden(regions.aside) };
      const [slider] = regions.app.byClass("volume-slider");
      one.tapAway = await gesture(slider, 20, 20);
      one.keys = await gesture(slider, 0, 25, true); // right after a refused tap: the keys still move it
      one.dragFromHandle = await gesture(slider, 70, 50);
      await open("#/speakers");
      one.speakers = hidden(regions.app);
      one.speakerTapAway = await gesture(regions.app.byClass("volume-slider")[0], 20, 20);
      one.kept = localStorage.getItem("zonemaster.volumeSlider");
      result[mode] = one;
    }
    return result;
  },
  // A drag of the handle while a climb is under way: the handle is drawn at the level the climb goes
  // to, not at the level already sent, so a finger on it there has grabbed it. The bar is 200 px
  // wide; from 30 a release at 70 sends +10 and waits, the handle drawn at x 140 and the level sent
  // being 40 (x 80, out of a finger's reach).
  async sliderDuringClimb() {
    const later = heldTimers(300);
    const { useSliderMode } = await page("slidermode.js");
    useSliderMode("drag");
    const speaker = { id: "AABBCC0000A1", name: "Room1", protected: false, state: "in_multiroom", power: "on", volume: 30 };
    await startPage(statusOf({ house_on: true, volume: 30, volume_step: 2, speakers: [speaker] }), "#/");
    house = () => ({ changed: true });
    const [slider] = regions.app.byClass("volume-slider");
    placeBar(slider);
    const sent = () => {
      const steps = asked.filter(([, path]) => path.includes("volume")).map(([, , , body]) => body.step);
      asked.length = 0;
      return steps;
    };
    const drag = async (from, to) => {
      const finger = fingerOn(slider);
      finger.down(from);
      finger.move(to);
      const shown = barLevel(slider);
      finger.up(to);
      await settled();
      return { shown, asked: sent(), back: slider.value };
    };
    const first = await drag(60, 140);
    const pending = later.delays().filter((ms) => ms === 300).length;
    const tapAway = await drag(20, 10);
    const pressedOnly = await drag(140, 140);
    const stillPending = later.delays().filter((ms) => ms === 300).length;
    const onTheDrawnHandle = await drag(140, 160);
    const backToTheSent = await drag(160, 100); // 50, the level the climb has reached
    await later.pass(300);
    const afterIt = sent();
    later.forget();
    return { first, pending, tapAway, pressedOnly, stillPending, onTheDrawnHandle, backToTheSent, afterIt };
  },
  // Drag mode, gesture by gesture, each from a house at 30 on a bar 200 px wide (the handle at x 60;
  // at 140 where the page reads right to left). ``then`` is what the bar shows after the next status,
  // which says 22: a bar that no longer follows it is frozen.
  async sliderDrag() {
    const later = heldTimers();
    const { useSliderMode } = await page("slidermode.js");
    useSliderMode("drag");
    const at = (volume) =>
      statusOf({ house_on: true, volume, volume_step: 2, speakers: [{ id: "AABBCC0000A1", name: "Room1", protected: false, state: "in_multiroom", power: "on", volume }] });
    await startPage(at(30), "#/");
    house = () => ({ changed: true });
    const [slider] = regions.app.byClass("volume-slider");
    placeBar(slider);
    const one = fingerOn(slider, 1);
    const two = fingerOn(slider, 2);
    const lateStatus = async (volume) => {
      answers["/api/v1/status"] = at(volume);
      await refreshStatus();
    };
    const gesture = async (moves) => {
      await lateStatus(30);
      asked.length = 0;
      const shown = [];
      await moves(() => shown.push(barLevel(slider)));
      await settled();
      const steps = asked.filter(([, path]) => path.includes("volume")).map(([, , , body]) => body.step);
      const end = [barLevel(slider), slider.value];
      await lateStatus(22);
      await later.pass(3000); // the level asked for stands until the speakers had their time
      return { shown, asked: steps, end, then: barLevel(slider) };
    };
    const result = {
      tapBeside: await gesture((look) => {
        one.down(80);
        look();
        one.up(80);
      }),
      wobble: await gesture((look) => {
        one.down(60);
        one.move(62);
        look();
        one.up(62);
      }),
      relative: await gesture((look) => {
        one.down(80);
        one.move(60);
        look();
        one.up(60);
      }),
      thereAndBack: await gesture((look) => {
        one.down(60);
        one.move(20);
        look();
        one.move(60);
        one.up(60);
      }),
      pastTheEnd: await gesture((look) => {
        one.down(60);
        one.move(-90);
        look();
        one.up(-90);
      }),
      scroll: await gesture((look) => {
        one.down(70);
        one.move(60);
        look();
        one.cancel(60);
      }),
      captureLost: await gesture((look) => {
        one.down(60);
        one.move(40);
        look();
        one.lose(40);
      }),
      secondFinger: await gesture((look) => {
        one.down(60);
        one.move(40);
        look();
        two.down(190);
        two.move(150);
        look();
        two.cancel(150);
        look();
        one.move(30);
        look();
        two.down(31); // beside the handle as it stands now
        two.up(31);
        one.up(30);
      }),
      statusDuring: await gesture(async (look) => {
        one.down(60);
        one.move(40);
        slider.fire("blur");
        await lateStatus(50);
        look();
        one.up(40);
      }),
      otherButton: await gesture((look) => {
        one.down(60, { button: 2 });
        one.move(40);
        look();
        one.up(40);
      }),
      // A screen reader sets the value with no press and no key, after a press the bar refused.
      setByAReader: await gesture((look) => {
        one.down(150);
        one.up(150);
        slider.value = "25";
        slider.fire("input");
        look();
        slider.fire("change");
      }),
    };
    document.documentElement.dir = "rtl";
    result.rightToLeft = await gesture((look) => {
      one.down(140);
      one.move(160);
      look();
      one.up(160);
    });
    delete document.documentElement.dir;
    return result;
  },
  // The settings page offers the three, marks the one in use, and keeps the one chosen.
  async sliderChoice() {
    await startPage(statusOf(PLAYING), "#/settings");
    const buttons = () => regions.app.byClass("mode-button").slice(0, 3).map((node) => [node.textContent, pressed(node)]);
    const offered = buttons();
    regions.app.byClass("mode-button")[1].click();
    await settled();
    return { offered, after: buttons(), kept: localStorage.getItem("zonemaster.volumeSlider") };
  },
  // A station row is its play button: a tap anywhere on it plays, or stops the station that plays;
  // a tap on the button itself acts once; the heart only stars; a row that cannot play does nothing.
  async rowsPlay() {
    await startPage(statusOf(SILENT), "#/own");
    house = (path) => (path.includes("/favourites") ? {} : played("playing"));
    const tap = async (node) => {
      asked.length = 0;
      passTime(1000);
      node.click();
      await settled();
      return askedFor();
    };
    const row = () => regions.app.byClass("row-main")[0];
    const own = {
      pressable: row().classList.contains("is-pressable"),
      row: await tap(row()),
      name: await tap(row().byClass("row-name")[0]),
      button: await tap(regions.app.byClass("play")[0]),
    };
    await open("#/shelf/style/11");
    const shelf = { heart: (await tap(regions.app.byClass("heart")[0])).map(([path]) => path), row: await tap(row()) };
    await open("#/favourites");
    const gone = { pressable: row().classList.contains("is-pressable"), row: await tap(row()) };
    answers["/api/v1/status"] = statusOf(PLAYING, { number: "12", name: "Twelve" });
    await open("#/own");
    await refreshStatus();
    house = () => ({ changed: true });
    const playing = await tap(row().byClass("row-meta")[0]);
    return { own, shelf, gone, playing };
  },
  // The tablet's column, and the settings screen itself, after another language was picked there.
  async columnLanguage() {
    localStorage.setItem("zonemaster.language", "en");
    await startPage({ ...statusOf(PLAYING), languages: ["en", "de", "ru"] }, "#/settings");
    const titles = () => [...regions.aside.byClass("card-title"), ...regions.aside.byClass("section-title")].map((node) => node.textContent);
    const english = titles();
    const offered = () => regions.app.byClass("lang-button").map((node) => [node.textContent, pressed(node)]);
    const before = offered();
    regions.app.byClass("lang-button")[1].click();
    await settled();
    return { english, german: titles(), before, after: offered(), title: regions.app.byClass("page-title")[0].textContent };
  },
  // The way into the settings: the button in the main screen's head and in the tablet's rail, and
  // which tab the bar marks while they are open.
  async settingsEntry() {
    await startPage(statusOf(PLAYING), "#/");
    const links = [regions.app, regions.rail].map((region) => region.byClass("settings-button").map((node) => [node.getAttribute("href"), node.getAttribute("aria-label")]));
    const marked = () => regions.tabs.byClass("tab").map((node) => node.getAttribute("aria-current"));
    const onMain = marked();
    await open("#/settings");
    return { links, onMain, onSettings: marked(), rail: regions.rail.byClass("settings-button")[0].getAttribute("aria-current") };
  },
  // The overview: every row with where it leads and what it says, and a page nobody has.
  async settingsOverview() {
    const speakers = [box(1, "in_multiroom"), { ...box(5, "not_in_multiroom"), protected: true, power: "unknown" }];
    await startPage(statusOf({ house_on: true, speakers }), "#/settings");
    house = () => ({});
    const rows = () => regions.app.byClass("settings-row").map((node) => [node.getAttribute("href"), node.byClass("row-name")[0].textContent, node.byClass("row-meta")[0].textContent]);
    const shown = rows();
    const release = () => regions.app.byClass("settings-version")[0].textContent;
    const version = release();
    await open("#/settings/constructor");
    const unknown = rows().length;
    // A house from before the version was said: the line stays empty rather than guessing one.
    answers["/api/v1/settings"] = { ...answers["/api/v1/settings"], version: undefined };
    await open("#/settings");
    return { shown, unknown, version, unread: release() };
  },
  // The steppers: what each shows, two quick taps while the house has not answered, a stroke past
  // either end, a value between two steps, and one a house refuses.
  async settingsSteppers() {
    await startPage(statusOf(PLAYING), "#/settings/house");
    const parts = (index) => {
      const node = regions.app.byClass("stepper")[index];
      const [less, more] = node.byClass("stepper-button");
      return { less, more, value: () => node.byClass("stepper-value")[0].textContent };
    };
    const shown = regions.app.byClass("stepper").map((_node, index) => parts(index).value());
    const labels = [parts(0).less, parts(0).more].map((node) => node.getAttribute("aria-label"));
    const waiting = [];
    house = (path, sent) => new Promise((resolve) => waiting.push(() => resolve(settingsWith(decodeURIComponent(path.split("/").at(-1)), sent.value))));
    const idle = parts(0);
    for (let taps = 0; taps < 3; taps += 1) idle.more.click();
    const atOnce = [idle.value(), asked.length];
    await settled();
    waiting.shift()();
    await settled();
    const newest = [idle.value(), asked.map(([, , , sent]) => sent.value)];
    waiting.shift()();
    await settled();
    house = (path, sent) => settingsWith(decodeURIComponent(path.split("/").at(-1)), sent.value);
    const press = async (index, name, value, side) => {
      answers["/api/v1/settings"] = settingsWith(name, value);
      await open("#/settings/house");
      asked.length = 0;
      parts(index)[side].click();
      await settled();
      return [parts(index).value(), asked.map(([, , , sent]) => sent.value)];
    };
    const idleOff = "membership.idle_off_min";
    const ends = {
      never: await press(0, idleOff, 5, "less"),
      least: await press(0, idleOff, 0, "less"),
      most: await press(0, idleOff, 240, "more"),
      beyondUp: await press(0, idleOff, 500, "more"),
      beyondDown: await press(0, idleOff, 500, "less"),
      betweenUp: await press(3, "dialling.window_s", 0.68, "more"),
      betweenDown: await press(3, "dialling.window_s", 0.62, "less"),
      tenths: await press(3, "dialling.window_s", 0.7, "less"),
      fifths: await press(2, "volume.fade_s", 0.4, "more"),
    };
    house = () => new Refusal(503, "busy");
    const refused = [await press(1, "mpd.rewind_s", 20, "more"), toast()];
    return { shown, labels, atOnce, newest, ends, refused };
  },
  // The table the steppers go by, as the page holds it.
  async settingsRanges() {
    const { STEPPERS } = await page("settings.js");
    return STEPPERS;
  },
  // A house that cannot say its settings: nothing is guessed and a tap asks for nothing.
  async settingsUnread() {
    delete answers["/api/v1/settings"];
    await startPage(statusOf(PLAYING), "#/settings/house");
    const [node] = regions.app.byClass("stepper");
    const says = [];
    for (const one of [node.byClass("stepper-button")[1], regions.app.byClass("reset-button")[0]]) {
      regions.toast.textContent = "";
      one.click();
      await settled();
      says.push(toast());
    }
    return { value: node.byClass("stepper-value")[0].textContent, line: regions.app.byClass("status-line")[0].textContent, asked, says, consoles: regions.app.byClass("switch-button").length };
  },
  // A read of the settings that comes back after a change: one that began before the change, and one
  // that began while it was under way. Then a change refused while a newer one waited behind it.
  async settingsLate() {
    await startPage(statusOf(PLAYING), "#/settings/house");
    const idle = () => {
      const [node] = regions.app.byClass("stepper");
      return { more: node.byClass("stepper-button")[1], value: node.byClass("stepper-value")[0] };
    };
    const later = () => {
      let answer;
      const promise = new Promise((resolve) => (answer = resolve));
      return { promise, answer };
    };
    const asIs = settingsWith();
    const reopen = async (read) => {
      answers["/api/v1/settings"] = read.promise;
      await open("#/settings");
      await open("#/settings/house");
    };
    const shown = [];
    let read = later();
    await reopen(read);
    house = (_path, { value }) => settingsWith("membership.idle_off_min", value);
    idle().more.click();
    await settled();
    read.answer(asIs);
    await settled();
    shown.push(idle().value.textContent);
    let change = later();
    house = () => change.promise;
    idle().more.click();
    read = later();
    await reopen(read);
    change.answer(settingsWith("membership.idle_off_min", 40));
    await settled();
    read.answer(asIs);
    await settled();
    shown.push(idle().value.textContent);
    answers["/api/v1/settings"] = settingsWith("membership.idle_off_min", 60);
    change = later();
    asked.length = 0;
    idle().more.click();
    idle().more.click();
    await settled();
    change.answer(new Refusal(400, "refused"));
    await settled();
    return { shown, refused: [idle().value.textContent, asked.length, toast()] };
  },
  // Everything back to the configured values: only what somebody set is put back, and what is said.
  async settingsReset() {
    answers["/api/v1/settings"] = settingsWith("volume.fade_s", 2, "mpd.rewind_s", 5);
    await startPage(statusOf(PLAYING), "#/settings/house");
    const values = () => regions.app.byClass("stepper-value").map((one) => one.textContent);
    const before = values();
    let left = 2;
    house = () => ((left -= 1) ? settingsWith("volume.fade_s", 2) : settingsWith());
    regions.app.byClass("reset-button")[0].click();
    const atOnce = values();
    await settled();
    const after = [values(), toast(), asked.map(([method, path]) => [method, path])];
    asked.length = 0;
    passTime(1000);
    regions.app.byClass("reset-button")[0].click();
    await settled();
    return { before, atOnce, after, again: [toast(), asked] };
  },
  // The console let into the house and out again, on the house's page and on its own.
  async settingsConsole() {
    await startPage(statusOf(PLAYING), "#/settings/house");
    house = (_path, { value }) => ({ ...settingsWith("membership.consoles_allowed", value), consoles: [{ id: "AABBCC0000A5", name: "Room5", allowed: value.length > 0 }] });
    const pressSwitch = async () => {
      passTime(1000);
      const [button] = regions.app.byClass("switch-button");
      button.click();
      await settled();
      return [button.getAttribute("aria-checked"), button.textContent, asked.at(-1)[3]];
    };
    const title = regions.app.byClass("card-title").at(-1).textContent;
    const first = [await pressSwitch(), await pressSwitch()];
    answers["/api/v1/status"] = statusOf({ house_on: true, speakers: [{ ...box(5, "not_in_multiroom"), protected: true, power: "unknown" }] });
    await refreshStatus();
    await open("#/settings/speaker/AABBCC0000A5");
    const own = [regions.app.byClass("page-title")[0].textContent, await pressSwitch(), regions.app.byClass("is-planned").length];
    return { title, first, own };
  },
  // Every page whose feature is not built: each button raises the notice and asks for nothing, and
  // no value is shown as if one were set.
  async settingsPlanned() {
    await startPage(statusOf({ house_on: true, speakers: [box(1, "in_multiroom")] }), "#/settings");
    const shown = {};
    for (const name of ["display", "sound", "alarm", "group", "speaker/AABBCC0000A1"]) {
      await open(`#/settings/${name}`);
      const buttons = regions.app.byClass("is-planned");
      let raised = 0;
      for (const button of buttons) {
        button.click();
        await settle();
        if (toast()) raised += 1;
        regions.toast.click();
      }
      const values = [...regions.app.byClass("stepper-value"), ...regions.app.byClass("planned-value")].map((node) => node.textContent);
      shown[name] = { title: regions.app.byClass("page-title")[0].textContent, buttons: buttons.length, raised, values: [...new Set(values)], badges: regions.app.byClass("planned-badge").length, cards: regions.app.byClass("card").length, untranslated: regions.app.textContent.includes("settings.") };
    }
    await open("#/settings/speaker/AABBCC0000A9");
    const nobody = [regions.app.byClass("page-title")[0].textContent, regions.app.byClass("card").length];
    return { shown, asked, nobody };
  },
  // What a screen reader calls each row of buttons of which one is chosen, and how many it holds.
  async choiceGroups() {
    const named = (name) => regions.app.byClass(name).map((node) => [node.getAttribute("role"), node.getAttribute("aria-label"), node.childNodes.length]);
    await startPage({ ...statusOf(PLAYING), languages: ["en", "it"] }, "#/settings");
    const choices = [...named("lang-buttons"), ...named("mode-buttons")];
    await open("#/settings/group");
    return [...choices, ...named("layout-buttons")];
  },
  // Every layout pressed in turn, then the first one again: which places the plan shows, which button
  // is marked, what the plan says of itself, and whether anything was asked for or kept.
  async settingsLayouts() {
    await startPage(statusOf(PLAYING), "#/settings/group");
    const outside = [];
    globalThis.fetch = async (path) => outside.push(path);
    localStorage.setItem = (key) => outside.push(key);
    const buttons = regions.app.byClass("layout-button");
    const look = () => {
      const [plan] = regions.app.byClass("room-plan");
      const places = plan.byClass("place").map((one) => [one.textContent, one.className.split(" ").filter((name) => name.startsWith("at-"))]);
      return {
        chosen: buttons.filter((one) => one.getAttribute("aria-pressed") === "true").map((one) => one.textContent),
        places,
        seats: plan.byClass("place-seat").map((one) => one.className),
        label: plan.getAttribute("aria-label"),
        said: regions.app.byClass("layout-said").map((one) => [one.textContent, one.getAttribute("aria-live")]),
        kept: regions.app.byClass("layout-button").every((one, index) => one === buttons[index]),
      };
    };
    const opened = look();
    const pressed = [];
    for (const button of [...buttons, buttons[0]]) {
      button.focus();
      button.click();
      await settled();
      pressed.push({ ...look(), focus: document.activeElement === button, notice: toast() });
    }
    let raised = 0;
    buttons.at(-1).click();
    const places = regions.app.byClass("place");
    for (const place of places) {
      place.click();
      await settle();
      if (toast()) raised += 1;
      regions.toast.click();
    }
    return { names: buttons.map((one) => one.textContent), opened, pressed, outside, asked, raised: [raised, places.length] };
  },
  // A pause, and the buttons tapped before any status shows it: the main button, then a row's.
  async afterPause() {
    const later = heldTimers();
    const now = { number: "21117", name: "Wahl", station: "s2", shelf: { kind: "style", key: "11" } };
    await startPage(statusOf(PLAYING, now), "#/");
    house = (path) => (path.endsWith("pause") ? { changed: true } : new Refusal(404, "no_such_number"));
    const press = async (name) => {
      asked.length = 0;
      passTime(1000);
      regions.app.byClass(name)[0].click();
      await settled();
      return askedFor();
    };
    const tapped = [await press("play-stop")];
    const shown = [document.body.classList.contains("zone-plays"), regions.app.byClass("now-label")[0].textContent];
    await refreshStatus(); // the house does not show its pause yet
    tapped.push(await press("play-stop"));
    await open("#/shelf/style/11");
    tapped.push(await press("play"));
    await later.pass(5000); // and it never does: somebody played on elsewhere
    const undone = toast();
    tapped.push(await press("play"));
    return { tapped, shown, undone };
  },
  // Every button whose press means the opposite once the house has answered, pressed twice a quarter
  // of a second apart and once more after the half second, by finger and by keyboard: what the first
  // two asked for, and what the third did. Then two rows, one right after the other.
  async doublePress() {
    const later = heldTimers();
    const [own, hit] = [nowOn("s2", "21117", "Wahl"), nowOn("s1", "31211", "Wahl")];
    const cases = {
      mainStop: [PLAYING, "#/", own, "play-stop"],
      mainPlay: [SILENT, "#/", own, "play-stop"],
      power: [PLAYING, "#/", own, "power"],
      rowPlay: [SILENT, "#/search?q=wahl", hit, "play"],
      rowStop: [PLAYING, "#/search?q=wahl", hit, "play"],
      star: [PLAYING, "#/search?q=wahl", hit, "heart"],
    };
    await startPage(statusOf(SILENT), "#/search?q=wahl");
    const requests = () => asked.splice(0).map(([method, path, , body]) => [method, path.slice("/api/v1/".length), body]);
    const pressedBy = async (detail) => {
      const seen = {};
      for (const [name, [zone, hash, now, button_]] of Object.entries(cases)) {
        answers["/api/v1/status"] = statusOf(zone, now);
        await later.pass(5000); // whatever was switched before, the house's own word counts again
        await refreshStatus();
        await open(hash);
        house = quickHouse(now);
        const [node] = regions.app.byClass(button_);
        node.click(detail);
        await settled();
        await refreshStatus();
        passTime(250);
        node.click(detail && 2);
        await settled();
        const twice = requests();
        passTime(300);
        node.click(detail);
        await settled();
        seen[name] = { twice, then: requests() };
        passTime(10000);
      }
      return seen;
    };
    const byFinger = await pressedBy(1);
    const byKeyboard = await pressedBy(0);
    answers["/api/v1/status"] = statusOf(SILENT);
    await later.pass(5000);
    await refreshStatus();
    const [first, second] = regions.app.byClass("play");
    first.click();
    await settled();
    passTime(250);
    second.click();
    await settled();
    return { byFinger, byKeyboard, rows: requests() };
  },
  // Pause, then Play, whose answer says it plays: the main button pauses it again.
  async pauseThenPlay() {
    heldTimers();
    await startPage(statusOf(PLAYING, { number: "12", name: "Twelve" }), "#/");
    house = (path) => (path.endsWith("pause") ? { changed: true } : played("playing"));
    for (let tap = 0; tap < 3; tap += 1) {
      passTime(1000);
      regions.app.byClass("play-stop")[0].click();
      await settled();
    }
    return askedFor();
  },
  // A status that agrees with the pause ends the wait for one: the next that differs is believed.
  async agreed() {
    const later = heldTimers();
    const now = { number: "12", name: "Twelve" };
    await startPage(statusOf(PLAYING, now), "#/");
    house = () => ({ changed: true });
    regions.app.byClass("play-stop")[0].click();
    await settled();
    const plays = () => document.body.classList.contains("zone-plays");
    const states = [plays()];
    for (const paused of [true, false]) {
      answers["/api/v1/status"] = statusOf({ ...PLAYING, paused }, now);
      await refreshStatus();
      states.push(plays());
    }
    return { states, waiting: later.delays().filter((ms) => ms === 5000).length };
  },
  // A pause, or every speaker switched off, while a play is still being asked: what is said, and at the end.
  async whileAsking() {
    const said = {};
    await startPage(statusOf(SILENT), "#/own");
    for (const [name, press] of [["pause", () => pauseHouse()], ["off", () => regions.rail.byClass("power")[0].click()]]) {
      let answer;
      house = (path) => (path.endsWith(name) ? { changed: true } : new Promise((resolve) => (answer = resolve)));
      passTime(1000);
      regions.app.byClass("play")[0].click();
      await settled();
      press();
      await settled();
      const between = toast();
      const busy = button(regions.app.byClass("play")[0]).busy;
      answer(played("stopped", { name: "Twelve" }));
      await settled();
      said[name] = { between, busy, after: toast() };
    }
    return said;
  },
  // A house that takes a request and never answers: how long the page waits, and what it says then.
  async unanswered() {
    const later = heldTimers();
    const now = { number: "12", name: "Twelve" };
    await startPage({ ...statusOf(SILENT, now), volume: 24, volume_step: 3 }, "#/");
    house = never;
    const told = {};
    const taps = { play: ["play-stop", 22000], step: ["step", 22000], power: ["power", 7000], volume: ["volume-step", 7000] };
    for (const [name, [button_, ms]] of Object.entries(taps)) {
      later.forget();
      regions.app.byClass(button_)[0].click();
      await settled();
      const waits = later.delays();
      await later.pass(ms);
      told[name] = { waits, said: toast(), busy: button(regions.app.byClass("play-stop")[0]).busy };
    }
    later.forget();
    answers["/api/v1/status"] = undefined;
    const answering = globalThis.fetch;
    globalThis.fetch = (path, options) => unanswering(path, options, answering);
    refreshStatus();
    await settled();
    const waits = later.delays();
    await later.pass(7000);
    told.status = { waits, said: regions.app.byClass("status-line")[0].textContent };
    return told;
  },
  // Pause and Play tapped one after the other and answered the other way round, then the same the
  // other way: the later tap is what the page shows, whichever answer comes last.
  async lastWordHolds() {
    heldTimers();
    await startPage(statusOf(PLAYING), "#/");
    const answered = [];
    house = () => new Promise((resolve) => answered.push(resolve));
    const plays = () => document.body.classList.contains("zone-plays");
    pauseHouse();
    play("12", "Twelve");
    await settled();
    answered[1](played("playing"));
    await settled();
    answered[0]({ changed: true });
    await settled();
    const playLast = plays();
    answered.length = 0;
    play("13", "Thirteen");
    pauseHouse();
    await settled();
    answered[1]({ changed: true });
    await settled();
    answered[0](played("playing"));
    await settled();
    return { playLast, pauseLast: plays() };
  },
  // An answer whose head arrives and whose body never does.
  async halfAnAnswer() {
    const later = heldTimers();
    await startPage({ ...statusOf(PLAYING), volume: 24, volume_step: 3 }, "#/");
    globalThis.fetch = async (_path, { signal }) => ({
      ok: true,
      status: 200,
      json: () => new Promise((_resolve, reject) => signal.addEventListener("abort", () => reject(new Error("aborted")))),
    });
    regions.app.byClass("volume-step")[0].click();
    await settled();
    await later.pass(7000);
    return { said: toast() };
  },
  // A search typed on while the one before it is still out: the older one ends at once, as nothing.
  async searchTypedOn() {
    heldTimers();
    globalThis.fetch = (path, options) => (path.includes("q=wa&") || path.endsWith("q=wa") ? unanswering(path, options) : Promise.resolve({ ok: true, status: 200, json: async () => ({ path }) }));
    const older = api.search("wa");
    const newer = api.search("wahl");
    return { older: await Promise.race([older, settled().then(() => "still out")]), newer: (await newer) !== null };
  },
  // Play before the house has said anything of itself: its bound is asked for first.
  async playUnknown() {
    const later = heldTimers();
    const status = statusOf(SILENT);
    await startPage(undefined, "#/own");
    house = never;
    answers["/api/v1/status"] = status;
    regions.app.byClass("play")[0].click();
    await settled();
    return { asked: askedFor(), waits: later.delays() };
  },
  // The now card's label and whether the zone counts as playing, for the house off, on with no
  // box in multiroom, and on with one box in multiroom.
  async nowLabel() {
    const now = { number: "6", name: "Radio", station: null, shelf: null };
    const speakers = (states) => states.map((state, index) => ({ name: `Box ${index}`, state }));
    const cases = {
      off: { house_on: false, now, speakers: speakers(["in_multiroom"]) },
      paused: { house_on: true, paused: true, now, speakers: speakers(["in_multiroom"]) },
      nobody: { house_on: true, now, speakers: speakers(["not_in_multiroom", "on_its_own"]) },
      one: { house_on: true, now, speakers: speakers(["not_in_multiroom", "in_multiroom"]) },
    };
    const shown = {};
    await startPage(statusOf(PLAYING), "#/");
    for (const [key, status] of Object.entries(cases)) {
      answers["/api/v1/status"] = statusOf(status, now);
      await refreshStatus();
      shown[key] = { label: regions.app.byClass("now-label")[0].textContent, plays: zonePlays(status) };
    }
    return shown;
  },
  // ---- what a press shows before the house has done it ----

  // A speaker off is switched on with a tap on its tile while the house has not answered: every place
  // that shows it, then through an old status, the answer, a speaker that is on but not in yet, the
  // speaker in, and the house's own next change.
  async pressShown() {
    const later = heldTimers();
    const zone = roomsZone();
    await startPage(statusOf(zone), "#/");
    const answers_ = heldAnswers();
    await tapTile(1);
    const looks = { pressed: roomLook(1) };
    looks.other = roomLook(0);
    await read(zone);
    looks.oldStatus = roomLook(1);
    await answers_.next({ changed: true });
    await read(zone);
    looks.answered = roomLook(1);
    await read(roomsZone({}, { power: "on" }));
    looks.onItsWay = roomLook(1);
    for (const ms of [600, 2500]) await later.pass(ms); // the reads every such press is followed by
    const readsOn = [later.delays().filter((ms) => ms === 2500).length];
    await open("#/speakers");
    looks.card = cardLook(1);
    await read(roomsZone({}, { power: "on", state: "in_multiroom", volume: 20 }));
    looks.agreed = cardLook(1);
    await read(zone);
    looks.houseAgain = cardLook(1);
    await later.pass(2500);
    readsOn.push(later.delays().filter((ms) => ms === 2500).length);
    return { looks, readsOn, asked: askedFor(), toast: toast(), left: later.delays().filter((ms) => ms === 20000).length };
  },
  // The same press in the spinner's mode: nothing changes but the pressed control, which is busy.
  async pressSpins() {
    heldTimers();
    keepPressMode("spinner");
    const zone = roomsZone();
    await startPage(statusOf(zone), "#/");
    const held = heldAnswers();
    const node = regions.app.byClass("speaker-tile")[1];
    await tapTile(1);
    const looks = { pressed: roomLook(1), other: roomLook(0) };
    await tapTile(1); // still under way: nothing to ask again
    await held.next({ changed: true });
    await read(zone);
    looks.answered = roomLook(1);
    await read(roomsZone({}, { power: "on", state: "in_multiroom", volume: 20 }));
    looks.agreed = roomLook(1);
    const sameNode = regions.app.byClass("speaker-tile")[1] === node;
    await open("#/speakers");
    passTime(1000);
    regions.app.byClass("is-alone")[0].click();
    await settled();
    looks.card = cardLook(0);
    return { looks, asked: askedFor(), sameNode };
  },
  // A press the house refuses, and one it never carries out: the control goes back and the notice says why.
  async pressUndone() {
    const later = heldTimers();
    const zone = roomsZone();
    await startPage(statusOf(zone), "#/");
    house = () => new Refusal(503, "unavailable");
    await tapTile(1);
    const refused = { look: roomLook(1), toast: toast() };
    house = () => ({ changed: true });
    await tapTile(1);
    await tapTile(2);
    regions.toast.click();
    const stands = [roomLook(1), roomLook(2)];
    await later.pass(20000);
    const runOut = { looks: [roomLook(1), roomLook(2)], toast: toast() };
    await tapTile(1); // pressed again: it is asked again, and the house does it at the last moment
    regions.toast.click();
    answers["/api/v1/status"] = statusOf(roomsZone({}, { power: "on", state: "in_multiroom", volume: 20 }));
    await later.pass(20000);
    return { refused, stands, runOut, atLast: { look: roomLook(1), toast: toast() }, asked: asked.length };
  },
  // Two presses on one speaker before the house has answered either, a refusal of the first coming
  // back last; and a press on another speaker beside them.
  async pressTwice() {
    heldTimers();
    const zone = roomsZone();
    await startPage(statusOf(zone), "#/");
    const held = heldAnswers();
    await tapTile(1);
    await tapTile(2);
    await tapTile(1);
    const looks = { twice: roomLook(1), other: roomLook(2) };
    await held.refuse(0);
    looks.lateRefusal = [roomLook(1), toast()];
    await held.refuse(1);
    looks.otherRefused = [roomLook(1), roomLook(2), toast()];
    return { looks, asked: askedFor() };
  },
  // A status read that was under way when the house answered, then one that has not caught up, and
  // one that comes back after a later one.
  async pressStaleRead() {
    heldTimers();
    const zone = roomsZone();
    await startPage(statusOf(zone), "#/");
    const held = heldAnswers();
    await tapTile(0); // the speaker in multiroom: off
    const reads = heldReads();
    const older = refreshStatus();
    await settled();
    await held.next({ changed: true });
    await reads.answer(0, statusOf(roomsZone({ power: "standby", state: "not_in_multiroom", volume: null })));
    await older; // it agrees with the press, but was read before the answer: that proves nothing
    const behind = refreshStatus();
    await settled();
    await reads.answer(1, statusOf(zone));
    await behind;
    const looks = { behind: roomLook(0) };
    const newer = refreshStatus();
    const newest = refreshStatus();
    await settled();
    await reads.answer(3, statusOf(roomsZone({ power: "standby", state: "not_in_multiroom", volume: null })));
    await newest;
    await reads.answer(2, statusOf(zone)); // read before the one just shown
    await newer;
    return { ...looks, last: roomLook(0) };
  },
  // The house's power button with one speaker in multiroom and one just pressed on: both go off at
  // once, in every place; then the house says there was nothing to switch off.
  async pressAllOff() {
    heldTimers();
    const zone = roomsZone();
    await startPage(statusOf(zone), "#/");
    const held = heldAnswers();
    await tapTile(1);
    passTime(1000);
    regions.app.byClass("power")[0].click();
    await settled();
    const looks = { pressed: [roomLook(0), roomLook(1)] };
    const askedOff = askedFor();
    await held.last({ changed: false });
    await held.at(1, { changed: false }); // the speaker's own: it was off already
    looks.nothing = [roomLook(0), toast()];
    house = () => new Refusal(503, "unavailable");
    passTime(1000);
    regions.app.byClass("power")[0].click();
    await settled();
    looks.refused = [roomLook(0), toast()];
    return { looks, asked: askedOff };
  },
  // The house's power button in the spinner's mode.
  async pressAllOffSpins() {
    heldTimers();
    keepPressMode("spinner");
    const zone = roomsZone();
    await startPage(statusOf(zone), "#/");
    house = never;
    const [power] = regions.app.byClass("power");
    power.click();
    await settled();
    passTime(1000);
    power.click();
    await settled();
    return { power: [pressed(power), power.getAttribute("aria-busy")], tiles: [roomLook(0).tile, roomLook(1).tile], asked: askedFor() };
  },
  // Quick presses of - and + for a speaker and for the house: the number adds up at once, stays
  // through an old status and ends at what the house says; a step refused is taken off again.
  async volumeAtOnce() {
    const later = heldTimers();
    const zone = roomsZone({ volume: 20 });
    await startPage(statusOf(zone), "#/speakers");
    const held = heldAnswers();
    const card = () => regions.app.byClass("speaker-card")[0];
    const number = () => card().byClass("volume-value")[0].textContent;
    const turn = async (at) => {
      card().byClass("volume-step")[at].click();
      await settled();
    };
    const seen = [];
    for (const at of [1, 1, 1, 0]) {
      await turn(at);
      seen.push(number());
    }
    await read(roomsZone({ volume: 22 }));
    seen.push(number());
    await held.refuse(0);
    const refused = [number(), toast()];
    for (const at of [1, 2, 3]) await held.at(at, {});
    await read(roomsZone({ volume: 20 }));
    const between = number();
    await read(roomsZone({ volume: 22 }));
    const agreed = number();
    await read(roomsZone({ volume: 35 }));
    const after = number();
    // The house's own level, which its speakers' limits may keep from moving as far as was asked.
    house = () => ({});
    await read(roomAt(1));
    await open("#/");
    const houseNumber = () => regions.app.byClass("volume-value")[0].textContent;
    const [quieter, louder] = regions.app.byClass("volume-step");
    const bottom = [];
    for (let press = 0; press < 2; press += 1) {
      quieter.click();
      await settled();
      bottom.push(houseNumber());
    }
    await read(roomAt(0));
    await read(roomAt(97));
    const top = [];
    for (let press = 0; press < 3; press += 1) {
      louder.click();
      await settled();
      top.push(houseNumber());
    }
    regions.toast.click();
    answers["/api/v1/status"] = statusOf(roomAt(98));
    await later.pass(3000);
    const clipped = [houseNumber(), toast()];
    louder.click();
    await settled();
    await later.pass(3000);
    const waits = houseNumber();
    await later.pass(5000);
    return { seen, refused, between, agreed, after, bottom, top, clipped, stuck: [waits, houseNumber(), toast()], asked: askedFor().map(([, { step }]) => step) };
  },
  // The slider in the spinner's mode: a finger has moved it, so it stays there at once all the same.
  async slideSpins() {
    heldTimers(300);
    keepPressMode("spinner");
    await startPage(statusOf(roomAt(30)), "#/");
    const held = heldAnswers();
    const [slider] = regions.app.byClass("volume-slider");
    slider.value = "24";
    slider.fire("input");
    slider.fire("change");
    await settled();
    const shown = () => [slider.value, regions.app.byClass("volume-value")[0].textContent];
    const seen = [shown()];
    await held.next({});
    await read(roomAt(30));
    seen.push(shown());
    await read(roomAt(24));
    await read(roomAt(31));
    return [...seen, shown()];
  },
  // - and + in the spinner's mode: the number waits for the house and the pressed button is busy.
  async volumeSpins() {
    heldTimers();
    keepPressMode("spinner");
    await startPage(statusOf(roomAt(20)), "#/");
    const held = heldAnswers();
    const [down, up] = regions.app.byClass("volume-step");
    const look = () => [regions.app.byClass("volume-value")[0].textContent, down.getAttribute("aria-busy"), up.getAttribute("aria-busy")];
    up.click();
    up.click();
    await settled();
    const pressed_ = look();
    await held.next({});
    await held.next({});
    await read(roomAt(22));
    const half = look();
    await read(roomAt(24));
    return { pressed: pressed_, half, agreed: look(), asked: asked.length };
  },
  // Play in a row, with a speaker in multiroom: what the row, the main button and the now card show
  // before the answer, and after an answer that says otherwise.
  async playAtOnce() {
    heldTimers();
    const now = { number: "6", name: "Radio" };
    await startPage(statusOf(PLAYING, now), "#/search?q=wahl");
    const held = heldAnswers();
    const look = () => {
      const [first] = regions.app.byClass("play");
      return {
        row: [regions.app.byClass("row-station")[0].classList.contains("is-playing"), playIcon(first), first.getAttribute("aria-busy"), first.getAttribute("aria-label")],
        main: playIcon(regions.aside.byClass("play-stop")[0]),
        card: ["now-label", "now-name"].map((name) => regions.aside.byClass(name)[0].textContent),
      };
    };
    const tap = async () => {
      passTime(1000);
      regions.app.byClass("play")[0].click();
      await settled();
    };
    const before = look();
    await tap();
    const asking = { ...look(), toast: toast() };
    await read(PLAYING, now);
    const oldStatus = look();
    await held.next(played("no_audio"));
    const silent = { ...look(), toast: toast() };
    await tap();
    await held.next(played("playing"));
    await read(PLAYING, now);
    const answered = look();
    await read(PLAYING, { number: "31211", name: "Wahl", station: "s1" });
    const agreed = look();
    await tap(); // it plays: the same button pauses
    const paused = look();
    await held.next({ changed: true });
    await read(PLAYING, { number: "31211", name: "Wahl", station: "s1" });
    return { before, asking, oldStatus, silent, answered, agreed, paused, pausedAnswered: look(), asked: askedFor() };
  },
  // Play and pause in the spinner's mode, and a pause the house refuses in the other.
  async playSpins() {
    heldTimers();
    keepPressMode("spinner");
    const now = { number: "6", name: "Radio" };
    await startPage(statusOf(PLAYING, now), "#/search?q=wahl");
    const held = heldAnswers();
    const [first] = regions.app.byClass("play");
    const main = regions.aside.byClass("play-stop")[0];
    const look = () => [playIcon(first), first.getAttribute("aria-busy"), playIcon(main), main.getAttribute("aria-busy"), regions.aside.byClass("now-label")[0].textContent];
    first.click();
    await settled();
    const asking = look();
    await held.next(played("no_audio"));
    const silent = look();
    main.click();
    await settled();
    const pausing = look();
    await held.next({ changed: true });
    await read({ ...PLAYING, paused: true }, now);
    return { asking, silent, pausing, paused: look() };
  },
  async pauseRefused() {
    heldTimers();
    await startPage(statusOf(PLAYING, { number: "6", name: "Radio" }), "#/");
    const held = heldAnswers();
    const main = regions.app.byClass("play-stop")[0];
    const look = () => [playIcon(main), regions.app.byClass("now-label")[0].textContent];
    main.click();
    await settled();
    const pressed_ = look();
    await held.refuse(0);
    const refused = [...look(), toast()];
    passTime(1000);
    main.click();
    await settled();
    await held.at(1, { changed: false });
    return { pressed: pressed_, refused, nothing: [...look(), toast()] };
  },
  // Play while no speaker is on: nobody can hear it, so nothing says that it plays.
  async playNobody() {
    heldTimers();
    await startPage(statusOf(SILENT, { number: "6", name: "Radio" }), "#/");
    const held = heldAnswers();
    const main = regions.app.byClass("play-stop")[0];
    const look = () => [playIcon(main), main.getAttribute("aria-busy"), regions.app.byClass("now-label")[0].textContent, toast()];
    main.click();
    await settled();
    const asking = look();
    await held.next(played("waiting", { name: "Radio", waiting_for: "no_speaker" }));
    return { asking, answered: look() };
  },
  // Next, pressed twice in a row, and previous beside it: busy until its last press is answered.
  async stepShown() {
    heldTimers();
    await startPage(statusOf(PLAYING, { number: "6", name: "Radio" }), "#/");
    const held = heldAnswers();
    const [back, on] = regions.app.byClass("step");
    const look = () => [back.getAttribute("aria-busy"), on.getAttribute("aria-busy")];
    on.click();
    on.click();
    await settled();
    const seen = [look()];
    await held.at(0, played("overtaken"));
    seen.push(look());
    await held.at(1, played("nobody"));
    seen.push(look(), toast());
    back.click();
    await settled();
    seen.push(look());
    await held.refuse(2);
    seen.push(look(), toast());
    return seen;
  },
  // The heart: filled at once, emptied by a second press before the first is answered, the house
  // asked one after the other; a refusal takes it back and says so in the notice.
  async heartAtOnce() {
    heldTimers();
    await startPage(statusOf(SILENT), "#/search?q=wahl");
    const held = heldAnswers();
    const [first] = regions.app.byClass("heart");
    const press = async () => {
      passTime(1000);
      first.click();
      await settled();
    };
    await press();
    const seen = [heartOf(first)];
    await press();
    seen.push(heartOf(first));
    const before = asked.length;
    await held.next(null);
    seen.push(heartOf(first));
    const methods = asked.map(([method]) => method);
    await held.next(null);
    seen.push(heartOf(first));
    await press();
    await held.next(new Refusal(503, "unavailable"));
    return { seen, before, methods, refused: [heartOf(first), toast()] };
  },
  async heartSpins() {
    heldTimers();
    keepPressMode("spinner");
    await startPage(statusOf(SILENT), "#/search?q=wahl");
    const held = heldAnswers();
    const [first] = regions.app.byClass("heart");
    const seen = [];
    for (let press = 0; press < 2; press += 1) {
      passTime(1000);
      first.click();
      await settled();
      seen.push(heartOf(first));
    }
    await held.next(null);
    return { seen, answered: heartOf(first), asked: asked.length };
  },
  // The settings page's choice: what a browser starts with, a word it does not know, and a press.
  async pressModes() {
    heldTimers();
    localStorage.setItem("zonemaster.pressFeedback", "blink");
    await startPage(statusOf(roomsZone()), "#/settings");
    house = never;
    const buttons = () => regions.app.byClass("mode-button").slice(-2);
    const chosen = () => buttons().map((one) => [one.textContent, pressed(one)]);
    const start = [chosen(), document.body.classList.contains("press-spinner")];
    await open("#/");
    await tapTile(1);
    const shownAtOnce = roomLook(1).tile;
    await open("#/settings");
    buttons()[1].focus();
    buttons()[1].click();
    await settled();
    const picked = [chosen(), document.body.classList.contains("press-spinner"), localStorage.getItem("zonemaster.pressFeedback")];
    const focus = document.activeElement === buttons()[1];
    await open("#/");
    return { start, shownAtOnce, picked, focus, after: roomLook(1).tile };
  },
};

// A press that may end a pause: how it is made, what the house answers when it takes it, and the
// speakers it changes, first on their way and then arrived.
const joining = [{}, { power: "on" }];
const joined = [{}, { power: "on", state: "in_multiroom", volume: 20 }];
const everyoneOff = [{ power: "standby", state: "not_in_multiroom", volume: null }];
const rowGroup = (index) => regions.aside.byClass("speaker-row")[index].byClass("group")[0].click();
const PRESSES = {
  power: { press: () => regions.app.byClass("power")[0].click(), taken: { changed: true }, zones: [everyoneOff, everyoneOff] },
  speakerOn: { press: () => regions.app.byClass("speaker-tile")[1].click(), taken: { changed: true }, zones: [joining, joined] },
  multiroom: { press: () => rowGroup(1), taken: { changed: true }, zones: [joining, joined] },
  play: { press: () => play("12", "Twelve"), taken: played("playing", { number: "12", name: "Twelve" }), zones: [[], []], number: "12" },
  step: { press: () => regions.app.byClass("step")[1].click(), taken: played("stepped", { number: "6", name: "Radio" }), zones: [[], []] },
  lastOff: { press: () => regions.app.byClass("speaker-tile")[0].click(), taken: { changed: true }, zones: [everyoneOff, everyoneOff] },
  alone: { press: () => rowGroup(0), taken: { changed: true }, zones: [[{ state: "on_its_own" }], [{ state: "on_its_own" }]] },
};

// A pause the house has answered and not reported yet, then ``name`` a second later; ``look()`` is the
// main button (its icon, whether it is busy), the now card's label and the notice since the last look.
async function pauseThen(mode, name) {
  const later = heldTimers();
  keepPressMode(mode);
  const { press, taken, zones, number = "6" } = PRESSES[name];
  const start = { number: "6", name: "Radio" };
  await startPage(statusOf(roomsZone(), start), "#/");
  const held = heldAnswers();
  const main = regions.app.byClass("play-stop")[0];
  const look = () => {
    const seen = [playIcon(main), busyOf(main), regions.app.byClass("now-label")[0].textContent, toast()];
    regions.toast.click();
    return seen;
  };
  const tap = async (act) => {
    passTime(1000);
    act();
    await settled();
  };
  const reports = (paused, zone) => read({ ...roomsZone(...zone), paused }, { number, name: number === "6" ? "Radio" : "Twelve" });
  await tap(() => main.click());
  await held.next({ changed: true });
  look();
  return { later, held, look, tap, reports, press: () => tap(press), taken, zones };
}

const PAUSE_CASES = {
  // The house takes the press at once, and its status never shows the pause.
  async taken({ later, held, look, reports, press, taken, zones }) {
    await press();
    await held.at(1, taken);
    look();
    await reports(false, zones[0]);
    const onItsWay = look();
    await later.pass(5000);
    const timeUp = look();
    await reports(false, zones[1]);
    await later.pass(5000);
    return { onItsWay, timeUp, arrived: look() };
  },
  // The house takes it, but answers only after the time the pause had is up.
  async slow({ later, held, look, reports, press, taken, zones }) {
    await press();
    look();
    await reports(false, zones[0]);
    await later.pass(5000);
    const waiting = look();
    await held.at(1, taken);
    look();
    await later.pass(5000);
    return { waiting: waiting[3], after: look() };
  },
  // The house refuses it, and the pause never comes true either.
  async refused({ later, held, look, press }) {
    await press();
    await held.refuse(1);
    const refused = look();
    await later.pass(5000);
    return { refused, timeUp: look() };
  },
  // The house refuses it only after the time the pause had is up: from then on the pause has it again.
  async refusedLate({ later, held, look, press }) {
    await press();
    await later.pass(5000);
    look();
    await held.refuse(1);
    const refused = look();
    await later.pass(5000);
    return { refused, timeUp: look() };
  },
  // Pause once more before the press is answered, which the house does after all.
  async pausedAgain({ later, held, look, tap, reports, press, taken, zones }) {
    await press();
    await tap(() => pauseHouse());
    const pauses = asked.filter(([, path]) => path.endsWith("/pause")).length;
    if (pauses < 2) return { pauses };
    await held.at(2, { changed: true });
    look();
    await held.at(1, taken);
    const answered = look().slice(0, 3);
    await reports(true, zones[0]);
    const reported = look();
    await later.pass(5000);
    return { answered, reported, timeUp: look(), pauses };
  },
  // The house's own reading after the press is that it is paused, as before.
  async stillPaused({ later, held, look, reports, press, taken, zones }) {
    await press();
    await held.at(1, taken);
    look();
    await reports(true, zones[0]);
    const reported = look();
    await later.pass(5000);
    return { reported, timeUp: look() };
  },
  // A status read that was under way when the house ended the pause still tells of it.
  async lateStatus({ held, look, reports, press, taken, zones }) {
    await press();
    await held.at(1, taken);
    look();
    await reports(true, zones[0]);
    const late = look();
    await reports(false, zones[0]);
    await reports(true, zones[0]); // somebody paused elsewhere: the house is believed again
    return { late, elsewhere: look() };
  },
  // The house answers that it changed nothing: it was so already.
  async nothing({ later, held, look, press }) {
    await press();
    await held.at(1, { changed: false });
    const answered = look();
    await later.pass(5000);
    return { answered: answered.slice(0, 3), timeUp: look() };
  },
};

for (const mode of ["immediate", "spinner"]) {
  for (const name of Object.keys(PRESSES)) {
    for (const [end, run] of Object.entries(PAUSE_CASES)) scenarios[`${end}/${name}/${mode}`] = async () => run(await pauseThen(mode, name));
  }
  // The pause is answered only after a speaker switched on behind it: it is over by then, and not said.
  scenarios[`pauseAnsweredLast/${mode}`] = async () => {
    const later = heldTimers();
    keepPressMode(mode);
    await startPage(statusOf(roomsZone(), { number: "6", name: "Radio" }), "#/");
    const held = heldAnswers();
    pauseHouse();
    await tapTile(1);
    await held.at(1, { changed: true });
    await held.at(0, { changed: true });
    const said = toast();
    await later.pass(5000);
    return [said, toast()];
  };
  // The last speaker is switched off, then the house: nobody was left to switch off, and the pause is over all the same.
  scenarios[`emptyHouseOff/${mode}`] = async () => {
    const { later, held, look, press } = await pauseThen(mode, "lastOff");
    await press();
    await held.at(1, { changed: true });
    if (mode === "spinner") await read(roomsZone(...everyoneOff), { number: "6", name: "Radio" });
    passTime(1000);
    PRESSES.power.press();
    await settled();
    await held.at(2, { changed: false });
    look();
    await later.pass(5000);
    return look()[3];
  };
  // Two stations tapped: the first ends the pause but is answered after the second tap, which finds no sound.
  scenarios[`pauseEndedByTheEarlierPlay/${mode}`] = async () => {
    const { later, held, look, press, taken } = await pauseThen(mode, "play");
    await press();
    play("13", "Thirteen");
    await settled();
    await held.at(1, taken);
    await held.at(2, played("no_audio", { number: "13", name: "Thirteen" }));
    const answered = look().slice(0, 3);
    await later.pass(5000);
    return { answered, timeUp: look()[3] };
  };
}

// ---- a press the house answers with "nothing changed", a house that cannot be asked, and answers that come late ----

// The house stops answering its status until the function given back is called.
function unreachable() {
  const answering = globalThis.fetch;
  globalThis.fetch = async (path, options) => {
    if (path === "/api/v1/status") throw new TypeError("no network");
    return answering(path, options);
  };
  return () => (globalThis.fetch = answering);
}
const said = () => {
  const text = toast();
  regions.toast.click();
  return text;
};
const RADIO = { number: "6", name: "Radio" };
const AT_AUX = { power: "on", state: "not_in_multiroom", volume: 20 };
const IN_ZONE = { power: "on", state: "in_multiroom", volume: 20 };
const OWN = { power: "on", state: "on_its_own", volume: 20 };

// The house has nothing to change: ``press`` on speaker ``index``, then what its status says of that
// speaker at each look: after 600 and 2500 ms, 3 s and 20 s after the answer.
const UNCHANGED = {
  aux: { index: 1, press: () => tapTile(1), reports: [AT_AUX, AT_AUX, AT_AUX, AT_AUX] },
  onItsOwn: { index: 1, press: () => tapTile(1), reports: [OWN, OWN, OWN, OWN] },
  joining: { index: 1, press: () => tapTile(1), reports: [AT_AUX, IN_ZONE, IN_ZONE, IN_ZONE] },
  offAgain: { index: 1, press: () => rowGroup(1), reports: [{}, {}, {}, {}] },
  leaving: { index: 0, press: () => rowGroup(0), reports: [{}, {}, OWN, OWN] },
  // Pressed on and, before the house answered, off with the whole house: it comes on after all.
  offWithTheHouse: {
    index: 1,
    press: async () => {
      await tapTile(1);
      passTime(1000);
      regions.app.byClass("power")[0].click();
    },
    reports: [IN_ZONE],
  },
  offAlready: { index: 0, press: () => tapTile(0), reports: [{ power: "standby", state: "not_in_multiroom", volume: null }] },
};

// A press the house takes, whose result it reports only after nobody could ask it for a while.
const TAKEN = {
  speaker: { press: () => tapTile(1), wait: [20000], good: () => read(roomsZone({}, IN_ZONE), RADIO), bad: () => read(roomsZone(), RADIO) },
  pause: { press: () => pauseHouse(), wait: [5000], good: () => read({ ...roomsZone(), paused: true }, RADIO), bad: () => read(roomsZone(), RADIO) },
  play: { press: () => play("12", "Twelve"), answer: played("playing", { number: "12", name: "Twelve" }), wait: [5000], good: () => read(roomsZone(), { number: "12", name: "Twelve" }), bad: () => read(roomsZone(), RADIO) },
  volume: { press: () => regions.app.byClass("volume-step")[1].click(), wait: [3000, 5000], good: () => read({ ...roomsZone({ volume: 22 }), volume: 22 }, RADIO), bad: () => read(roomsZone(), RADIO) },
};
const houseLook = () => ({
  tile: roomLook(1).tile,
  main: [playIcon(regions.app.byClass("play-stop")[0]), busyOf(regions.app.byClass("play-stop")[0])],
  label: regions.app.byClass("now-label")[0].textContent,
  volume: [regions.app.byClass("volume-value")[0].textContent, busyOf(regions.app.byClass("volume-step")[1])],
});

for (const mode of ["immediate", "spinner"]) {
  const begin = async (zone, now = RADIO) => {
    const later = heldTimers();
    keepPressMode(mode);
    await startPage(statusOf(zone, now), "#/");
    return later;
  };
  for (const [name, { index, press, reports }] of Object.entries(UNCHANGED)) {
    scenarios[`unchanged/${name}/${mode}`] = async () => {
      const later = await begin(roomsZone());
      house = () => ({ changed: false });
      await press();
      await settled();
      const looks = [[roomLook(index).tile, said()]];
      for (const [at, ms] of [600, 2500, 3000, 20000].entries()) {
        const changes = index === 0 ? [reports[at] ?? reports.at(-1)] : [{}, reports[at] ?? reports.at(-1)];
        answers["/api/v1/status"] = statusOf(roomsZone(...changes), RADIO);
        await later.pass(ms);
        looks.push([roomLook(index).tile, said()]);
      }
      return looks;
    };
  }
  for (const [name, { press, answer = { changed: true }, wait, good, bad }] of Object.entries(TAKEN)) {
    for (const [end, report] of Object.entries({ good, bad })) {
      scenarios[`unreachable/${name}/${end}/${mode}`] = async () => {
        const later = await begin(roomsZone());
        house = () => answer;
        await press();
        await settled();
        said();
        const wished = houseLook();
        const reachable = unreachable();
        const told = [];
        for (const ms of wait) {
          await later.pass(ms);
          told.push(said());
        }
        for (const ms of [600, 1500, 2500, 3000, 4000]) await later.pass(ms); // the reads the press is followed by
        const lookingOn = [later.delays().includes(2500)];
        const away = { same: JSON.stringify(houseLook()) === JSON.stringify(wished), said: told.filter(Boolean), line: regions.app.byClass("status-line")[0].textContent };
        reachable();
        await report();
        for (const ms of wait.slice(1)) {
          await later.pass(ms); // a volume that has not moved yet has its second wait from here
        }
        const back = { ...houseLook(), said: said(), line: regions.app.byClass("status-line")[0].textContent };
        await report();
        await later.pass(2500);
        lookingOn.push(later.delays().includes(2500));
        return { away, back, lookingOn, again: said() };
      };
    }
  }
  // Two status reads come back after the time was up: one begun before the house's answer, one before
  // the time was up. Then the read the page makes because it is.
  scenarios[`unreachable/staleRead/${mode}`] = async () => {
    const later = await begin(roomsZone());
    const held = heldAnswers();
    await tapTile(1);
    const reads = heldReads();
    refreshStatus();
    await settled();
    await held.next({ changed: true });
    const wished = roomLook(1).tile;
    refreshStatus();
    await settled();
    await later.pass(20000);
    const stale = [];
    for (const index of [0, 1]) {
      await reads.answer(index, statusOf(roomsZone(), RADIO));
      stale.push([roomLook(1).tile, said()]);
    }
    await reads.answer(2, statusOf(roomsZone({}, IN_ZONE), RADIO));
    return { wished, stale, fresh: [roomLook(1).tile, said()] };
  };
  // Two speakers whose time ran out while nobody could be asked: one notice names both.
  scenarios[`unreachable/two/${mode}`] = async () => {
    const later = await begin(roomsZone());
    house = () => ({ changed: true });
    await tapTile(1);
    await tapTile(2);
    const reachable = unreachable();
    await later.pass(20000);
    reachable();
    await read(roomsZone(), RADIO);
    return said();
  };

  // One press of a house volume button with the speakers at ``levels``, which report ``then`` (their
  // mean as the service rounds it) from the first status read on.
  const turned = (levels, then, step, at = 0) => async () => {
    const mean = (of) => Math.floor((2 * of.reduce((sum, one) => sum + one, 0) + of.length) / (2 * of.length));
    const zone = (of) => ({ house_on: true, volume: mean(of), volume_step: step, speakers: of.map((volume, index) => ({ ...box(index + 1, "in_multiroom"), volume })) });
    const later = await begin(zone(levels));
    house = () => ({});
    const look = () => [regions.app.byClass("volume-value")[0].textContent, busyOf(regions.app.byClass("volume-step")[at]), said()];
    regions.app.byClass("volume-step")[at].click();
    await settled();
    const looks = [look()];
    answers["/api/v1/status"] = statusOf(zone(then), RADIO);
    for (const ms of [600, 3000, 5000]) {
      await later.pass(ms);
      looks.push(look());
    }
    return looks;
  };
  scenarios[`turned/oneMoved/${mode}`] = turned([12, 0, 0, 0], [10, 0, 0, 0], 2);
  scenarios[`turned/twoRooms/${mode}`] = turned([0, 30], [0, 29], 1);
  scenarios[`turned/partOfTheWay/${mode}`] = turned([12, 0, 0, 0], [11, 0, 0, 0], 2);
  scenarios[`turned/noneMoved/${mode}`] = turned([12, 0, 0, 0], [12, 0, 0, 0], 2);
  scenarios[`turned/allAtNothing/${mode}`] = turned([0, 0], [0, 0], 2);
  scenarios[`turned/allAtFull/${mode}`] = turned([100, 100], [100, 100], 2, 1);

  // A play and a step right after it, answered in either order or the play before the step was pressed;
  // the house ends where it began. ``zone`` and ``more`` make it one the play switched on.
  const steppedBack = (order, zone = roomsZone(), more = {}) => async () => {
    const eleven = { number: "11", name: "Eleven" };
    const later = await begin(zone, eleven);
    const held = heldAnswers();
    const look = () => [...houseLook().main, houseLook().label, roomLook(0).house[0]];
    const twelve = () => held.at(0, played("playing", { number: "12", name: "Twelve", ...more }));
    const eleventh = () => held.at(1, played("playing", eleven));
    play("12", "Twelve");
    await settled();
    if (order === "playFirst") await twelve();
    regions.app.byClass("step")[0].click();
    await settled();
    if (order === "playThenStep") await twelve();
    await eleventh();
    if (order === "stepThenPlay") await twelve();
    const answered = [look(), said()];
    await read({ ...zone, house_on: true, paused: false }, eleven);
    const reported = look();
    await later.pass(5000);
    return { answered, reported, timeUp: [look(), said()] };
  };
  for (const order of ["playFirst", "playThenStep", "stepThenPlay"]) {
    scenarios[`steppedBack/${order}/${mode}`] = steppedBack(order);
    scenarios[`steppedBack/${order}/fromOff/${mode}`] = steppedBack(order, { ...roomsZone(), house_on: false, paused: true }, { switched_on: true });
  }
  // The house is back on its number long before it answers the step that took it there.
  scenarios[`steppedBack/slow/${mode}`] = async () => {
    const later = await begin(roomsZone());
    const held = heldAnswers();
    play("12", "Twelve");
    await held.next(played("playing", { number: "12", name: "Twelve" }));
    regions.app.byClass("step")[0].click();
    await settled();
    await read(roomsZone(), RADIO);
    said();
    await later.pass(5000);
    const waiting = said();
    await held.next(played("playing", { number: "6", name: "Radio" }));
    const answered = [houseLook().label, said()];
    await later.pass(5000);
    return { waiting, answered, timeUp: said() };
  };
  // The step after a play finds nothing to move: the number the play was answered with stays asked for.
  scenarios[`steppedBack/nowhere/${mode}`] = async () => {
    await begin(roomsZone());
    const held = heldAnswers();
    play("12", "Twelve");
    await held.next(played("playing", { number: "12", name: "Twelve" }));
    regions.app.byClass("step")[0].click();
    await settled();
    await held.next(played("nowhere", { number: "12", name: null }));
    return houseLook().label;
  };

  // ---- the house switched off while a speaker is still on its way on ----

  // Room2 is tapped on, then the house's power button pressed, with ``zone`` as reported. Room2's own
  // "off" is answered with ``own``, before the house's own answer or after it.
  const offBehindAnOn = (zone, own, ownFirst) => async () => {
    await begin(zone);
    const open = new Map();
    house = (path, sent) => new Promise((resolve) => open.set(`${path} ${sent.on ?? ""}`, resolve));
    const answer = async (request, body) => {
      open.get(request)?.(body);
      await settled();
      return said();
    };
    await tapTile(1);
    await answer("/api/v1/speakers/AABBCC0000A2/power true", { changed: true });
    passTime(1000);
    regions.app.byClass("power")[0].click();
    await settled();
    const requests = askedFor();
    const answered = [
      ["/api/v1/speakers/AABBCC0000A2/power false", own],
      ["/api/v1/off ", { changed: zone.speakers[0].power === "on" }],
    ];
    const notices = [];
    for (const [request, body] of ownFirst ? answered : answered.reverse()) notices.push(await answer(request, body));
    return { asked: requests, notices };
  };
  for (const [name, own] of Object.entries({ taken: { changed: true }, nothing: { changed: false }, refused: new Refusal(503, "busy") })) {
    for (const [order, first] of Object.entries({ ownFirst: true, houseFirst: false })) {
      scenarios[`offBehindAnOn/${name}/${order}/${mode}`] = offBehindAnOn(roomsZone(...everyoneOff), own, first);
    }
  }
  scenarios[`offBehindAnOn/withRoom1/${mode}`] = offBehindAnOn(roomsZone(), { changed: true }, true);
  // Room1 is in multiroom, ``comingOn`` (tile numbers) are on their way in, and the house's power button is
  // pressed. ``given`` comes in turn after that: the answer to a tile's own request by its number, the house's
  // to its power button as "house", to a pause as "paused" and to a play as "played"; "play", "power", "pause"
  // and a tile's "tap" are presses. Gives the notice standing after each and the waits then running, and the
  // tiles at the end. ``inTurn`` is the same without that first press.
  const OWN_OFF = { taken: { changed: true }, nothing: { changed: false }, refused: new Refusal(503, "busy") };
  const ANSWERS_AT = { house: "/api/v1/off", paused: "/api/v1/pause", played: "/api/v1/play" };
  const inTurn = (comingOn, given) => async () => {
    const arriving = (index) => (comingOn.includes(index) ? AT_AUX : {});
    const later = await begin(roomsZone());
    house = () => ({ changed: true });
    for (const index of comingOn) await tapTile(index);
    await read(roomsZone({}, arriving(1), arriving(2)), RADIO);
    const open = new Map(); // path -> what answers each request there that is still out, the oldest first
    house = (path) => new Promise((resolve) => open.set(path, [...(open.get(path) ?? []), resolve]));
    const power = () => {
      passTime(1000);
      regions.app.byClass("power")[0].click();
    };
    const notices = [];
    const looks = [];
    for (const [who, answer] of given) {
      if (who === "play") play(...(answer ?? ["12", "Twelve"]));
      else if (who === "power") power();
      else if (who === "pause") pauseHouse();
      else if (who === "tap") await tapTile(answer);
      else open.get(ANSWERS_AT[who] ?? `/api/v1/speakers/AABBCC0000A${who + 1}/power`).shift()(answer);
      await settled();
      notices.push(toast());
      looks.push(later.delays());
    }
    return { notices, looks, tiles: [0, ...comingOn].map((index) => roomLook(index).tile) };
  };
  const offAnswered = (comingOn, given) => async () => {
    const { notices, looks, tiles } = await inTurn(comingOn, [["power"], ...given])();
    return { notices: notices.slice(1), looks: looks.slice(1), tiles };
  };
  const HOUSE_OFF = ["house", { changed: true }];
  for (const [name, own] of Object.entries(OWN_OFF)) {
    scenarios[`offAnswered/${name}/ownFirst/${mode}`] = offAnswered([1], [[1, own], HOUSE_OFF]);
    scenarios[`offAnswered/${name}/houseFirst/${mode}`] = offAnswered([1], [HOUSE_OFF, [1, own]]);
  }
  for (const changed of [true, false]) {
    const two = [[1, OWN_OFF.refused], ["house", { changed }], [2, OWN_OFF.taken]];
    scenarios[`offAnswered/oneOfTwo/${changed}/${mode}`] = offAnswered([1, 2], two);
  }
  scenarios[`offAnswered/laterPlay/${mode}`] = offAnswered([1], [HOUSE_OFF, ["play"], [1, OWN_OFF.taken]]);
  const { refused, taken, nothing } = OWN_OFF;
  // Room3 is tapped while Room2's own "off" is still out, and refuses.
  scenarios[`offAnswered/otherTapped/${mode}`] = offAnswered([1], [HOUSE_OFF, ["tap", 2], [2, refused], [1, taken]]);
  // The same Room2 is tapped on again before its "off" is answered.
  scenarios[`offAnswered/onAgain/${mode}`] = offAnswered([1], [HOUSE_OFF, ["tap", 1], [1, taken]]);
  // Room3 is tapped, and the house itself refuses to go off.
  scenarios[`offAnswered/houseRefuses/${mode}`] = offAnswered([1], [["tap", 2], ["house", refused]]);
  // The power button once more, which finds nobody left in multiroom, while Room2's own "off" is out.
  for (const [name, order] of Object.entries({ refusedFirst: [[1, refused], ["house", { changed: false }]], refusedLast: [["house", { changed: false }], [1, refused]] })) {
    scenarios[`offAnswered/powerAgain/${name}/${mode}`] = offAnswered([1], [HOUSE_OFF, ["power"], ...order]);
  }
  // Room2 is tapped on again behind the first press, so the second one asks it once more: the first "off"
  // is answered with ``old`` and the second with ``own``.
  for (const [name, [old, own, changed]] of Object.entries({ oldRefused: [refused, taken, true], oldTaken: [taken, nothing, false], newRefused: [taken, refused, true] })) {
    const again = [HOUSE_OFF, ["tap", 1], ["power"], [1, old]];
    scenarios[`offAnswered/replaced/${name}/${mode}`] = offAnswered([1], [...again, [1, taken], [1, own], ["house", { changed }]]);
  }
  // Room2's own "off" is answered and no status has shown it yet when the power button is pressed again.
  scenarios[`offAnswered/powerAfterOwn/${mode}`] = offAnswered([1], [HOUSE_OFF, [1, taken], ["power"], ["house", { changed: false }]]);
  scenarios[`offAnswered/refusedBehindPlay/${mode}`] = offAnswered([1], [HOUSE_OFF, ["play"], [1, refused]]);
  // A play is still being asked when the power button or a pause ends it, and a speaker is tapped after
  // that: Room3 sleeps, so its tap ends a pause; Room1 is in multiroom and goes off.
  for (const [press, stop] of Object.entries({ power: "house", pause: "paused" })) {
    const begun = [["play"], [press]];
    const over = ["played", played("stopped", { number: "12", name: "Twelve" })];
    for (const [name, answer] of Object.entries(OWN_OFF)) {
      scenarios[`endedPlay/${press}/${name}/${mode}`] = inTurn([], [...begun, ["tap", 2], [stop, answer], over]);
      scenarios[`endedPlay/${press}/${name}/noTap/${mode}`] = inTurn([], [...begun, [stop, answer], over]);
    }
    scenarios[`endedPlay/${press}/playFirst/${mode}`] = inTurn([], [...begun, over, ["tap", 2], [stop, taken]]);
    scenarios[`endedPlay/${press}/playRefused/${mode}`] = inTurn([], [...begun, ["tap", 2], ["played", refused], [stop, taken]]);
    scenarios[`endedPlay/${press}/laterPlay/${mode}`] = inTurn([], [...begun, ["tap", 2], ["play", ["13", "Thirteen"]], [stop, taken], over]);
    scenarios[`endedPlay/${press}/tapRefused/${mode}`] = inTurn([], [...begun, ["tap", 2], [2, refused], [stop, taken], over]);
  }
  for (const press of ["power", "pause"]) scenarios[`endedPlay/${press}/refusedBefore/${mode}`] = inTurn([], [["play"], ["tap", 2], [2, refused], [press]]);
  scenarios[`pauseBesideTap/${mode}`] = inTurn([], [["pause"], ["tap", 0], ["paused", taken]]);
  // The house is going off already when Room2 is tapped on, and the power button is pressed again.
  scenarios[`offTwice/${mode}`] = async () => {
    await begin(roomsZone());
    house = () => ({ changed: true });
    for (const press of [PRESSES.power.press, PRESSES.speakerOn.press, PRESSES.power.press]) {
      passTime(1000);
      press();
      await settled();
    }
    return askedFor();
  };

  // ---- a pause that ends late ----

  // Room2 is switched on in a paused house. It takes its time to join, and the house's pause ends only
  // after that; ``ends`` is false for one that stays, ``comes`` for a speaker that never joins.
  const slowEnd = ({ comes = true, ends = true }) => async () => {
    const later = await begin({ ...roomsZone(), paused: true });
    house = () => ({ changed: true });
    const label = () => regions.app.byClass("now-label")[0].textContent;
    const seen = [];
    const report = async (room, paused) => {
      await read({ ...roomsZone({}, room), paused }, RADIO);
      seen.push(label());
    };
    await tapTile(1);
    seen.push(label());
    await report(AT_AUX, true);
    await later.pass(5000);
    seen.push(label());
    if (comes) await report(IN_ZONE, true);
    else await later.pass(20000);
    if (ends) await report(IN_ZONE, false);
    await later.pass(5000);
    return [...seen, label()];
  };
  scenarios[`slowEnd/ends/${mode}`] = slowEnd({});
  scenarios[`slowEnd/stays/${mode}`] = slowEnd({ ends: false });
  scenarios[`slowEnd/neverJoins/${mode}`] = slowEnd({ comes: false, ends: false });

  // ---- what a house volume press shows at the speakers ----

  // Room1 and Room2 in multiroom at 20 and 99, Room3 on its own at 30; the speakers screen's numbers.
  const cards = (one, two, three = 30) => ({ ...roomsZone({ volume: one }, { ...IN_ZONE, volume: two }, { ...OWN, volume: three }), volume: Math.floor((one + two + 1) / 2) });
  const cardLevels = () => regions.app.byClass("speaker-card").map((card) => card.byClass("volume-value")[0].textContent);
  const houseUp = async () => {
    regions.aside.byClass("volume-step")[1].click();
    await settled();
    return cardLevels();
  };
  const cardUp = async (index) => {
    regions.app.byClass("speaker-card")[index].byClass("volume-step")[1].click();
    await settled();
    return cardLevels();
  };
  const onCards = async (zone = cards(20, 99)) => {
    const later = await begin(zone);
    await open("#/speakers");
    return later;
  };
  scenarios[`houseStep/reported/${mode}`] = async () => {
    await onCards();
    const held = heldAnswers();
    const seen = [await houseUp(), await houseUp()];
    await held.next({});
    await held.next({});
    await read(cards(22, 100), RADIO);
    seen.push(cardLevels());
    await read(cards(24, 100), RADIO);
    seen.push(cardLevels());
    await read(cards(35, 100), RADIO);
    return [...seen, cardLevels()];
  };
  scenarios[`houseStep/refused/${mode}`] = async () => {
    await onCards();
    const held = heldAnswers();
    await houseUp();
    await held.refuse(0);
    return [cardLevels(), said()];
  };
  // Room1 moves, Room2 does not.
  scenarios[`houseStep/oneStays/${mode}`] = async () => {
    const later = await onCards(cards(20, 60));
    house = () => ({});
    await houseUp();
    await read(cards(22, 60), RADIO);
    for (const ms of [3000, 5000]) await later.pass(ms);
    return [cardLevels(), said()];
  };
  // Presses on the house and on Room1 alone in turn: each counts once.
  scenarios[`houseStep/mixed/${mode}`] = async () => {
    await onCards();
    house = () => ({});
    return [await cardUp(0), await houseUp(), await cardUp(0), await houseUp()];
  };
  // The house's +, then Room1's own, and nobody moves.
  scenarios[`houseStep/noneMove/${mode}`] = async () => {
    const later = await onCards(cards(20, 60));
    house = () => ({});
    await houseUp();
    await cardUp(0);
    for (const ms of [3000, 5000]) await later.pass(ms);
    return [cardLevels(), said()];
  };
  // Room1's bar is dragged to 24, which stays shown in both modes; then the house's +.
  scenarios[`houseStep/dragged/${mode}`] = async () => {
    await onCards();
    house = () => ({});
    const [slider] = regions.app.byClass("speaker-card")[0].byClass("volume-slider");
    slider.value = "24";
    slider.fire("input");
    slider.fire("change");
    await settled();
    return [cardLevels(), await houseUp()];
  };
  // Room1 was just switched off and Room3 just put into multiroom: neither takes the step now.
  scenarios[`houseStep/onTheWay/${mode}`] = async () => {
    await onCards();
    house = () => ({ changed: true });
    regions.app.byClass("speaker-card")[0].byClass("power-pill")[0].click();
    regions.app.byClass("speaker-card")[2].byClass("is-group")[0].click();
    await settled();
    return houseUp();
  };

  // One press of + with Room1 at 20, which does not move, while Room2 joins at ``level``.
  for (const [name, level] of Object.entries({ meanMoves: 40, meanAgrees: 24 })) {
    scenarios[`joiner/${name}/${mode}`] = async () => {
      const later = await begin(roomsZone());
      house = () => ({});
      regions.app.byClass("volume-step")[1].click();
      await settled();
      answers["/api/v1/status"] = statusOf({ ...roomsZone({}, { ...IN_ZONE, volume: level }), volume: (20 + level) / 2 }, RADIO);
      const notices = [];
      for (const ms of [600, 3000, 5000]) {
        await later.pass(ms);
        notices.push(said());
      }
      return { notices, level: houseLook().volume };
    };
  }

  // + with Room1 alone in multiroom, and once more when Room2 has joined: only Room2 moves, by one step.
  scenarios[`joiner/secondPress/${mode}`] = async () => {
    const later = await begin(roomsZone());
    house = () => ({});
    const both = (level) => ({ ...roomsZone({}, { ...IN_ZONE, volume: level }), volume: (20 + level) / 2 });
    const press = async () => {
      regions.app.byClass("volume-step")[1].click();
      await settled();
    };
    await press();
    await read(both(40), RADIO);
    await press();
    answers["/api/v1/status"] = statusOf(both(42), RADIO);
    for (const ms of [600, 3000, 5000]) await later.pass(ms);
    return { said: said(), level: houseLook().volume };
  };

  // ---- the look at the house once a press's time is up ----

  scenarios[`busyWhenDue/${mode}`] = async () => {
    const later = await begin(roomsZone());
    house = () => ({ changed: true });
    await tapTile(1);
    said();
    answers["/api/v1/status"] = new Refusal(503, "busy");
    await later.pass(20000);
    return [said(), regions.app.byClass("status-line")[0].textContent];
  };
  // Room3's time is up while the read for Room2's is still out, which tells of the moment before.
  for (const [name, room3] of Object.entries({ came: IN_ZONE, failed: {} })) {
    scenarios[`dueWhileLooking/${name}/${mode}`] = async () => {
      const later = await begin(roomsZone());
      house = () => ({ changed: true });
      await tapTile(1);
      await tapTile(2);
      said();
      const reads = heldReads();
      await later.passOne(20000);
      await later.passOne(20000);
      await reads.answer(0, statusOf(roomsZone({}, IN_ZONE), RADIO));
      const older = said();
      if (reads.begun() < 2) return { older, reads: reads.begun() };
      await reads.answer(1, statusOf(roomsZone({}, IN_ZONE, room3), RADIO));
      return { older, reads: reads.begun(), own: [roomLook(2).tile, said()] };
    };
  }

  // ---- what an answer said of the house stands through the next play ----

  // The house is off on 11. Play 12 switches it on; then 13, before any status, comes to ``second``.
  const playAfterPlay = (second, { between = () => {}, step = false } = {}) => async () => {
    await begin({ ...roomsZone(), house_on: false }, { number: "11", name: "Eleven" });
    const held = heldAnswers();
    const look = () => [houseLook().main[0], roomLook(0).house[0]];
    play("12", "Twelve");
    await settled();
    await held.at(0, played("playing", { number: "12", name: "Twelve", switched_on: true }));
    const seen = [look()];
    play("13", "Thirteen");
    await settled();
    await between();
    if (step) {
      regions.app.byClass("step")[1].click();
      await settled();
      await held.at(2, played("nobody", { number: "12", name: null }));
    } else await held.at(1, second);
    return [...seen, look()];
  };
  scenarios[`playAfterPlay/noAudio/${mode}`] = playAfterPlay(played("no_audio", { number: "13", name: "Thirteen" }));
  scenarios[`playAfterPlay/refused/${mode}`] = playAfterPlay(new Refusal(503, "busy"));
  scenarios[`playAfterPlay/step/${mode}`] = playAfterPlay(null, { step: true });
  scenarios[`playAfterPlay/playing/${mode}`] = playAfterPlay(played("playing", { number: "13", name: "Thirteen" }));
  scenarios[`playAfterPlay/waiting/${mode}`] = playAfterPlay(played("waiting", { number: "13", name: "Thirteen", waiting_for: "no_speaker" }));
  scenarios[`playAfterPlay/numberWaiting/${mode}`] = async () => {
    await playAfterPlay(played("waiting", { number: "13", name: "Thirteen", waiting_for: "no_speaker" }))();
    return lastStatus().asking ?? null;
  };
  scenarios[`playAfterPlay/switchedOff/${mode}`] = playAfterPlay(played("switched_off", { number: "13", name: "Thirteen" }));
  // The house has reported 12 and somebody's 14 by the time 13 is answered: neither is asked for any more.
  scenarios[`playAfterPlay/reported/${mode}`] = async () => {
    const between = () => read(roomsZone(), { number: "14", name: "Fourteen" });
    await playAfterPlay(played("no_audio", { number: "13", name: "Thirteen" }), { between })();
    return houseLook().label;
  };
  // The house has reported 12 and gone back to 11 by the time 13 is answered.
  scenarios[`playAfterPlay/shownAndLeft/${mode}`] = async () => {
    const eleven = { number: "11", name: "Eleven" };
    const later = await begin(roomsZone(), eleven);
    const held = heldAnswers();
    play("12", "Twelve");
    await held.next(played("playing", { number: "12", name: "Twelve" }));
    play("13", "Thirteen");
    await settled();
    await read(roomsZone(), { number: "12", name: "Twelve" });
    await read(roomsZone(), eleven);
    await held.next(played("overtaken", { number: "13", name: null }));
    said();
    await later.pass(5000);
    return said();
  };
  // The house is off on 11 and 13 is tapped before 12, which switches it on, is answered. ``given`` are
  // the answers in turn, 0 for 12's and 1 for 13's; gives the look after each.
  const playOverPlay = (...given) => async () => {
    await begin({ ...roomsZone(), house_on: false }, { number: "11", name: "Eleven" });
    const held = heldAnswers();
    play("12", "Twelve");
    await settled();
    play("13", "Thirteen");
    await settled();
    const seen = [];
    for (const [index, answer] of given) {
      await held.at(index, answer);
      seen.push([houseLook().main[0], roomLook(0).house[0], lastStatus().asking ?? null]);
    }
    return seen;
  };
  const TWELVE_ON = [0, played("playing", { number: "12", name: "Twelve", switched_on: true })];
  const THIRTEEN = [1, played("playing", { number: "13", name: "Thirteen" })];
  scenarios[`playOverPlay/inTurn/${mode}`] = playOverPlay(TWELVE_ON, THIRTEEN);
  scenarios[`playOverPlay/lastFirst/${mode}`] = playOverPlay(THIRTEEN, TWELVE_ON);
  scenarios[`playOverPlay/noAudio/${mode}`] = playOverPlay(TWELVE_ON, [1, played("no_audio", { number: "13", name: "Thirteen" })]);
}

// Scenarios that start the language themselves.
const ownStart = new Set([
  ...Object.keys(scenarios).filter((name) => name.includes("/")),
  ...["language", "playHit", "playTexts", "playTwo", "playEverywhere", "power", "stop", "steps", "volume"],
  ...["held", "columnLanguage", "afterPause", "pauseThenPlay", "agreed", "whileAsking", "unanswered"],
  ...["playUnknown", "paused", "lastWordHolds", "halfAnAnswer", "heartHeld", "starSaved", "starOvertaken", "starInARow", "speakersHeld", "nowLabel"],
  ...["pressShown", "pressSpins", "pressUndone", "pressTwice", "pressStaleRead", "pressAllOff", "pressAllOffSpins"],
  ...["volumeAtOnce", "volumeSpins", "playAtOnce", "playSpins", "pauseRefused", "playNobody", "stepShown"],
  ...["heartAtOnce", "heartSpins", "pressModes", "slideSpins"],
  "speakerControls",
  "speakerPower",
  "speakerTiles",
  "volumeSlide",
  "doublePress",
  ...["settingsEntry", "settingsOverview", "settingsSteppers", "settingsUnread", "settingsReset", "settingsConsole", "settingsPlanned", "settingsLayouts", "settingsLate"],
]);

if (!ownStart.has(scenario)) await startI18n(["en"]);
route("search", renderSearch);
route("browse", renderBrowse);
const shown = await scenarios[scenario]();
process.stdout.write(`${JSON.stringify(shown)}\n`);
process.exit(0);
