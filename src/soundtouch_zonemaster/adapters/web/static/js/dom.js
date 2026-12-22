// Build elements from data; text goes in as text, never as markup.
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) {
    if (value === false || value === null || value === undefined) continue;
    if (name === "class") node.className = value;
    else if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value === true ? "" : String(value));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

export function replace(target, ...children) {
  target.replaceChildren(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
}

// Append children that may be absent (null, undefined, false): the DOM's own append would write
// "null" into the page for them.
export function add(target, ...children) {
  target.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
}

/** ``node`` says whether it is busy; the stylesheet turns its spinner by the same attribute. */
export const paintBusy = (node, on) => node.setAttribute("aria-busy", on ? "true" : "false");
