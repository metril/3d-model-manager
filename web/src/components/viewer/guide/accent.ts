/** The theme's accent as an sRGB colour three.js can read (the CSS value is
 * oklch), taken from the document that hosts `element`. */
export function accentColor(element: Element, fallback: string): string {
  const doc = element.ownerDocument;
  const probe = doc.createElement("span");
  probe.style.color = "var(--primary)";
  doc.body.appendChild(probe);
  const css = doc.defaultView?.getComputedStyle(probe).color;
  probe.remove();
  const context = doc.createElement("canvas").getContext("2d", { willReadFrequently: true });
  if (!context || !css || css.includes("var(")) return fallback;
  context.fillStyle = fallback;
  context.fillStyle = css;
  context.fillRect(0, 0, 1, 1);
  const [r, g, b] = context.getImageData(0, 0, 1, 1).data;
  return `#${[r, g, b].map((n) => n.toString(16).padStart(2, "0")).join("")}`;
}
