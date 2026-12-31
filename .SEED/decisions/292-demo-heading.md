# #292 — Put the demo heading before the map

A native, visually hidden heading gives screen reader users a navigation
target before the canvas. It takes no layout space or Tab stop. The visible
brand and map controls stay in place.

Run from the repository root on a Mac. The temporary packages let axe scan
the rendered demo with the same MapLibre version as the page, without adding
runtime dependencies. The test substitutes blank tiles and blocks live requests.

```sh
(cd web/tests && npm ci && npx playwright install chromium)
deps=$(mktemp -d)
npm install --prefix "$deps" --ignore-scripts axe-core@4.10.3 maplibre-gl@4.7.1
NODE_PATH="$deps/node_modules" node web/tests/demo-map.playwright.js
```

Expect a pass at 1280 and 390 pixels. Production verification stays with Bill.

Rollback by reverting the #292 change through a reviewed PR.
