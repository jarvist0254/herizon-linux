import { writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import pngToIco from "png-to-ico";
import sharp from "sharp";

const here = path.dirname(fileURLToPath(import.meta.url));
const source = path.resolve(here, "../resources/icon.svg");
const destination = path.resolve(here, "../resources/icon.ico");
const preview = path.resolve(here, "../resources/icon.png");
const sizes = [16, 24, 32, 48, 64, 128, 256];
const images = await Promise.all(sizes.map((size) => sharp(source, { density: 384 })
  .resize(size, size).png({ compressionLevel: 9, palette: true }).toBuffer()));
await writeFile(destination, await pngToIco(images));
await writeFile(preview, images.at(-1));
console.log(`Generated ${destination}`);
