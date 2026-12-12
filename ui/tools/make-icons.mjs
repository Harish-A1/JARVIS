// Generates the app icons (PNG + multi-size ICO) procedurally, with no
// dependencies: a small glowing orb with an orbital ring.
//   node tools/make-icons.mjs   ->  src-tauri/icons/*
import { deflateSync } from "node:zlib";
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const outDir = join(dirname(fileURLToPath(import.meta.url)), "..", "src-tauri", "icons");
mkdirSync(outDir, { recursive: true });

const CRC_TABLE = new Uint32Array(256).map((_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});
const crc32 = (buf) => {
  let c = 0xffffffff;
  for (const b of buf) c = CRC_TABLE[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
};
const chunk = (type, data) => {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length);
  const td = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(td));
  return Buffer.concat([len, td, crc]);
};

function png(size) {
  const raw = Buffer.alloc(size * (size * 4 + 1));
  const ss = 3; // supersampling
  for (let y = 0; y < size; y++) {
    raw[y * (size * 4 + 1)] = 0; // filter: none
    for (let x = 0; x < size; x++) {
      let r = 0, g = 0, b = 0, a = 0;
      for (let sy = 0; sy < ss; sy++)
        for (let sx = 0; sx < ss; sx++) {
          const px = ((x + (sx + 0.5) / ss) / size) * 2 - 1;
          const py = ((y + (sy + 0.5) / ss) / size) * 2 - 1;
          const d = Math.hypot(px, py);
          const R = 0.56;
          let L = 0; // light
          let body = 0;
          if (d < R) {
            const z = Math.sqrt(R * R - d * d) / R;
            const fres = Math.pow(1 - z, 2);
            L += 0.25 + 1.1 * fres + 0.6 * Math.exp(-(d * d) / 0.04);
            body = 1;
          }
          L += 1.4 * Math.exp(-((d - R) ** 2) / 0.0012); // rim
          L += 0.35 * Math.exp(-Math.max(d - R, 0) * 6) * (d > R ? 1 : 0); // halo
          // tilted ring (ellipse)
          const ex = px * Math.cos(0.5) + py * Math.sin(0.5);
          const ey = -px * Math.sin(0.5) + py * Math.cos(0.5);
          const er = Math.hypot(ex / 0.86, ey / 0.3);
          const behind = ey < 0 && d < R;
          L += (behind ? 0.2 : 1.1) * Math.exp(-((er - 1) ** 2) / 0.0035);
          const lum = 1 - Math.exp(-L * 1.2);
          const al = Math.min(1, Math.max(lum * 1.1, body * 0.9));
          r += 0.18 * lum + 0.0;
          g += 0.78 * lum;
          b += 1.0 * lum;
          a += al;
        }
      const n = ss * ss;
      const o = y * (size * 4 + 1) + 1 + x * 4;
      const A = a / n;
      // un-premultiply for PNG (straight alpha)
      const un = (c) => (A > 0 ? Math.round(Math.min(255, (c / n / A) * 255)) : 0);
      raw[o] = un(r);
      raw[o + 1] = un(g);
      raw[o + 2] = un(b);
      raw[o + 3] = Math.round(A * 255);
    }
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 6; // RGBA
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", ihdr),
    chunk("IDAT", deflateSync(raw, { level: 9 })),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

function ico(sizes) {
  const imgs = sizes.map((s) => ({ s, data: png(s) }));
  const header = Buffer.alloc(6 + 16 * imgs.length);
  header.writeUInt16LE(0, 0);
  header.writeUInt16LE(1, 2); // icon
  header.writeUInt16LE(imgs.length, 4);
  let offset = header.length;
  imgs.forEach(({ s, data }, i) => {
    const e = 6 + i * 16;
    header[e] = s >= 256 ? 0 : s;
    header[e + 1] = s >= 256 ? 0 : s;
    header.writeUInt16LE(1, e + 4); // planes
    header.writeUInt16LE(32, e + 6); // bpp
    header.writeUInt32LE(data.length, e + 8);
    header.writeUInt32LE(offset, e + 12);
    offset += data.length;
  });
  return Buffer.concat([header, ...imgs.map((i) => i.data)]);
}

const files = {
  "32x32.png": png(32),
  "128x128.png": png(128),
  "128x128@2x.png": png(256),
  "icon.png": png(512),
  "icon.ico": ico([16, 24, 32, 48, 64, 256]),
};
for (const [name, buf] of Object.entries(files)) {
  writeFileSync(join(outDir, name), buf);
  console.log(`${name.padEnd(16)} ${buf.length} bytes`);
}
