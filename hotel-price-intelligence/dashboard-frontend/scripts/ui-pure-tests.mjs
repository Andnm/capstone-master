#!/usr/bin/env node
/**
 * Test thuần cho logic UI không cần trình duyệt/React: transpile MÃ THẬT (`lib/*.ts`) bằng TypeScript compiler rồi chạy trong VM với fetch/timer GIẢ — không mạng, không backend, không dependency mới.
 * Phủ: trạng thái ô "Tín hiệu" (U1: thiếu dữ liệu ≠ không có tín hiệu), timeout khi KHÔNG có `AbortSignal.any` (U2), hủy chủ động, lỗi mạng/HTTP, guard cấu trúc (collection null ⇒ bad_response),
 * dọn timer, ngày VN quanh ranh 17:00 UTC, hiển thị % không làm đổi hướng.
 *
 *   node scripts/ui-pure-tests.mjs [--responses <thư mục chứa endpoint__nhãn.json do backend sinh từ API thật>]
 */
import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import ts from "typescript";
import { bannedHits } from "./check-ui-labels.mjs";
import { CSV_PATH, OUT_PATH, render as renderHolidays } from "./gen-holidays.mjs";
import { ENDPOINT_ROOTS, render as renderSchema } from "./gen-validate-schema.mjs";
import { shapesFor } from "./ts-shape-lib.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..");
const nodeRequire = createRequire(path.join(root, "package.json"));
let assertions = 0;
const ok = (fn) => { assertions += 1; return fn(); };
const same = (a, b) => assert.equal(JSON.stringify(a), JSON.stringify(b));          // đối tượng sinh trong VM khác prototype: so theo JSON

function makeLoader(globals, overrides = {}) {
  const context = vm.createContext(globals);
  const cache = new Map();
  const load = (rel) => {
    if (overrides[rel]) return overrides[rel];
    if (cache.has(rel)) return cache.get(rel).exports;
    const plain = path.join(root, `${rel}.ts`);
    const file = fs.existsSync(plain) ? plain : path.join(root, `${rel}.tsx`);
    const { outputText } = ts.transpileModule(fs.readFileSync(file, "utf8"), { fileName: file, compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true, jsx: ts.JsxEmit.ReactJSX } });
    const mod = { exports: {} };
    cache.set(rel, mod);
    const dir = path.posix.dirname(rel);
    const req = (spec) => {
      if (spec === "@/types") return {};
      if (spec.startsWith("@/")) return load(spec.slice(2));
      if (spec.startsWith("./") || spec.startsWith("../")) return load(path.posix.normalize(path.posix.join(dir, spec)));
      return nodeRequire(spec);
    };
    vm.runInContext(`(function (exports, require, module) {${outputText}\n})`, context, { filename: file })(mod.exports, req, mod);
    return mod.exports;
  };
  return load;
}

function pendingTimers() {
  const live = new Set();
  return {
    setTimeout: (fn, ms) => { const id = setTimeout(() => { live.delete(id); fn(); }, ms); live.add(id); return id; },
    clearTimeout: (id) => { clearTimeout(id); live.delete(id); },
    live,
  };
}
const abortError = () => Object.assign(new Error("aborted"), { name: "AbortError" });
const jsonResponse = (status, body) => ({ ok: status >= 200 && status < 300, status, json: async () => body });

function makeApi(fetchImpl, { withAny = false } = {}) {
  const timers = pendingTimers();
  const signalGlobal = withAny ? AbortSignal : {};                                // KHÔNG có `any`/`timeout`: mô phỏng trình duyệt cũ
  const globals = { fetch: fetchImpl, AbortController, AbortSignal: signalGlobal, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout, URLSearchParams, Intl, Date, Math, JSON, Number, String, Object, Array, Set, Map, Promise, Error, console };
  const load = makeLoader(globals);
  return { api: load("lib/api"), timers, load };
}

const hangUntilAbort = (url, init) => new Promise((_, reject) => {
  if (init.signal.aborted) return reject(abortError());                           // fetch thật từ chối ngay khi signal đã hủy
  init.signal.addEventListener("abort", () => reject(abortError()), { once: true });
});

