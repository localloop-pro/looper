// Run with the temporary test dependencies listed in .SEED/decisions/292-demo-heading.md.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const path = require("node:path");

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM });
  try {
    for (const width of [1280, 390]) {
      const height = 844;
      const page = await browser.newPage({ viewport: { width, height } });
      const errors = [];
      page.on("pageerror", error => errors.push(error.message));
      // Serve the real demo at its backend path without contacting a CDN or live API.
      await page.route("**/*", route => {
        const url = new URL(route.request().url());
        const file = path.basename(url.pathname);
        if (url.origin === "http://localhost" && url.pathname === "/web/jarvis/" + file)
          return route.fulfill({ path: path.join(__dirname, "../jarvis", file) });
        if (url.href === "https://unpkg.com/maplibre-gl@4.7.1/dist/" + file)
          return route.fulfill({ path: require.resolve("maplibre-gl/dist/" + file) });
        if (url.hostname === "tile.openstreetmap.org") {
          // Transparent pixel lets MapLibre finish loading without live tiles.
          const pixel = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=";
          return route.fulfill({ contentType: "image/png", body: Buffer.from(pixel, "base64") });
        }
        return route.abort();
      });
      await page.goto("http://localhost/web/jarvis/demo-map.html");
      await page.waitForSelector(".chip:enabled", { timeout: 10000 });
      assert.deepEqual(errors, []);
      const heading = page.getByRole("heading", { level: 1, name: "LocalLoop Jarvis Map Demo", exact: true });
      assert.equal(await page.locator("h1").count(), 1);
      assert.equal(await heading.count(), 1);
      assert.equal(await page.locator("h1 ~ #map").count(), 1);
      assert.ok((await page.locator('head meta[name="description"]').getAttribute("content")).trim());
      assert.deepEqual(await page.locator("#map").boundingBox(), { x: 0, y: 0, width, height });
      await page.keyboard.press("Tab");
      assert.equal(await page.locator("#map canvas:focus").count(), 1);
      await page.addScriptTag({ path: require.resolve("axe-core/axe.min.js") });
      const violations = await page.evaluate(async () => {
        const result = await axe.run(document, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa"] } });
        return result.violations.map(v => [v.id, v.nodes.map(n => n.target)]);
      });
      assert.deepEqual(violations, []);
      if (process.env.DEMO_SCREENSHOT_DIR) {
        await page.screenshot({
          path: path.join(process.env.DEMO_SCREENSHOT_DIR, `demo-map-${width}.png`),
        });
      }
      console.log(width, "heading, description, map bounds, first Tab passed, zero axe WCAG 2 A/AA violations");
      await page.close();
    }
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
