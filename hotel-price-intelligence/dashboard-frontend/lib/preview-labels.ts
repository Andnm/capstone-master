/**
 * Chuỗi và logic thuần của chế độ XEM THỬ mô hình.
 * Đúng BA chuỗi dưới đây (hai nhãn tín hiệu wait/book và câu bằng chứng dưới nhãn) là ngoại lệ ĐÚNG NGUYÊN VĂN của bộ quét nhãn
 * (`scripts/check-ui-labels.mjs`, chỉ cho tệp này; thống nhất ở thread model-preview 02/18). Sửa một ký tự thì bộ quét sẽ chặn. Mọi chuỗi khác vẫn bị quét như thường.
 */
import type { ForecastResponse, PreviewDecision, PreviewForecast, PreviewH14Comparison, PreviewHorizonForecast, PreviewHotelier, PreviewInfo, PreviewLift, PreviewSignalCode, PreviewSignalFrequency, PreviewStatus } from "@/types";
import { longDate, pct } from "./format";

export const PREVIEW_SIGNAL_TEXT: Record<PreviewSignalCode, string> = {
  wait: "Tín hiệu thử nghiệm · Có thể chờ",
  book: "Tín hiệu thử nghiệm · Đặt ngay theo quy tắc",
  insufficient: "Chưa đủ dự báo để tạo tín hiệu",
};
export const EVIDENCE_UNDER_LABEL = "Dựa trên các mốc 1 và 3 ngày còn khả dụng. Mô phỏng hồi cứu: {waited}/{series} chuỗi đã chờ, trung vị tiết kiệm {median} đồng.";

export const P = {
  toggle: "Xem thử mô hình",
  kicker: "CHẾ ĐỘ XEM THỬ",
  title: "Giá giữ nguyên và giá do mô hình ước lượng",
  notServed: "Không mô hình nào đạt luật phục vụ; con số được phục vụ vẫn là giữ nguyên giá.",
  noClassifier: "Chế độ này không dùng mô hình phân loại.",
  colHorizon: "Mốc",
  colKeep: "Giữ nguyên giá",
  colModel: "Mô hình ước lượng",
  colKind: "Loại mô hình",
  afterCheckIn: "Quá ngày nhận phòng",
  noForecast: "Không có dự báo",
  signalHeading: "Tín hiệu theo quy tắc thử nghiệm",
  signalNotAdvice: "Quy tắc chỉ so giá niêm yết đã quan sát với ước lượng của mô hình. Không phải khuyến nghị giao dịch.",
  evidenceHeading: "Bằng chứng của quy tắc này",
  listedOnly: "Đây là so sánh trên giá niêm yết đã quan sát, không phải số tiền tiết kiệm thực tế.",
  evaluationHeading: "Sai số mô hình so với giữ nguyên giá",
  liftNote: "Số dương nghĩa là sai số tuyệt đối trung bình (VND) thấp hơn giữ nguyên giá. Trong ngoặc là khoảng 95% lấy mẫu lại theo khách sạn.",
  colValidation: "Giai đoạn kiểm định (validation)",
  colTest: "Giai đoạn kiểm tra (TEST)",
  h14Heading: "XGBoost h14 thử nghiệm, chỉ đánh giá hồi cứu trên validation",
  groupHeading: "Trung vị nhóm so sánh theo mô hình",
  groupTooFew: "Chưa đủ 5 khách sạn trong nhóm có ước lượng ở mốc 1 hoặc 3 ngày.",
  groupMedianNote: "Trung vị giá và trung vị % thay đổi được tính riêng trên cùng n khách sạn, nên hai con số có thể lệch chiều hoặc lệch mức.",
  mismatch: "Dữ liệu xem thử không khớp lựa chọn hiện tại hoặc bản xem thử vừa được thay.",
  reload: "Tải lại bản xem thử",
  testTag: "Giai đoạn kiểm tra (TEST)",
  frequencyHeading: "Tần suất tín hiệu chờ",
} as const;

