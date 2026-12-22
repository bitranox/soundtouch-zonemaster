// The smallest document the page's own scripts run against under node: elements and text nodes
// with parents, attributes, listeners and textContent, the page's fixed regions (#app, #tabs,
// #rail, #aside, #toast), and the browser globals the scripts touch. It is no browser: it holds only
// what the scripts the tests import actually call, so a script that starts using more fails loudly here.

let focused = null; // the element that has the keyboard, null for the body
let clock = 1000; // what a press is stamped with, in ms; it moves only by passTime()

/** Lets ``ms`` go by between two presses, without waiting for them. */
export function passTime(ms) {
  clock += ms;
}

export class FakeNode {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.childNodes = [];
    this.parentNode = null;
    this.attributes = new Map();
    this.className = "";
    this.dataset = {};
    this.properties = new Map();
    this.style = { setProperty: (name, value) => this.properties.set(name, value) };
    this.listeners = new Map();
  }

  get isConnected() {
    let node = this;
    while (node.parentNode) node = node.parentNode;
    return node === document.documentElement;
  }

  get classList() {
    const names = () => this.className.split(" ").filter(Boolean);
    return {
      add: (...more) => {
        this.className = [...new Set([...names(), ...more])].join(" ");
      },
      contains: (name) => names().includes(name),
      toggle: (name, on) => {
        const kept = names().filter((one) => one !== name);
        this.className = (on ? [...kept, name] : kept).join(" ");
      },
    };
  }

  contains(other) {
    for (let node = other; node; node = node.parentNode) if (node === this) return true;
    return false;
  }

  append(...children) {
    for (const child of children) {
      const node = child instanceof FakeNode ? child : new FakeText(String(child));
      node.remove();
      node.parentNode = this;
      this.childNodes.push(node);
    }
  }

  replaceChildren(...children) {
    for (const old of this.childNodes) {
      old.loseFocus();
      old.parentNode = null;
    }
    this.childNodes = [];
    this.append(...children);
  }

  remove() {
    if (!this.parentNode) return;
    this.loseFocus();
    const siblings = this.parentNode.childNodes;
    siblings.splice(siblings.indexOf(this), 1);
    this.parentNode = null;
  }

  setAttribute(name, value) {
    this.attributes.set(name, String(value));
  }

  getAttribute(name) {
    return this.attributes.get(name) ?? null;
  }

  removeAttribute(name) {
    this.attributes.delete(name);
  }

  // A listener added with ``{ capture: true }`` hears a click on its way down, before the element
  // clicked and its parents hear it on the way up.
  addEventListener(type, listener, options = {}) {
    const key = options.capture ? `capture:${type}` : type;
    this.listeners.set(key, [...(this.listeners.get(key) ?? []), listener]);
  }

  // Any other event a script listens for (pointerdown, touchstart, contextmenu), stamped like a click
  // and carrying ``more`` (clientX, touches); it goes up through the element's parents, as a
  // browser's does. Answers whether a listener prevented its default.
  fire(type, more = {}) {
    let prevented = false;
    const event = { target: this, timeStamp: clock, preventDefault: () => (prevented = true), ...more };
    for (let node = this; node; node = node.parentNode) for (const listener of node.listeners.get(type) ?? []) listener(event);
    return prevented;
  }

  // A disabled button gets no click, as in a browser. A browser counts the taps of one place in
  // ``detail``; Enter or the space bar on a button is a click as well, one with ``detail`` 0. The
  // click comes down through the element's parents to their capturing listeners, then goes up
  // through them, as a browser's does; a listener that stops it ends it there.
  click(detail = 1) {
    if (this.getAttribute("disabled") !== null) return;
    let stopped = false;
    const event = { target: this, timeStamp: clock, detail, preventDefault: () => {}, stopPropagation: () => (stopped = true) };
    const path = [];
    for (let node = this; node; node = node.parentNode) path.push(node);
    for (const node of [...path].reverse()) {
      for (const listener of node.listeners.get("capture:click") ?? []) listener(event);
      if (stopped) return;
    }
    for (const node of path) {
      for (const listener of node.listeners.get("click") ?? []) listener(event);
      if (stopped) return;
    }
  }

  // A browser takes the keyboard away from a button it disables, and gives it no press.
  get disabled() {
    return this.attributes.has("disabled");
  }

  set disabled(on) {
    if (!on) return this.removeAttribute("disabled");
    this.setAttribute("disabled", "");
    this.loseFocus();
  }

  // A form field's value starts as its "value" attribute, as a browser's does.
  get value() {
    return this.typed ?? this.getAttribute("value") ?? "";
  }

  set value(text) {
    this.typed = String(text);
  }

  focus() {
    if (this.isConnected) focused = this;
  }

  // What a browser does to an element taken out of the page, put back or not: the focus goes to the body.
  loseFocus() {
    if (focused && this.contains(focused)) focused = null;
  }

  cloneNode() {
    const copy = new FakeNode(this.tagName);
    copy.className = this.className;
    return copy;
  }

  setSelectionRange() {}

  setPointerCapture() {}

  // Where the element is drawn; a scenario that needs it sets ``box`` ({left, right, width}), and an
  // element nobody placed has no size, the way a browser answers for one that is not shown.
  getBoundingClientRect() {
    return { left: 0, right: 0, top: 0, bottom: 0, width: 0, height: 0, ...this.box };
  }

  get textContent() {
    return this.childNodes.map((child) => child.textContent).join("");
  }

  set textContent(text) {
    this.replaceChildren();
    if (text !== "") this.append(String(text));
  }

  // Every element at or below this one whose class list holds ``name``, in document order.
  byClass(name) {
    const found = this.classList.contains(name) ? [this] : [];
    for (const child of this.childNodes) found.push(...child.byClass(name));
    return found;
  }
}

