// The paper: page image, marker highlights over each value, and the red-pencil ring on flagged ones.
import { h, svg } from "./dom.js";

const paper = document.getElementById("paper");
const scroller = document.getElementById("scroller");
const calm = matchMedia("(prefers-reduced-motion: reduce)");

let page = null;
let zoom = 1;
let marks = new Map();
let rings = null;
let on = null;

const pct = (n) => `${n * 100}%`;

export function place(el, b, padX = 0.004, padY = 0.002) {
  el.style.left = pct(b[0] - padX);
  el.style.top = pct(b[1] - padY);
  el.style.width = pct(b[2] + padX * 2);
  el.style.height = pct(b[3] + padY * 2);
}

/** `values`: [{key, label, box}]. */
export function draw(p, title, values, { pick, hover }) {
  const fresh = page !== p;
  page = p;
  on = null;
  marks = new Map();
  if (fresh) {
    const img = h("img", { src: p.image, width: p.width, height: p.height, fetchPriority: "high",
      alt: `Page ${p.number} of the invoice from ${title}` });
    img.addEventListener("error", () => {
      img.replaceWith(h("p", { class: "noimg", text: "The invoice image did not load. Reload the page to try again." }));
    });
    paper.replaceChildren(img);
    paper.style.aspectRatio = `${p.width} / ${p.height}`;
    setZoom(1);
    scroller.scrollTo(0, 0);
  } else {
    paper.querySelectorAll(".mark, svg").forEach((n) => n.remove());
  }
  // Small boxes go last, so that a value inside a larger one can still be clicked.
  const boxed = values.filter((v) => v.box).sort((a, b) => b.box[2] * b.box[3] - a.box[2] * a.box[3]);
  for (const v of boxed) {
    const el = h("button", { type: "button", class: "mark", tabIndex: -1, "aria-label": `Edit ${v.label}` });
    place(el, v.box);
    el.addEventListener("click", () => {
      // Two values can be printed in one place; a second click moves on to the other.
      const same = boxed.filter((o) => String(o.box) === String(v.box));
      const i = same.findIndex((o) => o.key === on);
      pick(same[(i + 1) % same.length].key);
    });
    el.addEventListener("pointerenter", (e) => e.pointerType === "mouse" && hover(v.key));
    el.addEventListener("pointerleave", (e) => e.pointerType === "mouse" && hover(null));
    marks.set(v.key, { el, box: v.box });
    paper.append(el);
  }
  rings = svg("svg", { viewBox: `0 0 ${p.width} ${p.height}`, class: "rings", "aria-hidden": "true" });
  paper.append(rings);
}

export function setEdited(key, edited) {
  marks.get(key)?.el.classList.toggle("edited", edited);
}

/** Rings the given values. A ring already drawn stays still. */
export function ring(keys) {
  if (!rings) return;
  const want = new Set(keys.filter((k) => marks.has(k)));
  for (const g of [...rings.children]) {
    if (want.has(g.dataset.key)) want.delete(g.dataset.key);
    else g.remove();
  }
  for (const key of want) {
    const [x, y, w, ht] = marks.get(key).box;
    const cx = (x + w / 2) * page.width, cy = (y + ht / 2) * page.height;
    const rx = (w * page.width) / 2 + 11, ry = (ht * page.height) / 2 + 4;
    // A quick pencil loop: it overshoots where it began and does not quite close.
    const d = `M ${cx - rx * 0.62} ${cy - ry * 0.95}
      C ${cx + rx * 0.35} ${cy - ry * 1.45}, ${cx + rx * 1.12} ${cy - ry * 0.75}, ${cx + rx} ${cy + ry * 0.1}
      C ${cx + rx * 0.9} ${cy + ry * 1.15}, ${cx - rx * 0.4} ${cy + ry * 1.3}, ${cx - rx * 0.86} ${cy + ry * 0.62}
      C ${cx - rx * 1.25} ${cy - ry * 0.05}, ${cx - rx * 0.75} ${cy - ry * 1.05}, ${cx + rx * 0.05} ${cy - ry * 1.3}`;
    const g = svg("g", {});
    g.dataset.key = key;
    g.append(svg("path", { d, pathLength: 1 }));
    rings.append(g);
  }
}

export function light(key, reveal) {
  if (on !== key) {
    marks.get(on)?.el.classList.remove("on");
    on = key;
    marks.get(on)?.el.classList.add("on");
  }
  const m = marks.get(key);
  if (!m || !reveal) return;
  const [x, y, w, ht] = m.box;
  const W = paper.offsetWidth, H = paper.offsetHeight;
  const vw = scroller.clientWidth, vh = scroller.clientHeight;
  const left = paper.offsetLeft + x * W, top = paper.offsetTop + y * H;
  const seen = left >= scroller.scrollLeft && left + w * W <= scroller.scrollLeft + vw &&
    top >= scroller.scrollTop + 8 && top + ht * H <= scroller.scrollTop + vh - 8;
  if (!seen) {
    scroller.scrollTo({ left: left + (w * W - vw) / 2, top: top + (ht * H - vh) / 2,
      behavior: calm.matches ? "auto" : "smooth" });
  }
}

const STEPS = [1, 1.4, 1.9, 2.5];
export function setZoom(z) {
  const cx = (scroller.scrollLeft + scroller.clientWidth / 2) / (scroller.scrollWidth || 1);
  const cy = (scroller.scrollTop + scroller.clientHeight / 2) / (scroller.scrollHeight || 1);
  zoom = z;
  paper.style.width = pct(zoom);
  scroller.scrollLeft = cx * scroller.scrollWidth - scroller.clientWidth / 2;
  scroller.scrollTop = cy * scroller.scrollHeight - scroller.clientHeight / 2;
  document.getElementById("zoom-out").disabled = zoom === STEPS[0];
  document.getElementById("zoom-in").disabled = zoom === STEPS.at(-1);
}
document.getElementById("zoom-in").addEventListener("click", () => setZoom(STEPS[STEPS.indexOf(zoom) + 1] ?? zoom));
document.getElementById("zoom-out").addEventListener("click", () => setZoom(STEPS[STEPS.indexOf(zoom) - 1] ?? zoom));

/** A close-up of where the value is printed. */
export function closeUp(p, box, W, H) {
  const [x, y, w, ht] = box;
  const scale = Math.min((H * 0.46) / (ht * p.height), (W * 0.84) / (w * p.width), 2.4);
  const iw = p.width * scale, ih = p.height * scale;
  const left = Math.min(0, Math.max(W - iw, W / 2 - (x + w / 2) * iw));
  const top = Math.min(0, Math.max(H - ih, H / 2 - (y + ht / 2) * ih));
  const sheet = h("div", { class: "crop-sheet" });
  Object.assign(sheet.style, { width: `${iw}px`, height: `${ih}px`, transform: `translate(${left}px, ${top}px)` });
  const m = h("span", { class: "crop-mark" });
  place(m, box, 0.003, 0.001);
  sheet.append(h("img", { src: p.image, alt: "", width: Math.round(iw), height: Math.round(ih) }), m);
  return h("div", { class: "crop" }, sheet);
}