async function apiTests() {
  // 1) thành công + dọn timer
  {
    const body = { snapshot: { snapshotId: "s", dataAsOf: "2026-10-04", generatedAt: "2026-10-23T00:00:00Z", claimLevel: "dev_research_exploratory", predictionSource: "model_bundle", datasetVersions: { h1: "ds1" }, label: "l" }, horizons: [1, 3], classifier: { available: false, reason: "dependency_missing" }, unsupportedHorizons: [{ horizon: 7, reason: "model_not_available" }], limits: { minGroupSize: 5, positionAlertPct: 10, marketAlertPct: 5 } };
    const { api, timers } = makeApi(async () => jsonResponse(200, body));
    const out = await api.fetchEndpoint("config", {}, undefined, 5000);
    ok(() => assert.equal(out.horizons.length, 2));
    ok(() => assert.equal(timers.live.size, 0));
  }
  // 2) U2: không có AbortSignal.any ⇒ timeout vẫn hoạt động khi caller TRUYỀN signal
  {
    const { api, timers } = makeApi(hangUntilAbort);
    const controller = new AbortController();
    const started = Date.now();
    await assert.rejects(() => api.fetchEndpoint("forecast", { hotelId: "a", checkIn: "2026-10-12" }, controller.signal, 40), (e) => e.name === "ApiError" && e.code === "timeout");
    assertions += 1;
    ok(() => assert.ok(Date.now() - started < 2000));
    ok(() => assert.equal(timers.live.size, 0));
  }
  // 3) hủy chủ động: không biến thành ApiError, timer đã dọn
  {
    const { api, timers } = makeApi(hangUntilAbort);
    const controller = new AbortController();
    const pending = api.fetchEndpoint("hotels", {}, controller.signal, 5000);
    controller.abort();
    await assert.rejects(() => pending, (e) => e.name === "AbortError");
    assertions += 1;
    ok(() => assert.equal(timers.live.size, 0));
  }
  // 4) signal đã bị hủy từ trước
  {
    const { api } = makeApi(hangUntilAbort);
    const controller = new AbortController();
    controller.abort();
    await assert.rejects(() => api.fetchEndpoint("hotels", {}, controller.signal, 5000), (e) => e.name === "AbortError");
    assertions += 1;
  }
  // 5) lỗi mạng / HTTP / JSON hỏng
  {
    const net = makeApi(async () => { throw new TypeError("failed to fetch"); });
    await assert.rejects(() => net.api.fetchEndpoint("hotels", {}, undefined, 1000), (e) => e.code === "network_error" && e.status === 0);
    assertions += 1;
    const http = makeApi(async () => jsonResponse(503, { error: { code: "snapshot_unavailable", message: "Dữ liệu dự báo chưa sẵn sàng." } }));
    await assert.rejects(() => http.api.fetchEndpoint("config", {}, undefined, 1000), (e) => e.code === "snapshot_unavailable" && e.status === 503 && e.message.includes("chưa sẵn sàng"));
    assertions += 1;
    const html = makeApi(async () => ({ ok: false, status: 502, json: async () => { throw new SyntaxError("Unexpected token <"); } }));
    await assert.rejects(() => html.api.fetchEndpoint("config", {}, undefined, 1000), (e) => e.code === "bad_response");
    assertions += 1;
  }
  // 6) U2: guard cấu trúc — collection null ⇒ bad_response (không để vỡ render)
  {
    for (const [endpoint, body] of [["hotels", { snapshotId: "x", hotels: null }], ["hotels", { snapshotId: "x", hotels: [{ id: "a", name: "A", city: "Hà Nội", reviewScore: null, checkIns: null }] }],
      ["config", { snapshot: null, horizons: [], classifier: {}, unsupportedHorizons: [], limits: {} }], ["forecast", { predictions: null, history: [], supportedHorizons: [], currentPrice: 1 }]]) {
      const { api, timers } = makeApi(async () => jsonResponse(200, body));
      await assert.rejects(() => api.fetchEndpoint(endpoint, {}, undefined, 1000), (e) => e.code === "bad_response");
      assertions += 1;
      ok(() => assert.equal(timers.live.size, 0));
    }
  }
}

