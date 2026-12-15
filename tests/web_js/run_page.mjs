// Runs one scenario of the page's real scripts under node and prints what the page showed, as JSON.
//   node run_page.mjs <static dir> <answers.json> <scenario>
// <static dir> is a copy of the page's static files beside a package.json saying "type": "module";
// <answers.json> maps an API path (without its query) to the body the house answers it with.
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

import { installDom, settle } from "./fake_dom.mjs";

const [staticDir, answersPath, scenario] = process.argv.slice(2);
const answers = JSON.parse(await readFile(answersPath, "utf-8"));

const regions = installDom(async (path) => {
  if (path.startsWith("/static/")) return JSON.parse(await readFile(join(staticDir, path.slice("/static/".length)), "utf-8"));
  return answers[path.split("?")[0]];
});

const page = (name) => import(pathToFileURL(join(staticDir, "js", name)).href);
const { startI18n, language } = await page("i18n.js");
const { langChip } = await page("chrome.js");
const { route, show } = await page("router.js");
const { renderSearch } = await page("views/search.js");
const { renderBrowse } = await page("views/browse.js");
const { nowCard, zonePlays } = await page("views/main.js");

async function open(hash) {
  location.hash = hash;
  show();
  for (let turn = 0; turn < 5; turn += 1) await settle();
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
const ownStart = new Set(["language"]);

if (!ownStart.has(scenario)) await startI18n(["en"]);
route("search", renderSearch);
route("browse", renderBrowse);
const shown = await scenarios[scenario]();
process.stdout.write(`${JSON.stringify(shown)}\n`);
process.exit(0);
