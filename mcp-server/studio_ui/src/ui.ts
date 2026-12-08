import { renderMarkdown } from "./markdown";

const svgNS = "http://www.w3.org/2000/svg";

export function el<K extends keyof HTMLElementTagNameMap>(
  tag: K, text?: string, className?: string,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

export function svg<K extends keyof SVGElementTagNameMap>(
  tag: K, attributes: Record<string, string | number> = {},
): SVGElementTagNameMap[K] {
  const node = document.createElementNS(svgNS, tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, String(value));
  return node;
}

export function btn(label: string, handler: () => void, variant = "btn", disabled = false) {
  const button = el("button", label, variant);
  button.type = "button";
  button.disabled = disabled;
  button.addEventListener("click", handler);
  return button;
}

export function pill(text: string, toneClass = "pill-neutral") {
  return el("span", text, toneClass === "pill-neutral" ? "pill pill-neutral" : "pill " + toneClass);
}

export function panel(title: string, subtitle?: string) {
  const section = el("section", undefined, "panel");
  const head = el("div", undefined, "panel-head");
  const left = el("div", undefined, "panel-head-left");
  left.append(el("h2", title, "panel-title"));
  if (subtitle) left.append(el("span", subtitle, "panel-sub"));
  head.append(left);
  section.append(head);
  return { section, head };
}

export function kvBlock(label: string, value?: string | null, markdown = true) {
  if (!value) return undefined;
  const wrap = el("div", undefined, "kv-block");
  const body = el("div", undefined, "kv-value md-rich");
  if (markdown) body.append(renderMarkdown(value, { preserveBreaks: true }));
  else body.textContent = value;
  wrap.append(el("span", label, "kv-label"), body);
  return wrap;
}

export function pct(value: number) {
  return Math.round(value * 100) + "%";
}

export function signed(value: number) {
  return (value > 0 ? "+" : "") + value.toFixed(2);
}

export function dateLabel(value: string) {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return value;
  return date.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

export function truncateVisual(text: string, maxUnits: number) {
  let units = 0;
  let out = "";
  for (const ch of Array.from(text)) {
    const w = ch.charCodeAt(0) > 255 ? 1.8 : 1;
    if (units + w > maxUnits) return out + "…";
    units += w;
    out += ch;
  }
  return out;
}

export function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}