function pureTests() {
  const { load } = makeApi(async () => jsonResponse(200, {}));
  // guard sinh ra từ types.ts phải TƯƠI (không ai sửa tay / types.ts đổi mà quên sinh lại)
  ok(() => assert.equal(fs.readFileSync(path.join(root, "lib", "validate-schema.ts"), "utf8"), renderSchema(path.join(root, "types.ts")), "lib/validate-schema.ts lỗi thời: node scripts/gen-validate-schema.mjs"));
  const view = load("hotelier/src/lib/hotelier-view");
  const labels = load("lib/labels").L;
  const sufficient = { groupSummary: { insufficient: false, reason: null }, alerts: [] };
  ok(() => same(view.alertsPanel(sufficient), { kind: "evaluated_none", badge: "0", message: labels.noAlerts }));
  ok(() => assert.equal(view.alertsPanel({ groupSummary: { insufficient: false, reason: null }, alerts: [{ id: "a" }, { id: "b" }] }).badge, "2"));
  ok(() => assert.equal(view.alertsPanel({ groupSummary: { insufficient: false, reason: null }, alerts: [{ id: "a" }] }).message, null));
  const few = view.alertsPanel({ groupSummary: { insufficient: true, reason: "group_too_small" }, alerts: [] });
  ok(() => same(few, { kind: "not_evaluated", badge: "—", message: labels.alertsNotEvaluated }));
  const noReview = view.alertsPanel({ groupSummary: { insufficient: true, reason: "anchor_review_missing" }, alerts: [] });
  ok(() => same(noReview, { kind: "not_evaluated", badge: "—", message: labels.alertsNotEvaluatedNoReview }));
  ok(() => assert.notEqual(few.message, labels.noAlerts));                         // U1: thiếu dữ liệu KHÔNG được trình bày là "không có tín hiệu"
  ok(() => assert.ok(!/không có tín hiệu/i.test(few.message) && !/không có tín hiệu/i.test(noReview.message)));

  const format = load("lib/format");
  ok(() => assert.equal(format.daysSince("2026-10-04", new Date("2026-10-22T16:59:59Z")), 18));          // 23:59:59 giờ VN ngày 22/10
  ok(() => assert.equal(format.daysSince("2026-10-04", new Date("2026-10-22T17:00:00Z")), 19));          // 00:00 giờ VN ngày 23/10
  ok(() => assert.equal(format.vnDateOf("2026-10-03T18:46:48Z"), "2026-10-04"));
  ok(() => assert.equal(format.shortDate("2026-10-04"), "04/10"));
  ok(() => assert.equal(format.pct(2.0004), "+2,0%"));                                                  // hiển thị làm tròn KHÔNG quyết định hướng (hướng do API)
  ok(() => assert.equal(format.pct(-0.04), "0,0%"));
  ok(() => assert.equal(format.spanText(null), null));
  ok(() => assert.equal(format.reviewText(null), "—"));
  const lbl = load("lib/labels");
  ok(() => assert.ok(lbl.stalenessBanner("2026-10-04", 19).includes("cách hôm nay 19 ngày")));
  ok(() => assert.equal(lbl.directionPlain("up"), "Có thể tăng"));
  ok(() => assert.ok(lbl.signalSentences([{ horizon: 1, direction: "stable", expectedPctChange: 0 }])[0].includes("ít biến động")));
  // snapshot chỉ giữ nguyên giá: không câu nào được nói như thể có mô hình hay đọc 0% thành "ít biến động"
  ok(() => assert.equal(lbl.isBaselineForecast({ evidence: { level: "baseline_only" } }), true));
  ok(() => assert.equal(lbl.isBaselineForecast({ evidence: { level: "dev_exploratory" } }), false));
  const banner = lbl.stalenessBanner("2026-11-30", 4, true);
  ok(() => assert.ok(banner.includes("giá quan sát gần nhất") && !banner.includes("mô hình thử nghiệm")));
  ok(() => assert.ok(lbl.forecastMeaning("2026-12-05", [1, 3], "2026-11-30", true).includes("lấy bằng giá quan sát gần nhất")));
  ok(() => assert.ok(lbl.forecastMeaning("2026-12-05", [1], "2026-11-30").startsWith("Ước lượng thay đổi")));
  ok(() => assert.equal(lbl.unsupportedText({ horizon: 7, reason: "model_not_available" }, true), "Bản demo chưa hỗ trợ mốc 7 ngày."));
  ok(() => assert.equal(lbl.unsupportedText({ horizon: 7, reason: "model_not_available" }), "Chưa có mô hình cho 7 ngày."));
  // nhãn ngữ cảnh ngày lễ: lịch toàn quốc + đúng thành phố; không có mục thì không có câu; tệp sinh khớp CSV (khi máy có CSV)
  const holidays = load("lib/holidays");
  const rows = [["2027-01-01", null, "Sự kiện chung", false], ["2027-01-01", "Đà Lạt", "Sự kiện riêng", true]];
  ok(() => same(holidays.holidaysOn("2027-01-01", "Đà Lạt", rows).map((e) => e.name), ["Sự kiện chung", "Sự kiện riêng"]));
  ok(() => same(holidays.holidaysOn("2027-01-01", "Hà Nội", rows).map((e) => e.name), ["Sự kiện chung"]));
  ok(() => same(holidays.holidaysOn("2027-01-02", "Hà Nội", rows), []));
  ok(() => assert.ok(holidays.holidaysOn("2027-01-01", "Hà Nội").some((e) => e.name === "Tết Dương lịch")));
  ok(() => assert.equal(lbl.holidayContextText([]), ""));
  const note = lbl.holidayContextText([{ name: "Sự kiện riêng", provisional: true }]);
  ok(() => assert.ok(note.includes("Sự kiện riêng (lịch tạm)") && note.includes("không phải cảnh báo hay dự báo giá")));
  if (fs.existsSync(CSV_PATH)) ok(() => assert.equal(fs.readFileSync(OUT_PATH, "utf8").replaceAll("\r\n", "\n"), renderHolidays(fs.readFileSync(CSV_PATH, "utf8"))));
  // bộ sinh phải từ chối dòng sai khi CSV được cập nhật
  const csvOf = (date, scope, city) => `holiday_date,event_code,name,event_type,scope,city,is_tet,status,source_url\n${[date, "TEST", "Event", "festival", scope, city, 0, "confirmed", ""].join(",")}\n`;
  ok(() => assert.throws(() => renderHolidays(csvOf("2027-02-28", "typo", "Đà Lạt")), /scope không hợp lệ/));
  ok(() => assert.throws(() => renderHolidays(csvOf("2027-02-30", "city", "Đà Lạt")), /ngày không có trong lịch/));
  ok(() => assert.throws(() => renderHolidays(csvOf("2027-02-28", "city", "Somewhere")), /thành phố không thuộc/));
  ok(() => assert.ok(renderHolidays(csvOf("2028-02-29", "city", "Đà Lạt")).includes('["2028-02-29","Đà Lạt","Event",false]')));
  previewLabelTests(load);
}

