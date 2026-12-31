// Removes documentation comments (which contain upstream URLs) from the
// genuine Tailwind CLI output. No rules or token values are altered.
import { readFileSync, writeFileSync } from "node:fs";

const target = process.argv[2];
if (!target) {
  console.error("usage: node strip-comments.mjs <compiled.css>");
  process.exit(2);
}
const source = readFileSync(target, "utf8");
const stripped = source
  .replace(/\/\*[\s\S]*?\*\//g, "")
  .replace(/^[ \t]+$/gm, "")
  .replace(/\n{3,}/g, "\n\n")
  .trimStart();
writeFileSync(target, stripped);