const whole = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 0 });
const two = new Intl.NumberFormat("vi-VN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const one = new Intl.NumberFormat("vi-VN", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
export const count = (value: number) => whole.format(value);
/** Tiền VND làm tròn, có dấu (âm dùng ký tự '−'). */
export const dong = (value: number) => `${Math.round(value) < 0 ? "−" : ""}${whole.format(Math.abs(Math.round(value)))}`;
/** Điểm phần trăm hai chữ số thập phân, có dấu. */
export const pct2 = (value: number) => {
  const rounded = Math.abs(value) < 0.005 ? 0 : value;
  return `${rounded > 0 ? "+" : rounded < 0 ? "−" : ""}${two.format(Math.abs(rounded))}%`;
};

export const statusText = (status: PreviewStatus, testDays: number): string =>
  status === "trial" ? "thử nghiệm" : status === "exploratory" ? "thăm dò" : `cấu hình cố định, TEST ${testDays} ngày`;

export const liftText = (lift: PreviewLift): string => `${pct2(lift.liftPct)} [${pct2(lift.ci95Pct[0])}; ${pct2(lift.ci95Pct[1])}]`;
export const sampleText = (lift: PreviewLift): string => `${count(lift.rows)} dòng · ${count(lift.hotels)} khách sạn · ${lift.days} ngày`;

export const evidenceUnderLabel = (d: PreviewDecision): string =>
  EVIDENCE_UNDER_LABEL.replace("{waited}", count(d.waited)).replace("{series}", count(d.series)).replace("{median}", dong(d.medianSavingVnd));

export const evidenceDetails = (d: PreviewDecision): string[] => [
  `Quy tắc: chờ khi ước lượng ở mốc 1 hoặc 3 ngày thấp hơn giá hiện tại hơn ${pct(d.thresholdPct, false)}. Thử trên giá niêm yết ${longDate(d.windowStart)}–${longDate(d.windowEnd)}: ${count(d.series)} chuỗi ngày nhận phòng ở ${count(d.hotels)} khách sạn.`,
  `So với đặt ở lần quan sát đầu tiên, trên ${count(d.resolved)} chuỗi theo dõi được kết cục: trung bình tiết kiệm ${dong(d.meanSavingVnd)} đồng mỗi chuỗi (khoảng 95% [${dong(d.meanSavingCi95Vnd[0])}; ${dong(d.meanSavingCi95Vnd[1])}]).`,
  `So với quy tắc đối chứng dùng giá trung bình 7 ngày, trên ${count(d.commonWithMean7)} chuỗi chung: quy tắc dùng mô hình tiết kiệm ${d.meanDifferenceVsMean7Vnd < 0 ? "ít hơn" : "nhiều hơn"} ${dong(Math.abs(d.meanDifferenceVsMean7Vnd))} đồng mỗi chuỗi (khoảng 95% của hiệu [${dong(d.differenceCi95Vnd[0])}; ${dong(d.differenceCi95Vnd[1])}]).`,
  P.listedOnly,
];

const share = (part: number, whole_: number): string => (whole_ > 0 ? `${one.format((100 * part) / whole_)}%` : "—");

/** Tỷ lệ tín hiệu chờ ở dữ liệu đang xem và ở giai đoạn validation. Hai tập khác đơn vị và cửa sổ; câu chỉ mô tả lượng tín hiệu. */
export const frequencyLines = (f: PreviewSignalFrequency): string[] => [
  `Ngày ${longDate(f.asOf.date)}, quy tắc cho tín hiệu chờ ở ${count(f.asOf.wait)}/${count(f.asOf.rows)} cặp (${share(f.asOf.wait, f.asOf.rows)}).${f.asOf.insufficient > 0 ? ` ${count(f.asOf.insufficient)} cặp thiếu dự báo cần nên không tính.` : ""}`,
  `Trên validation (giá quan sát ${longDate(f.validation.windowStart)}–${longDate(f.validation.windowEnd)}), tỷ lệ là ${count(f.validation.wait)}/${count(f.validation.rows)} dòng có đủ dự báo (${share(f.validation.wait, f.validation.rows)}).`,
  `Dữ liệu thu thập kết thúc ngày ${longDate(f.asOf.date)}, nên chưa đối chiếu được tín hiệu ngày này với giá quan sát sau đó.`,
];

export const trainNote = (trainStart: string, trainEnd: string, dataAsOf: string): string =>
  `Mô hình học trên giá quan sát ${longDate(trainStart)}–${longDate(trainEnd)}; ước lượng dưới đây dùng giá quan sát ngày ${longDate(dataAsOf)}.`;

export const unseenNote = (horizons: PreviewHorizonForecast[]): string | null => {
  const unseen = horizons.filter((h) => !h.hotelSeenInTrain).map((h) => h.horizon);
  return unseen.length === 0 ? null : `Khách sạn này không có trong dữ liệu huấn luyện của mốc ${unseen.join(", ")} ngày.`;
};

export const h14Lines = (c: PreviewH14Comparison): string[] => [
  `Giữ nguyên giá: MAE ${dong(c.persistenceMaeVnd)} đồng.`,
  `HistGradientBoosting cấu hình cố định (đang xem thử): MAE ${dong(c.fixedMaeVnd)} đồng, ${pct2(c.fixedLiftPct)} [${pct2(c.fixedCi95Pct[0])}; ${pct2(c.fixedCi95Pct[1])}].`,
  `XGBoost dùng cấu hình chọn ở mốc ${c.xgbSourceHorizon} ngày: MAE ${dong(c.xgbMaeVnd)} đồng, ${pct2(c.xgbLiftPct)} [${pct2(c.xgbCi95Pct[0])}; ${pct2(c.xgbCi95Pct[1])}].`,
  `Chênh MAE (HistGradientBoosting trừ XGBoost): ${dong(c.differenceVnd)} đồng, khoảng 95% [${dong(c.differenceCi95Vnd[0])}; ${dong(c.differenceCi95Vnd[1])}]; số âm nghĩa là XGBoost sai số lớn hơn.`,
  `Mẫu: ${count(c.rows)} dòng · ${count(c.hotels)} khách sạn · ${c.days} ngày.`,
];

/** Thông tin chung (số đánh giá) và phản hồi theo cặp phải thuộc cùng một bản xem thử trên cùng snapshot. */
export const sameBuild = (info: PreviewInfo, preview: PreviewForecast): boolean =>
  info.previewId === preview.previewId && info.snapshotId === preview.snapshotId && info.dataAsOf === preview.dataAsOf;

/** Chỉ hiển thị khi cùng bản xem thử với `info` và đúng cặp đang xem. */
export const customerShowable = (info: PreviewInfo, preview: PreviewForecast, forecast: ForecastResponse): boolean =>
  sameBuild(info, preview) && previewMatches(preview, forecast);

/** Như trên, thêm: lớp bọc của đường khách sạn và dự báo bên trong phải cùng bản. */
export const hotelierShowable = (info: PreviewInfo, body: PreviewHotelier, forecast: ForecastResponse): boolean =>
  body.previewId === body.forecast.previewId && body.snapshotId === body.forecast.snapshotId && customerShowable(info, body.forecast, forecast);

/** Phản hồi xem thử chỉ được gắn lên đúng cặp đang hiển thị (cùng snapshot, khách sạn, ngày nhận phòng, bản ghi và giá hiện tại). */
export const previewMatches = (preview: PreviewForecast, forecast: ForecastResponse): boolean =>
  preview.snapshotId === forecast.snapshotId && preview.hotelId === forecast.hotel.id && preview.checkIn === forecast.checkIn
  && preview.recordId === forecast.provenance.recordId && preview.currentPrice === forecast.currentPrice;