function previewLabelTests(load) {
  const pv = load("lib/preview-labels");
  ok(() => same(pv.PREVIEW_SIGNAL_TEXT, { wait: "Tín hiệu thử nghiệm · Có thể chờ", book: "Tín hiệu thử nghiệm · Đặt ngay theo quy tắc", insufficient: "Chưa đủ dự báo để tạo tín hiệu" }));
  ok(() => assert.equal(pv.evidenceUnderLabel({ waited: 85, series: 9585, medianSavingVnd: 0 }),
    "Dựa trên các mốc 1 và 3 ngày còn khả dụng. Mô phỏng hồi cứu: 85/9.585 chuỗi đã chờ, trung vị tiết kiệm 0 đồng."));
  ok(() => assert.equal(pv.statusText("trial", 20), "thử nghiệm"));
  ok(() => assert.equal(pv.statusText("exploratory", 14), "thăm dò"));
  ok(() => assert.equal(pv.statusText("fixed_not_tuned", 7), "cấu hình cố định, TEST 7 ngày"));
  ok(() => same([pv.pct2(2.083), pv.pct2(-1.06), pv.pct2(-0.001), pv.pct2(0)], ["+2,08%", "−1,06%", "0,00%", "0,00%"]));
  ok(() => same([pv.dong(-1234.6), pv.dong(-0.4), pv.dong(3_062.7)], ["−1.235", "0", "3.063"]));
  ok(() => same(pv.frequencyLines({ asOf: { date: "2026-11-30", rows: 4738, wait: 495, insufficient: 0 }, validation: { windowStart: "2026-10-06", windowEnd: "2026-10-25", rows: 64532, wait: 1489 } }), [
    "Ngày 30/11/2026, quy tắc cho tín hiệu chờ ở 495/4.738 cặp (10,4%).",
    "Trên validation (giá quan sát 06/10/2026–25/10/2026), tỷ lệ là 1.489/64.532 dòng có đủ dự báo (2,3%).",
    "Dữ liệu thu thập kết thúc ngày 30/11/2026, nên chưa đối chiếu được tín hiệu ngày này với giá quan sát sau đó.",
  ]));
  ok(() => assert.ok(pv.frequencyLines({ asOf: { date: "2026-11-30", rows: 10, wait: 1, insufficient: 3 }, validation: { windowStart: "2026-10-06", windowEnd: "2026-10-25", rows: 5, wait: 0 } })[0].endsWith("3 cặp thiếu dự báo cần nên không tính.")));
  const build = { previewId: "p", snapshotId: "s", dataAsOf: "2026-11-30" };
  ok(() => assert.equal(pv.sameBuild(build, { ...build }), true));
  for (const key of ["previewId", "snapshotId", "dataAsOf"]) ok(() => assert.equal(pv.sameBuild(build, { ...build, [key]: "x" }), false, `khác ${key} là khác bản`));
  ok(() => assert.equal(pv.unseenNote([{ horizon: 1, hotelSeenInTrain: true }]), null));
  ok(() => assert.equal(pv.unseenNote([{ horizon: 1, hotelSeenInTrain: true }, { horizon: 7, hotelSeenInTrain: false }]), "Khách sạn này không có trong dữ liệu huấn luyện của mốc 7 ngày."));
  const forecast = { snapshotId: "s", hotel: { id: "a" }, checkIn: "2026-12-09", provenance: { recordId: 7 }, currentPrice: 100 };
  const preview = { snapshotId: "s", hotelId: "a", checkIn: "2026-12-09", recordId: 7, currentPrice: 100 };
  ok(() => assert.equal(pv.previewMatches(preview, forecast), true));
  for (const [key, value] of [["snapshotId", "t"], ["hotelId", "b"], ["checkIn", "2026-12-10"], ["recordId", 8], ["currentPrice", 101]])
    ok(() => assert.equal(pv.previewMatches({ ...preview, [key]: value }, forecast), false, `lệch ${key} thì không gắn`));
}

