#!/usr/bin/env node
// Generate lib/validate-schema.ts from types.ts
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { shapesFor } from "./ts-shape-lib.mjs";

export const ENDPOINT_ROOTS = {
  config: "DashboardConfig", hotels: "HotelsResponse", forecast: "ForecastResponse", hotelier: "HotelierResponse", "model-info": "ModelInfoResponse",
  "preview/info": "PreviewInfo", "preview/forecast": "PreviewForecast", "preview/hotelier": "PreviewHotelier",
};

export function render(typesPath) {
  const shapes = shapesFor(typesPath, Object.values(ENDPOINT_ROOTS));
  const schema = Object.fromEntries(Object.entries(ENDPOINT_ROOTS).map(([endpoint, root]) => [endpoint, shapes[root]]));
  return `// GENERATED bởi scripts/gen-validate-schema.mjs từ types.ts — KHÔNG sửa tay. Kiểm độ tươi: \`npm run test:ui\` hoặc \`node scripts/gen-validate-schema.mjs --check\`.
import type { Shape } from "./validate";

export const SCHEMA: Record<string, Shape> = ${JSON.stringify(schema, null, 1)};
`;
}

const here = path.dirname(fileURLToPath(import.meta.url));
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const target = path.resolve(here, "..", "lib", "validate-schema.ts");
  const text = render(path.resolve(here, "..", "types.ts"));
  if (process.argv.includes("--check")) {
    const current = fs.existsSync(target) ? fs.readFileSync(target, "utf8") : "";
    if (current !== text) {
      console.error("lib/validate-schema.ts lỗi thời so với types.ts: chạy `node scripts/gen-validate-schema.mjs`");
      process.exit(1);
    }
    console.log("validate-schema: tươi");
  } else {
    fs.writeFileSync(target, text, "utf8");
    console.log(`đã ghi ${target}`);
  }
}