export class FakeText extends FakeNode {
  constructor(text) {
    super("#text");
    this.data = text;
  }

  get textContent() {
    return this.data;
  }

  set textContent(text) {
    this.data = String(text);
  }

  byClass() {
    return [];
  }
}

function region(id) {
  const node = new FakeNode("div");
  node.setAttribute("id", id);
  return node;
}

// An answer that refuses: what ``answer`` returns for a request the house turns down.
export class Refusal {
  constructor(status, code) {
    this.status = status;
    this.code = code;
  }
}

// ``answer``, or the refusal a browser's fetch gives once ``signal`` aborts before it arrived.
function unlessAborted(answer, signal) {
  if (!signal) return answer;
  return new Promise((resolve, reject) => {
    const abort = () => reject(new DOMException("aborted", "AbortError"));
    if (signal.aborted) abort();
    signal.addEventListener("abort", abort);
    Promise.resolve(answer).then(resolve, reject);
  });
}

// Installs the document and the browser globals; ``fetch`` answers from ``answer(path, options)``.
export function installDom(answer) {
  const root = new FakeNode("html");
  const body = new FakeNode("body");
  root.append(body);
  const regions = Object.fromEntries(["app", "tabs", "rail", "aside", "toast"].map((id) => [id, region(id)]));
  body.append(...Object.values(regions));
  const events = new FakeNode("#document-events");
  globalThis.Node = FakeNode;
  // The icons' template, holding every name: what is drawn is a question to index.html, not to a script.
  const icons = { content: { querySelector: () => new FakeNode("svg") } };
  globalThis.document = {
    get activeElement() {
      return focused ?? body;
    },
    documentElement: root,
    body,
    visibilityState: "visible",
    createElement: (tag) => new FakeNode(tag),
    createTextNode: (text) => new FakeText(text),
    getElementById: (id) => (id === "icons" ? icons : regions[id]),
    addEventListener: (type, listener) => events.addEventListener(type, listener),
    dispatchEvent: (event) => {
      for (const listener of events.listeners.get(event.type) ?? []) listener(event);
      return true;
    },
  };
  globalThis.window = globalThis;
  globalThis.innerWidth = 390; // a phone's
  // The bar is shown unless a scenario hides it the way the tablet's stylesheet does.
  globalThis.getComputedStyle = (node) => ({ display: node.style.display ?? "block" });
  globalThis.scrollTo = () => {};
  globalThis.addEventListener = () => {};
  globalThis.requestAnimationFrame = (frame) => setTimeout(frame, 0);
  globalThis.history = { replaceState: () => {} };
  globalThis.location = { hash: "" };
  const kept = new Map();
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: { getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => kept.set(key, String(value)) },
  });
  globalThis.fetch = async (path, options = {}) => {
    const body = await unlessAborted(answer(path, options), options.signal);
    if (body === undefined) return { ok: false, status: 404, json: async () => ({ error: "not_found" }) };
    if (body instanceof Refusal) return { ok: false, status: body.status, json: async () => ({ error: body.code }) };
    return { ok: true, status: 200, json: async () => body };
  };
  return regions;
}

// Lets the queued frames and timers of the step just taken run before the next one looks.
export function settle() {
  return new Promise((resolve) => setTimeout(resolve, 0));
}