const RENDER_CRITICAL = {
  config: ["snapshot", "horizons", "classifier", "unsupportedHorizons", "limits"],
  hotels: ["hotels"],
  forecast: ["hotel", "roomSummary", "supportedHorizons", "unsupportedHorizons", "predictions", "classifier", "warnings", "history"],
  hotelier: ["anchor", "compset", "groupSummary", "checkInPrices", "alerts", "warnings"],
  "model-info": ["snapshot", "horizons", "classifier", "rules", "notes", "unsupportedHorizons"],
  "preview/info": ["available", "snapshotId", "dataAsOf", "horizons"],
  "preview/forecast": ["previewId", "snapshotId", "hotelId", "checkIn", "recordId", "currentPrice", "horizons", "afterCheckIn", "signal"],
  "preview/hotelier": ["previewId", "snapshotId", "forecast", "group"],
};

const isObject = (v) => typeof v === "object" && v !== null && !Array.isArray(v);
const clone = (v) => JSON.parse(JSON.stringify(v));
const getAt = (rootValue, trail) => trail.reduce((node, key) => node[key], rootValue);
const childShape = (shape, key) => (shape.kind === "object" ? shape.props[key] : shape.kind === "array" ? shape.item : shape.value);

/** Duyệt MỌI nút của phản hồi thật song song với hình dạng chuẩn (từ TypeScript compiler, KHÔNG phải từ guard); mảng/record chỉ lấy phần tử đầu và cuối. `shape === null` ⇒ khóa ngoài hợp đồng. */
function visit(value, shape, trail, fn) {
  fn(trail, shape, value);
  if (value === null) return;
  if (shape.kind === "object" && isObject(value)) {
    for (const [key, child] of Object.entries(value)) {
      if (!(key in shape.props)) { fn([...trail, key], null, child); continue; }
      visit(child, shape.props[key], [...trail, key], fn);
    }
  } else if (shape.kind === "array" && Array.isArray(value)) {
    for (const i of new Set(value.length ? [0, value.length - 1] : [])) visit(value[i], shape.item, [...trail, i], fn);
  } else if (shape.kind === "record" && isObject(value)) {
    for (const key of Object.keys(value).slice(0, 2)) visit(value[key], shape.value, [...trail, key], fn);
  }
}

const wrongTypeFor = (shape) => ({ string: 42, number: "1", boolean: "true", enum: "__bad__", array: {}, object: [], record: [] })[shape.kind];

