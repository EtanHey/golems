// Takes the eval screenshots headless and closes the browser.
//   node capture.mjs <outDir>      -> <outDir>/<case>/*.png (plus design-system.md where the case has one)
import { copyFile, mkdir } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { chromium } from "playwright";

const screens = path.join(path.dirname(fileURLToPath(import.meta.url)), "screens");
const out = process.argv[2];
if (!out) throw new Error("usage: node capture.mjs <outDir>");

const desktop = { width: 1100, height: 720 };
const phone = { width: 390, height: 780 };
const shots = [
  ["planted-list", "desktop.png", "", desktop],
  ["planted-flow", "desktop-1-loading.png", "loading", desktop],
  ["planted-flow", "desktop-2-text-loaded.png", "partial", desktop],
  ["planted-flow", "desktop-3-images-loaded.png", "loaded", desktop],
  ["planted-flow", "desktop-modal.png", "modal", desktop],
  ["planted-flow", "mobile-390.png", "phone", phone],
  ["clean", "desktop-1-loading.png", "loading", desktop],
  ["clean", "desktop-2-loaded.png", "loaded", desktop],
  ["clean", "desktop-modal.png", "modal", desktop],
  ["clean", "mobile-390.png", "phone", phone],
  ["design-system", "desktop.png", "", desktop],
];

const browser = await chromium.launch({ channel: process.env.CAPTURE_CHANNEL ?? "chrome-beta", headless: true });
try {
  for (const [name, file, state, viewport] of shots) {
    await mkdir(path.join(out, name), { recursive: true });
    const page = await browser.newPage({ viewport });
    await page.goto(`${pathToFileURL(path.join(screens, `${name}.html`))}#${state}`);
    await page.screenshot({ path: path.join(out, name, file) });
    await page.close();
  }
} finally {
  await browser.close();
}
await copyFile(path.join(screens, "design-system.md"), path.join(out, "design-system", "design-system.md"));
