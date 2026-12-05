#!/usr/bin/env node
/**
 * Sinh `lib/holidays-data.ts` từ `../data/vn_holidays.csv` (thư mục data/ không vào git nên bản sinh được theo dõi).
 *
 *   node scripts/gen-holidays.mjs           # ghi lại tệp
 *   node scripts/gen-holidays.mjs --check   # thoát mã 1 nếu tệp lệch CSV
 */
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
export const CSV_PATH = path.resolve(root, "..", "data", "vn_holidays.csv");
export const OUT_PATH = path.join(root, "lib", "holidays-data.ts");
const HEADER = "holiday_date,event_code,name,event_type,scope,city,is_tet,status,source_url";
const CITIES = ["Hồ Chí Minh", "Hà Nội", "Vũng Tàu", "Đà Lạt", "Phú Quốc"]; // đúng tên mà API trả cho khách sạn

const isCalendarDate = (text) => {
  const parsed = new Date(`${text}T00:00:00Z`);
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === text;
};

export function render(csvText) {
  const text = csvText.replace(/^﻿/, "").replaceAll("\r\n", "\n");
  const [header, ...lines] = text.split("\n").filter((line) => line !== "");
  if (header !== HEADER || text.includes('"')) throw new Error("vn_holidays.csv: header lạ hoặc có dấu nháy — cần xem lại bộ đọc");
  const rows = lines.map((line) => {
    const cells = line.split(",");
    if (cells.length !== 9) throw new Error(`vn_holidays.csv: dòng không đủ 9 cột: ${line}`);
    const [date, , name, , scope, city, , status] = cells;
    const fail = (why) => { throw new Error(`vn_holidays.csv: ${why}: ${line}`); };
    if (!isCalendarDate(date)) fail("ngày không có trong lịch");
    if (!name) fail("thiếu tên sự kiện");
    if (!["confirmed", "provisional"].includes(status)) fail("status không hợp lệ");
    if (!["national", "city"].includes(scope)) fail("scope không hợp lệ");
    if (scope === "national" && city !== "") fail("sự kiện toàn quốc không được ghi thành phố");
    if (scope === "city" && !CITIES.includes(city)) fail("thành phố không thuộc năm nơi đang theo dõi");
    return [date, city || null, name, status === "provisional"];
  });
  rows.sort((a, b) => a[0].localeCompare(b[0]) || a[2].localeCompare(b[2], "vi"));
  const sha = createHash("sha256").update(text, "utf8").digest("hex");
  return [
    "// SINH bởi scripts/gen-holidays.mjs từ data/vn_holidays.csv. Không sửa tay.",
    `export const HOLIDAY_SOURCE_SHA256 = "${sha}"; // nội dung CSV, xuống dòng LF`,
    "export type HolidayRow = readonly [date: string, city: string | null, name: string, provisional: boolean];",
    "export const HOLIDAYS: readonly HolidayRow[] = [",
    ...rows.map((row) => `  ${JSON.stringify(row)},`),
    "];",
    "",
  ].join("\n");
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const wanted = render(fs.readFileSync(CSV_PATH, "utf8"));
  if (process.argv.includes("--check")) {
    const current = fs.existsSync(OUT_PATH) ? fs.readFileSync(OUT_PATH, "utf8").replaceAll("\r\n", "\n") : "";
    if (current !== wanted) { console.error("lib/holidays-data.ts lệch data/vn_holidays.csv — chạy: npm run gen:holidays"); process.exit(1); }
    console.log("holidays-data.ts khớp CSV");
  } else {
    fs.writeFileSync(OUT_PATH, wanted, "utf8");
    console.log(`đã ghi ${path.relative(root, OUT_PATH)}`);
  }
}