function responseTests(dir, validateOverride) {
  const { load } = makeApi(async () => jsonResponse(200, {}));
  const validateBody = validateOverride ?? load("lib/validate").validateBody;
  const files = fs.readdirSync(dir).filter((f) => f.endsWith(".json")).sort();
  assert.ok(files.length >= 8, `cần >= 8 phản hồi mẫu từ API thật, có ${files.length}`);

  const oracle = shapesFor(path.join(root, "types.ts"), Object.values(ENDPOINT_ROOTS));

  let mutations = 0;
  for (const file of files) {
    const endpoint = file.split("__")[0].replace(/^preview-/, "preview/");             // tên tệp không chứa được "/"
    const body = JSON.parse(fs.readFileSync(path.join(dir, file), "utf8"));
    const shape = oracle[ENDPOINT_ROOTS[endpoint]];
    ok(() => assert.equal(validateBody(endpoint, body), true, `${file} phải qua guard`));
    // các khóa CẦN CHO RENDER đặt thành null / bỏ đi ⇒ phải bị từ chối
    for (const key of RENDER_CRITICAL[endpoint]) {
      ok(() => assert.equal(validateBody(endpoint, { ...body, [key]: null }), false, `${file}: ${key}=null phải bị từ chối`));
      ok(() => assert.equal(validateBody(endpoint, Object.fromEntries(Object.entries(body).filter(([k]) => k !== key))), false, `${file}: thiếu ${key} phải bị từ chối`));
    }
    // PHỦ: mọi khóa có mặt trong phản hồi thật đều thuộc hợp đồng (không có trường nào chạy ngoài guard)
    const extras = [];
    const nodes = [];
    visit(body, shape, [], (trail, node) => {
      if (node === null) extras.push(trail.join("."));
      else if (trail.length) nodes.push({ trail, node });
    });
    ok(() => assert.deepEqual(extras, [], `${file}: khóa ngoài hợp đồng ${extras}`));
    // ĐỘT BIẾN MỌI NÚT (kể cả trong object/mảng lồng): null / bỏ khóa / sai kiểu; kỳ vọng lấy từ hình dạng chuẩn
    for (const { trail, node } of nodes) {
      const parentTrail = trail.slice(0, -1);
      const key = trail[trail.length - 1];
      const label = `${file}:${trail.join(".")}`;
      if (getAt(body, trail) !== null) {
        const asNull = clone(body);
        getAt(asNull, parentTrail)[key] = null;
        mutations += 1;
        assert.equal(validateBody(endpoint, asNull), node.nullable, `${label}: null ${node.nullable ? "được phép" : "phải bị từ chối"}`);
      }
      let parentShape = shape;
      for (const k of parentTrail) parentShape = childShape(parentShape, k);
      if (parentShape.kind === "object") {
        const removed = clone(body);
        delete getAt(removed, parentTrail)[key];
        mutations += 1;
        assert.equal(validateBody(endpoint, removed), Boolean(node.optional), `${label}: bỏ khóa ${node.optional ? "được phép (optional)" : "phải bị từ chối"}`);
      }
      const wrong = clone(body);
      getAt(wrong, parentTrail)[key] = wrongTypeFor(node);
      mutations += 1;
      assert.equal(validateBody(endpoint, wrong), false, `${label}: sai kiểu (${node.kind}) phải bị từ chối`);
    }
    assertions += 1;
  }
  assertions += mutations;
  assert.ok(mutations > 1500, `số đột biến quá ít: ${mutations}`);

  // Phản ví dụ cụ thể của GPT (file 16 §3) + độ dài bộ số + child phân loại khi available=true
  const pick = (prefix, variant) => JSON.parse(fs.readFileSync(path.join(dir, files.find((f) => f.startsWith(prefix) && f.includes(variant))), "utf8"));
  const forecast = pick("forecast__", "plain_normal");
  const noArea = clone(forecast); delete noArea.roomSummary.areaM2;
  ok(() => assert.equal(validateBody("forecast", noArea), false));
  const info = pick("model-info__", "plain");
  const noDatasets = clone(info); delete noDatasets.snapshot.datasetVersions;
  ok(() => assert.equal(validateBody("model-info", noDatasets), false));
  const nullDatasets = clone(info); nullDatasets.snapshot.datasetVersions = null;
  ok(() => assert.equal(validateBody("model-info", nullDatasets), false));
  for (const field of ["validationLiftPct", "testLiftPct"]) {
    for (const bad of [[], [1, 2], [1, 2, 3, 4], [1, 2, "3"]]) {
      const mutated = clone(info); mutated.horizons[0].evidence[field] = bad;
      ok(() => assert.equal(validateBody("model-info", mutated), false, `${field}=${JSON.stringify(bad)}`));
    }
  }
  const badCi = clone(info); badCi.horizons[0].routing[0].ci95 = [0.1];
  ok(() => assert.equal(validateBody("model-info", badCi), false));
  const withClassifier = pick("model-info__", "classifier");
  ok(() => assert.ok(withClassifier.classifier.available && withClassifier.classifier.horizons.length === 2, "fixture classifier phải có child thật"));
  for (const field of ["coverage", "compatibility", "classMapping", "limitations", "bundleSha256", "trainedEnvironment", "validatedRuntime"]) {
    const missing = clone(withClassifier); delete missing.classifier.horizons[1][field];
    ok(() => assert.equal(validateBody("model-info", missing), false, `child classifier thiếu ${field}`));
  }
  const nested = clone(withClassifier); delete nested.classifier.horizons[0].compatibility.maxAbsProbabilityDiff;
  ok(() => assert.equal(validateBody("model-info", nested), false));
  const emptyChildren = clone(withClassifier); emptyChildren.classifier.horizons = [];
  ok(() => assert.equal(validateBody("model-info", emptyChildren), true));             // mảng rỗng hợp lệ về cấu trúc; có/không child do hợp đồng backend (test API) chứ không do guard

  // Xem thử: độ dài cặp khoảng 95%, và phản hồi thật chỉ gắn được lên đúng cặp đang hiển thị
  const previewInfo = pick("preview-info__", "available");
  for (const [label, mutate] of [["validation", (b) => { b.horizons[0].validation.ci95Pct = [1]; }], ["test", (b) => { b.horizons[3].test.ci95Pct = [1, 2, 3]; }],
    ["decision", (b) => { b.decision.meanSavingCi95Vnd = []; }], ["h14", (b) => { b.h14Comparison.differenceCi95Vnd = [1]; }]]) {
    const mutated = clone(previewInfo); mutate(mutated);
    ok(() => assert.equal(validateBody("preview/info", mutated), false, `khoảng 95% sai độ dài: ${label}`));
  }
  const labelsModule = makeApi(async () => jsonResponse(200, {})).load("lib/preview-labels");
  const served = pick("forecast__", "baseline");
  const previewForecast = pick("preview-forecast__", "normal");
  ok(() => assert.equal(labelsModule.previewMatches(previewForecast, served), true, "phản hồi xem thử thật phải khớp dự báo phục vụ cùng cặp"));
  ok(() => assert.equal(labelsModule.previewMatches(pick("preview-forecast__", "lead1"), served), false));
  ok(() => assert.equal(labelsModule.previewMatches(pick("preview-hotelier__", "ok").forecast, pick("hotelier__", "baseline").anchorForecast), true));
  const composed = [...labelsModule.evidenceDetails(previewInfo.decision), labelsModule.evidenceUnderLabel(previewInfo.decision),
    ...labelsModule.h14Lines(previewInfo.h14Comparison), labelsModule.trainNote(previewInfo.trainStart, previewInfo.trainEnd, previewInfo.dataAsOf),
    ...labelsModule.frequencyLines(previewInfo.signalFrequency),
    ...previewInfo.horizons.flatMap((h) => [labelsModule.liftText(h.validation), labelsModule.sampleText(h.test), labelsModule.statusText(h.status, h.test.days)])];
  ok(() => same(composed.flatMap((line) => bannedHits(line)), []));
  previewRenderTests(pick);
}

