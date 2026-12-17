// One catalog per language; English underneath every other, so a missing key shows English.
import { fetchWithin } from "./fetch.js";

const STORE_KEY = "zonemaster.language";
const CATALOG_WAIT_MS = 7000;
let english = {};
let chosen = {};
let languages = ["en"];
let current = "en";

async function load(code) {
  return fetchWithin(CATALOG_WAIT_MS, `/static/i18n/${encodeURIComponent(code)}.json`, { cache: "no-cache" }, (answer) => {
    if (!answer.ok) throw new Error(`no catalog ${code}`);
    return answer.json();
  });
}

export function pickLanguage(offered, wanted) {
  for (const tag of wanted) {
    const primary = String(tag).toLowerCase().split("-")[0];
    if (offered.includes(primary)) return primary;
  }
  return "en";
}

export async function startI18n(offered) {
  languages = offered.length ? offered : ["en"];
  english = await load("en");
  const saved = stored();
  const wanted = saved ? [saved] : navigator.languages || [navigator.language || "en"];
  await show(pickLanguage(languages, wanted));
}

// The person's own choice (the language chip): shown, and kept for the next visit.
export async function use(code) {
  await show(code);
  try {
    localStorage.setItem(STORE_KEY, current);
  } catch {
    // a browser that keeps no storage (private mode, storage off) starts in its own language next time
  }
}

// Shown only. A language the page picked by itself is never kept: English shown while the house
// could not say which languages it offers would otherwise replace the person's choice for good.
async function show(code) {
  current = languages.includes(code) ? code : "en";
  chosen = current === "en" ? english : await load(current).catch(() => english);
  document.documentElement.lang = current;
  document.documentElement.dir = t("meta.dir") === "rtl" ? "rtl" : "ltr";
}

function stored() {
  try {
    return localStorage.getItem(STORE_KEY);
  } catch {
    return null;
  }
}

export function nextLanguage() {
  return languages[(languages.indexOf(current) + 1) % languages.length];
}

export function language() {
  return current;
}

export function t(key, values = {}) {
  const text = chosen[key] ?? english[key] ?? key;
  return text.replace(/\{([a-z_]+)\}/g, (whole, name) => (name in values ? String(values[name]) : whole));
}

export function countryName(code) {
  try {
    return new Intl.DisplayNames([current], { type: "region" }).of(code) || code;
  } catch {
    return code;
  }
}

// A counted text: the catalog holds "<key>.one", ".few", ".many" and ".other", and the language's
// own plural rule picks one, so English "1 channel" and the three Russian forms all come out right.
export function plural(key, count) {
  let form = "other";
  try {
    form = new Intl.PluralRules(current).select(count);
  } catch {
    form = "other";
  }
  const name = `${key}.${form}`;
  return t((chosen[name] ?? english[name]) === undefined ? `${key}.other` : name, { count });
}

const UNITS = [
  ["day", 86400],
  ["hour", 3600],
  ["minute", 60],
];

// "3 hours ago", from an age in seconds the server measured, so the browser's clock plays no part.
export function ago(seconds) {
  const [unit, size] = UNITS.find(([, step]) => seconds >= step) || ["second", 1];
  try {
    return new Intl.RelativeTimeFormat(current, { numeric: "auto" }).format(-Math.floor(seconds / size), unit);
  } catch {
    return `${seconds} s`;
  }
}
