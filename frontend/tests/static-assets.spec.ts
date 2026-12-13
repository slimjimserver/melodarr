import { expect, test } from "@playwright/test";
import { readdir, readFile } from "node:fs/promises";
import { join } from "node:path";
import { brotliDecompressSync, gunzipSync } from "node:zlib";

test("built scripts and styles ship without maps and compressed assets match the originals", async () => {
  const files = await readdir("static");
  const bundles = ["app.js", "discovery.js", "rooms.js", "service-worker.js", "theme.js", "style.css"];
  expect(files).toEqual(expect.arrayContaining(bundles));
  expect(files.filter(file => file.endsWith(".map"))).toEqual([]);

  for (const name of [...bundles, "index.html", "room.html"]) {
    const path = join("static", name);
    const content = await readFile(path);
    expect(content.length, name).toBeGreaterThan(0);
    expect(content.toString(), name).not.toContain("sourceMappingURL=");
    if (content.length < 1024) continue;
    expect(gunzipSync(await readFile(path + ".gz")).equals(content), name + ".gz").toBe(true);
    expect(brotliDecompressSync(await readFile(path + ".br")).equals(content), name + ".br").toBe(true);
  }
});