/** Dựng đúng nhánh render của hai ứng dụng (`PreviewSection`, vai khách và vai khách sạn) từ phản hồi API thật; chỉ thay `useApi` bằng phản hồi cho sẵn. */
function renderPreview(role, info, served, body) {
  const keys = [];
  const useApi = (key) => { keys.push(key); return { status: "ready", data: body, error: null, reload() {} }; };
  const load = makeLoader({ Intl, URLSearchParams, AbortController, setTimeout, clearTimeout, console }, { "lib/use-api": { useApi } });
  const { PreviewSection } = load("components/preview-panel");
  const React = nodeRequire("react");
  const preview = { info: { status: "ready", data: info, error: null, reload() {} }, enabled: true, setEnabled() {} };
  const html = nodeRequire("react-dom/server").renderToStaticMarkup(React.createElement(PreviewSection, { preview, forecast: served, role }));
  return { html, keys, P: load("lib/preview-labels").P };
}

function previewRenderTests(pick) {
  const builds = {
    first: { info: pick("preview-info__", "__available"), customer: pick("preview-forecast__", "normal"), hotelier: pick("preview-hotelier__", "__ok"), waited: "9/900" },
    second: { info: pick("preview-info__", "second_build"), customer: pick("preview-forecast__", "second_build"), hotelier: pick("preview-hotelier__", "second_build"), waited: "11/900" },
  };
  const served = { customer: pick("forecast__", "baseline"), hotelier: pick("hotelier__", "baseline").anchorForecast };
  const { first, second } = builds;
  ok(() => assert.ok(first.info.previewId !== second.info.previewId && first.info.snapshotId === second.info.snapshotId && first.info.dataAsOf === second.info.dataAsOf, "hai bản xem thử trên cùng snapshot"));
  ok(() => same([first.customer.hotelId, first.customer.checkIn, first.customer.currentPrice], [second.customer.hotelId, second.customer.checkIn, second.customer.currentPrice]));
  for (const role of ["customer", "hotelier"]) {
    for (const build of [first, second]) {
      const out = renderPreview(role, build.info, served[role], build[role]);
      ok(() => assert.ok(out.html.includes("preview-table") && out.html.includes("xgb_abs-g13") && !out.html.includes(out.P.mismatch), `${role}: cùng bản thì hiện`));
      ok(() => assert.ok(out.html.includes(out.P.frequencyHeading) && out.html.includes("quy tắc cho tín hiệu chờ ở"), `${role}: có dòng tần suất`));
      ok(() => assert.ok(out.keys.length === 1 && out.keys[0].includes(`|${build.info.previewId}|`), `${role}: khóa request gồm mã bản xem thử`));
      if (role === "customer") ok(() => assert.ok(out.html.includes(build.waited) && out.html.includes(out.P.testTag), "khách: số mô phỏng của đúng bản, gắn nhãn TEST"));
    }
    const hidden = (info, body, why) => {
      const out = renderPreview(role, info, served[role], body);
      ok(() => assert.ok(out.html.includes(out.P.mismatch) && out.html.includes(out.P.reload), `${role}: ${why} thì báo và cho tải lại`));
      ok(() => assert.ok(!["preview-table", "xgb_abs-g13", "preview-signal", "preview-frequency", "group-forecast", "/900"].some((mark) => out.html.includes(mark)), `${role}: ${why} thì ẩn mọi kết quả`));
    };
    hidden(first.info, second[role], "info bản cũ với dự báo bản mới");
    hidden(second.info, first[role], "info bản mới với dự báo bản cũ");
    hidden({ ...first.info, snapshotId: "serve-v2-2026-10-04-00000000" }, first[role], "khác snapshot nền");
    hidden({ ...first.info, dataAsOf: "2026-10-03" }, first[role], "khác ngày dữ liệu");
  }
  {
    const mixed = { ...first.hotelier, forecast: second.hotelier.forecast };
    for (const info of [first.info, second.info]) {
      const out = renderPreview("hotelier", info, served.hotelier, mixed);
      ok(() => assert.ok(out.html.includes(out.P.mismatch) && !out.html.includes("preview-table"), "lớp bọc và dự báo bên trong khác bản thì ẩn"));
    }
  }
}

