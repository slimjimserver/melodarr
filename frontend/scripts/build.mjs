import { readdir, readFile, rm, stat, writeFile } from "node:fs/promises";
import { extname, join } from "node:path";
import { brotliCompressSync, constants, gzipSync } from "node:zlib";
import { build } from "esbuild";

const staticDirectory = "static";
const compressionMinimumBytes = 1024;
const compressibleExtensions = new Set([
  ".css",
  ".html",
  ".js",
  ".json",
  ".svg",
  ".webmanifest",
]);

const sharedOptions = {
  outdir: staticDirectory,
  legalComments: "none",
  minify: true,
  sourcemap: false,
  target: "es2022",
};

await build({
  ...sharedOptions,
  entryPoints: ["src/theme.ts", "src/service-worker.ts"],
  bundle: false,
});

await build({
  ...sharedOptions,
  entryPoints: ["src/app.ts", "src/style.css"],
  bundle: true,
  external: ["/icons/*"],
  format: "iife",
});

await build({
  ...sharedOptions,
  entryPoints: ["src/discovery.ts"],
  bundle: true,
  format: "esm",
});

await build({
  ...sharedOptions,
  entryPoints: ["src/rooms.ts"],
  bundle: true,
  format: "esm",
  banner: { js: "/*! qrcode-generator 2.0.4 · Copyright (c) 2009 Kazuhiko Arase · MIT · /static/third-party-licenses.txt */" },
});

const initialFiles = await readdir(staticDirectory);
await Promise.all(
  initialFiles
    .filter((name) => name.endsWith(".map") || name.endsWith(".gz") || name.endsWith(".br"))
    .map((name) => rm(join(staticDirectory, name), { force: true })),
);

const files = await readdir(staticDirectory);
await Promise.all(files.map(async (name) => {
  const path = join(staticDirectory, name);
  const metadata = await stat(path);
  if (
    !metadata.isFile()
    || metadata.size < compressionMinimumBytes
    || !compressibleExtensions.has(extname(name))
  ) return;

  const contents = await readFile(path);
  await Promise.all([
    writeFile(`${path}.gz`, gzipSync(contents, { level: 9 })),
    writeFile(`${path}.br`, brotliCompressSync(contents, {
      params: {
        [constants.BROTLI_PARAM_QUALITY]: 11,
      },
    })),
  ]);
}));
