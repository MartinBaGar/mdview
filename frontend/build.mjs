import { access, copyFile, cp, mkdir, rm } from "node:fs/promises";
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';

const here = fileURLToPath(new URL('.', import.meta.url));
const upstream = join(here, '..', 'upstream', 'molstar', 'apps', 'struct-viewer', 'build');
const dist = join(here, 'dist');
const bundle = join(upstream, 'struct-viewer.js');
const images = join(upstream, 'images');
const packageStatic = join(here, "..", "src", "mdview", "static");
try {
  await Promise.all([access(bundle), access(join(images, 'favicon.svg'))]);
} catch (cause) {
  throw new Error('Missing Struct* build. Run pixi run struct-build first.', { cause });
}

await mkdir(dist, { recursive: true });

await Promise.all([
  copyFile(join(here, "index.html"), join(dist, "index.html")),
  copyFile(join(here, "src", "main.js"), join(dist, "main.js")),
  copyFile(bundle, join(dist, "struct-viewer.js")),
  copyFile(`${bundle}.map`, join(dist, "struct-viewer.js.map")),
  cp(images, join(dist, "images"), { recursive: true }),
]);

await rm(packageStatic, { recursive: true, force: true });
await mkdir(packageStatic, { recursive: true });
await cp(dist, packageStatic, { recursive: true });

console.log(`[mdview] Standalone viewer staged in ${dist}`);
console.log(`[mdview] Daemon assets staged in ${packageStatic}`);