async function rewriteTests() {
  for (const [app, roleEndpoint] of [["hotelier", "hotelier"], ["customer", "forecast"]]) {
    const load = makeLoader({ __dirname: path.join(root, app), URL, process: { env: {} } });
    const config = load(`${app}/next.config`).default;
    const expected = ["health", "config", "hotels", "model-info", roleEndpoint, "preview/info", `preview/${roleEndpoint}`].map((endpoint) => ({
      source: `/api/dashboard/${endpoint}`,
      destination: `http://127.0.0.1:8100/api/dashboard/v1/${endpoint}`,
    }));
    const rewrites = await config.rewrites();
    ok(() => same(rewrites, expected));
  }
}

const args = process.argv.slice(2);
await apiTests();
await rewriteTests();
pureTests();
const idx = args.indexOf("--responses");
if (idx >= 0) {
  const dir = path.resolve(args[idx + 1]);
  responseTests(dir);
  // đối chứng ÂM của chính bộ đột biến: một guard chỉ kiểm khóa cấp trên (kiểu cũ, GPT 16 §3) PHẢI bị bắt — nếu không, bộ test này vô hiệu
  const topLevelOnly = (endpoint, body) => isObject(body) && RENDER_CRITICAL[endpoint].every((k) => body[k] !== null && body[k] !== undefined);
  assert.throws(() => responseTests(dir, topLevelOnly), assert.AssertionError);
  assertions += 1;
}
console.log(`ui-pure-tests: OK (${assertions} assertions${idx >= 0 ? ", gồm phản hồi API thật" : ""})`);
