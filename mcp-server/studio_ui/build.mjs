import { mkdir, readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { build, transform } from "esbuild";

const directory = new URL("./", import.meta.url);
const entryPoint = fileURLToPath(new URL("src/main.ts", directory));
const assets = new URL("../src/learning_core/assets/", directory);
const katexDist = new URL("node_modules/katex/dist/", directory);

async function buildInlineKatexCss() {
  const raw = await readFile(new URL("katex.min.css", katexDist), "utf8");
  const fontCache = new Map();
  // Keep only woff2 fonts (100% supported in Chromium/Electron) and inline as base64 data URIs
  const fontFaceSrcRe = /src:url\(fonts\/([^)]+\.woff2)\)\s*format\("woff2"\)(?:,url\([^)]+\)\s*format\("[^"]+"\))*/g;
  const matches = Array.from(raw.matchAll(fontFaceSrcRe));
  if (!matches.length) {
    throw new Error("Failed to locate KaTeX @font-face woff2 sources in katex.min.css");
  }
  await Promise.all(
    matches.map(async (m) => {
      const fileName = m[1];
      if (fontCache.has(fileName)) return;
      const bytes = await readFile(new URL("fonts/" + fileName, katexDist));
      fontCache.set(fileName, bytes.toString("base64"));
    }),
  );
  const inlined = raw.replace(fontFaceSrcRe, (_full, fileName) => {
    const b64 = fontCache.get(fileName);
    return `src:url("data:font/woff2;base64,${b64}") format("woff2")`;
  });
  if (/url\(\s*["']?(?:fonts\/|https?:)/i.test(inlined)) {
    throw new Error("KaTeX CSS still contains external or relative url() references after inlining.");
  }
  return inlined;
}

const [bundle, katexCss, appStylesheet] = await Promise.all([
  build({
    entryPoints: [entryPoint],
    bundle: true,
    minify: true,
    format: "iife",
    target: "es2022",
    legalComments: "none",
    write: false,
  }),
  buildInlineKatexCss(),
  readFile(new URL("src/styles.css", directory), "utf8")
    .then((css) => transform(css, { loader: "css", minify: true, target: "es2022" })),
]);

if (bundle.outputFiles.length !== 1) {
  throw new Error("Studio must bundle to a single inline script.");
}
const script = bundle.outputFiles[0].text.replace(/<\/script/gi, (tag) => tag.replace("/", "\\/"));
const css = (katexCss + "\n" + appStylesheet.code).replace(/<\/style/gi, (tag) => tag.replace("/", "\\/"));
const html = [
  "<!doctype html>",
  '<html lang="zh-CN">',
  "<head>",
  '<meta charset="utf-8">',
  '<meta name="viewport" content="width=device-width, initial-scale=1">',
  "<title>Learning Studio</title>",
  "<style>" + css + "</style>",
  "</head>",
  "<body>",
  '<main id="studio"></main>',
  "<script>" + script + "</script>",
  "</body>",
  "</html>",
  "",
].join("\n");

const assetTag = /<(?:script|link)\b[^>]*\b(?:src|href)\s*=/i;
const externalUrl = /https?:\/\/(?:cdn\.|unpkg\.com\b|fonts\.)/i;
const stylesheetUrl = /url\(\s*["']?(?:fonts\/|(?:https?:)?\/\/)|@import\b/i;
if (assetTag.test(html) || externalUrl.test(html) || stylesheetUrl.test(css)) {
  throw new Error("Studio build contains a non-inline script, stylesheet, or font reference.");
}

await mkdir(assets, { recursive: true });
await writeFile(new URL("studio.html", assets), html, "utf8");
console.log("Built assets/studio.html (" + Buffer.byteLength(html) + " bytes)");
