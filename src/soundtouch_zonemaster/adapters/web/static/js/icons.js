// The page's icons are inline SVG in index.html's <template id="icons">: the HTML parser gives them
// their namespace, so no script names one, and a clone is a node, never markup built from text.
import { el } from "./dom.js";

export function icon(name) {
  const source = document.getElementById("icons")?.content.querySelector(`[data-icon="${name}"]`);
  if (!source) return el("span", { class: "icon-missing" });
  const node = source.cloneNode(true);
  node.removeAttribute("data-icon");
  node.classList.add("icon", `icon-${name}`);
  return node;
}
