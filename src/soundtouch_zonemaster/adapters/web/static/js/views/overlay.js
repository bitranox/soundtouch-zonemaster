// Every button whose feature is not built yet looks and reacts like a real one and shows the
// "Not integrated yet" notice (D10): speaker power, volume and grouping, play, prev, next, stop,
// Phone and Books. It is always a <button>, so it is reachable by keyboard like the rest.
import { el } from "../dom.js";
import { notIntegrated } from "../toast.js";

export function soon(attrs = {}, ...children) {
  return el("button", { type: "button", ...attrs, onclick: notIntegrated }, ...children);
}
