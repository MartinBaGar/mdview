import { access, copyFile, cp, mkdir, rm } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { join } from "node:path";

const here = fileURLToPath(new URL(".", import.meta.url));
const upstream = join(
  here,
  "..",
  "upstream",
  "molstar",
  "apps",
  "struct-viewer",
  "build",
);
const dist = join(here, "dist");
const packageStatic = join(here, "..", "src", "mdview", "static");
const bundle = join(upstream, "struct-viewer.js");
const images = join(upstream, "images");
const extension = join(here, "src", "extension");

try {
  await Promise.all([
    access(bundle),
    access(join(images, "favicon.svg")),
    access(join(here, "src", "main.js")),
    access(join(extension, "plugin.js")),
    access(join(extension, "connection.js")),
  ]);
} catch (cause) {
  throw new Error(
    "Missing viewer or mdview extension build inputs. Run pixi run struct-build first and check frontend/src/extension.",
    { cause },
  );
}

// Remove stale files so deleted or renamed extension assets cannot remain packaged.
await rm(dist, { recursive: true, force: true });

await rm(packageStatic, { recursive: true, force: true });
await mkdir(dist, { recursive: true });

await rm(dist, { recursive: true, force: true });
await mkdir(dist, { recursive: true });

await Promise.all([
  copyFile(join(here, "index.html"), join(dist, "index.html")),
  copyFile(join(here, "src", "main.js"), join(dist, "main.js")),
  copyFile(bundle, join(dist, "struct-viewer.js")),
  copyFile(`${bundle}.map`, join(dist, "struct-viewer.js.map")),
  cp(images, join(dist, "images"), { recursive: true }),
  cp(join(here, "src", "extension"), join(dist, "extension"), {
    recursive: true,
  }),
]);

await mkdir(packageStatic, { recursive: true });
await cp(dist, packageStatic, { recursive: true });

console.log(`[mdview] Standalone viewer staged in ${dist}`);
console.log(`[mdview] Daemon assets staged in ${packageStatic}`);
