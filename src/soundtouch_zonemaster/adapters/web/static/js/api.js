// The page's only way to the house: same origin, JSON, a closed set of error codes. No request
// waits for ever: one the house does not answer in time fails as "unavailable".
import { fetchWithin } from "./fetch.js";

export class ApiError extends Error {
  constructor(code, status) {
    super(code);
    this.code = code;
    this.status = status;
  }
}

// The service gives up on its own reads and writes after 5 s (PAGE_READ_BOUND_S) and says so; the
// page waits a little longer, so that it hears it.
const READ_WAIT_MS = 7000;
const ON_THE_WAY_MS = 2000; // what a request and its answer may take beyond the house's own bound

async function call(method, path, { signal, body: sent, waitMs = READ_WAIT_MS } = {}) {
  const headers = { Accept: "application/json" };
  if (sent !== undefined) headers["Content-Type"] = "application/json";
  const body = sent === undefined ? undefined : JSON.stringify(sent);
  let answer;
  try {
    answer = await fetchWithin(waitMs, path, { method, headers, cache: "no-store", signal, body }, read);
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiError("unavailable", 0);
  }
  const { ok, status, said } = answer;
  if (!ok) throw new ApiError(said && typeof said.error === "string" ? said.error : "unavailable", status);
  return said;
}

async function read(answer) {
  const said = answer.status === 204 ? null : await answer.json().catch(() => null);
  return { ok: answer.ok, status: answer.status, said };
}

// A play or a step may take as long as the house asks stations, which its settings decide: ``boundS``
// is the status's ``play_bound_s``.
const dial = (path, body, boundS) => call("POST", path, { body, waitMs: boundS * 1000 + ON_THE_WAY_MS });

const enc = encodeURIComponent;
const SEARCH_RETRY_MS = 300;
let searching = null;

// Only the newest search answers. Starting one aborts the one before it, and an answer that comes
// back for a query already replaced is dropped: search() then resolves to null, which the search
// view ignores. The server runs one search at a time and answers an overlapping one 429, so a
// 429 is asked once more after 300 ms before it reaches the view as error.busy.
async function search(q) {
  searching?.abort();
  const mine = new AbortController();
  searching = mine;
  const path = `/api/v1/search?q=${enc(q)}`;
  try {
    let body;
    try {
      body = await call("GET", path, { signal: mine.signal });
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 429) throw error;
      await new Promise((resolve) => setTimeout(resolve, SEARCH_RETRY_MS));
      if (mine.signal.aborted) return null;
      body = await call("GET", path, { signal: mine.signal });
    }
    return mine.signal.aborted ? null : body;
  } catch (error) {
    if (mine.signal.aborted) return null;
    throw error;
  }
}

export const api = {
  status: () => call("GET", "/api/v1/status"),
  shelves: () => call("GET", "/api/v1/shelves"),
  shelf: (kind, key, only, after) =>
    call("GET", `/api/v1/shelves/${enc(kind)}/${enc(key)}?only=${enc(only || "")}&after=${enc(after || 0)}`),
  search,
  channels: () => call("GET", "/api/v1/channels"),
  favourites: () => call("GET", "/api/v1/favourites"),
  play: (number, boundS) => dial("/api/v1/play", { number }, boundS),
  step: (steps, boundS) => dial("/api/v1/step", { steps }, boundS),
  pause: () => call("POST", "/api/v1/pause", { body: {} }),
  allOff: () => call("POST", "/api/v1/off", { body: {} }),
  volume: (step) => call("POST", "/api/v1/volume", { body: { step } }),
  speakerPower: (id, on) => call("POST", `/api/v1/speakers/${enc(id)}/power`, { body: { on } }),
  speakerMode: (id, mode) => call("POST", `/api/v1/speakers/${enc(id)}/mode`, { body: { mode } }),
  speakerVolume: (id, step) => call("POST", `/api/v1/speakers/${enc(id)}/volume`, { body: { step } }),
  settings: () => call("GET", "/api/v1/settings"),
  setSetting: (name, value) => call("PUT", `/api/v1/settings/${enc(name)}`, { body: { value } }),
  resetSetting: (name) => call("DELETE", `/api/v1/settings/${enc(name)}`),
  star: (station, kind, key) => call("PUT", `/api/v1/favourites/${enc(station)}/${enc(kind)}/${enc(key)}`),
  unstar: (station, kind, key) => call("DELETE", `/api/v1/favourites/${enc(station)}/${enc(kind)}/${enc(key)}`),
};
