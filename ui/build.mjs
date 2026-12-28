import { readFileSync, writeFileSync, mkdirSync, existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
const outDir = path.join(repoRoot, "src", "advocu", "ui");
const checkOnly = process.argv.includes("--check");

const APPS = [
  {
    name: "draft-editor",
    html: path.join(__dirname, "src", "draft-editor.html"),
    css: path.join(__dirname, "src", "draft-editor.css"),
    ts: path.join(__dirname, "src", "draft-editor.ts"),
    out: path.join(outDir, "draft-editor.html"),
  },
  {
    name: "dashboard",
    html: path.join(__dirname, "src", "dashboard.html"),
    css: path.join(__dirname, "src", "dashboard.css"),
    ts: path.join(__dirname, "src", "dashboard.ts"),
    out: path.join(outDir, "dashboard.html"),
  },
  {
    name: "batch-triage",
    html: path.join(__dirname, "src", "batch-triage.html"),
    css: path.join(__dirname, "src", "batch-triage.css"),
    ts: path.join(__dirname, "src", "batch-triage.ts"),
    out: path.join(outDir, "batch-triage.html"),
  },
];

function escapeInlineTag(content, tagName) {
  return content.replace(new RegExp(`</${tagName}`, "gi"), `<\\/${tagName}`);
}

let stale = false;

for (const app of APPS) {
  const result = await esbuild.build({
    entryPoints: [app.ts],
    bundle: true,
    format: "esm",
    target: ["es2022"],
    minify: true,
    write: false,
    legalComments: "none",
  });

  const js = escapeInlineTag(result.outputFiles[0].text.trim(), "script");
  const cssResult = await esbuild.transform(readFileSync(app.css, "utf8"), {
    loader: "css",
    minify: true,
  });
  const css = escapeInlineTag(cssResult.code.trim(), "style");
  const template = readFileSync(app.html, "utf8");
  const bundled =
    template
      .replace("/* INLINE_CSS */", () => css)
      .replace("/* INLINE_JS */", () => js)
      .replace(/[ \t]+$/gm, "")
      .trimEnd() + "\n";

  if (checkOnly) {
    const existing = existsSync(app.out) ? readFileSync(app.out, "utf8") : "";
    if (existing !== bundled) {
      console.error(`Stale UI bundle: ${path.relative(repoRoot, app.out)}. Run \`npm --prefix ui run build\`.`);
      stale = true;
    } else {
      console.log(`Up to date: ${path.relative(repoRoot, app.out)} (${bundled.length} bytes)`);
    }
  } else {
    mkdirSync(path.dirname(app.out), { recursive: true });
    writeFileSync(app.out, bundled, "utf8");
    console.log(`Built ${path.relative(repoRoot, app.out)} (${bundled.length} bytes)`);
  }
}

if (stale) {
  process.exit(1);
}
