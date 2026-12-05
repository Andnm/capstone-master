"use client";
/**
 * Khối "Xem thử mô hình" dùng chung hai ứng dụng. Mặc định TẮT; ẩn hẳn khi API báo không có bản xem thử.
 * Chỉ khi bật mới gọi `/preview/*` cho đúng cặp đang xem. Phản hồi không khớp cặp, hoặc không cùng bản xem thử với phần thông tin chung, thì không hiển thị và
 * chỉ cho tải lại (người dùng bấm; không tự lặp). Con số phục vụ ở phần trên không đổi.
 */
import { useState } from "react";
import { FlaskConical } from "lucide-react";
import { fetchEndpoint } from "@/lib/api";
import { longDate, vnd } from "@/lib/format";
import { horizonLabel } from "@/lib/labels";
import {
  customerShowable, evidenceDetails, evidenceUnderLabel, frequencyLines, h14Lines, hotelierShowable, liftText, P, pct2, PREVIEW_SIGNAL_TEXT, sampleText, statusText, trainNote, unseenNote,
} from "@/lib/preview-labels";
import { useApi } from "@/lib/use-api";
import type { ForecastResponse, Horizon, PreviewForecast, PreviewGroup, PreviewHotelier, PreviewInfo } from "@/types";
import { DirectionMark } from "./forecast-cards";
import { ErrorBlock, LoadingBlock } from "./state-views";

const SLOTS: Horizon[] = [1, 3, 7, 14];

export function usePreview() {
  const info = useApi<PreviewInfo>("preview-info", (signal) => fetchEndpoint<PreviewInfo>("preview/info", {}, signal));
  const [enabled, setEnabled] = useState(false);
  return { info, enabled, setEnabled };
}
export type PreviewControl = ReturnType<typeof usePreview>;

export function PreviewSection({ preview, forecast, role }: { preview: PreviewControl; forecast: ForecastResponse; role: "customer" | "hotelier" }) {
  if (preview.info.status !== "ready" || !preview.info.data.available) return null;
  const info = preview.info.data;
  return <section className="panel preview-panel" aria-label={P.toggle}>
    <div className="section-title">
      <div><span className="section-kicker">{P.kicker}</span><h2>{P.title}</h2><p>{P.notServed}</p></div>
      <label className="preview-toggle"><input type="checkbox" checked={preview.enabled} onChange={(e) => preview.setEnabled(e.target.checked)} /><FlaskConical size={15} aria-hidden="true" />{P.toggle}</label>
    </div>
    {preview.enabled && (role === "customer" ? <CustomerPreview info={info} forecast={forecast} reload={preview.info.reload} /> : <HotelierPreview info={info} forecast={forecast} reload={preview.info.reload} />)}
  </section>;
}

/** Khóa request gồm cả mã bản xem thử: đổi bản hoặc đổi cặp thì request cũ bị hủy. */
const requestKey = (kind: string, info: PreviewInfo, forecast: ForecastResponse): string => `${kind}|${info.previewId}|${forecast.hotel.id}|${forecast.checkIn}`;

function Mismatch({ onReload }: { onReload: () => void }) {
  return <div className="state-box state-error" role="alert"><p>{P.mismatch}</p><button type="button" className="secondary-button" onClick={onReload}>{P.reload}</button></div>;
}

type PairProps = { info: PreviewInfo; forecast: ForecastResponse; reload: () => void };

function CustomerPreview({ info, forecast, reload }: PairProps) {
  const state = useApi<PreviewForecast>(requestKey("preview-forecast", info, forecast), (signal) => fetchEndpoint<PreviewForecast>("preview/forecast", { hotelId: forecast.hotel.id, checkIn: forecast.checkIn }, signal));
  if (state.status === "error") return <ErrorBlock error={state.error} onRetry={state.reload} />;
  if (state.status !== "ready") return <LoadingBlock />;
  if (!customerShowable(info, state.data, forecast)) return <Mismatch onReload={reload} />;
  return <>
    <ForecastTable info={info} preview={state.data} />
    <SignalBlock info={info} preview={state.data} />
    <Evaluation info={info} />
  </>;
}

function HotelierPreview({ info, forecast, reload }: PairProps) {
  const state = useApi<PreviewHotelier>(requestKey("preview-hotelier", info, forecast), (signal) => fetchEndpoint<PreviewHotelier>("preview/hotelier", { hotelId: forecast.hotel.id, checkIn: forecast.checkIn }, signal));
  if (state.status === "error") return <ErrorBlock error={state.error} onRetry={state.reload} />;
  if (state.status !== "ready") return <LoadingBlock />;
  if (!hotelierShowable(info, state.data, forecast)) return <Mismatch onReload={reload} />;
  return <>
    <ForecastTable info={info} preview={state.data.forecast} />
    <GroupBlock group={state.data.group} />
    <Evaluation info={info} withFrequency />
  </>;
}

function ForecastTable({ info, preview }: { info: PreviewInfo; preview: PreviewForecast }) {
  const unseen = unseenNote(preview.horizons);
  return <>
    <div className="preview-scroll"><table className="preview-table">
      <caption className="sr-only">{P.title}</caption>
      <thead><tr><th scope="col">{P.colHorizon}</th><th scope="col">{P.colKeep}</th><th scope="col">{P.colModel}</th><th scope="col">{P.colKind}</th></tr></thead>
      <tbody>{SLOTS.map((horizon) => {
        const item = preview.horizons.find((h) => h.horizon === horizon);
        const meta = info.horizons.find((h) => h.horizon === horizon);
        return <tr key={horizon}>
          <th scope="row">{horizonLabel(horizon)}{item && <small>{longDate(item.targetObservationDate)}</small>}</th>
          <td>{item ? vnd(preview.currentPrice) : "—"}</td>
          <td>{item ? <><strong>{vnd(item.predictedPrice)}</strong><DirectionMark direction={item.direction} change={item.expectedPctChange} /></>
            : <span className="muted">{preview.afterCheckIn.includes(horizon) ? P.afterCheckIn : P.noForecast}</span>}</td>
          <td>{meta ? <><span className="preview-kind">{statusText(meta.status, meta.test.days)}</span><small>{meta.modelName}</small></> : "—"}</td>
        </tr>;
      })}</tbody>
    </table></div>
    {unseen && <p className="field-hint">{unseen}</p>}
    {info.trainStart && info.trainEnd && <p className="field-hint">{trainNote(info.trainStart, info.trainEnd, preview.dataAsOf)} {P.noClassifier}</p>}
  </>;
}

function SignalBlock({ info, preview }: { info: PreviewInfo; preview: PreviewForecast }) {
  const code = preview.signal.code;
  const decision = info.decision;
  return <div className="preview-signal">
    <span className="section-kicker">{P.signalHeading.toUpperCase()}</span>
    <strong className={`preview-signal-label preview-signal-${code}`}>{PREVIEW_SIGNAL_TEXT[code]}</strong>
    {code !== "insufficient" && decision && <p><span className="preview-kind">{P.testTag}</span> {evidenceUnderLabel(decision)}</p>}
    <Frequency info={info} />
    <p className="muted">{P.signalNotAdvice}</p>
    {decision && <div className="preview-evidence"><h3>{P.evidenceHeading} <span className="preview-kind">{P.testTag}</span></h3><ul>{evidenceDetails(decision).map((line) => <li key={line}>{line}</li>)}</ul></div>}
  </div>;
}

function Frequency({ info }: { info: PreviewInfo }) {
  if (!info.signalFrequency) return null;
  return <div className="preview-frequency"><strong>{P.frequencyHeading}</strong>{frequencyLines(info.signalFrequency).map((line) => <p key={line}>{line}</p>)}</div>;
}

function GroupBlock({ group }: { group: PreviewGroup }) {
  return <div className="preview-block"><h3>{P.groupHeading}</h3>
    {group.perHorizon.length === 0 ? <p className="muted">{P.groupTooFew} (n = {group.n})</p>
      : <ul className="group-forecast">{group.perHorizon.map((h) => <li key={h.horizon}><strong>{horizonLabel(h.horizon)}</strong>
        <span>n = {h.nMatched}{h.nUnseen > 0 ? ` (${h.nUnseen} khách sạn ngoài dữ liệu huấn luyện)` : ""}</span>
        <span>Trung vị giá niêm yết {vnd(h.currentMedianPrice)} → trung vị ước lượng {vnd(h.modelMedianPrice)}</span>
        <span>Trung vị % thay đổi: <b>{pct2(h.medianPctChange)}</b></span></li>)}</ul>}
    {group.perHorizon.length > 0 && <p className="field-hint">{P.groupMedianNote}</p>}
  </div>;
}

function Evaluation({ info, withFrequency = false }: { info: PreviewInfo; withFrequency?: boolean }) {
  return <div className="preview-block"><h3>{P.evaluationHeading}</h3>
    <div className="preview-scroll"><table className="preview-table preview-evaluation">
      <thead><tr><th scope="col">{P.colHorizon}</th><th scope="col">{P.colValidation}</th><th scope="col">{P.colTest}</th></tr></thead>
      <tbody>{info.horizons.map((h) => <tr key={h.horizon}>
        <th scope="row">{horizonLabel(h.horizon)}<small>{statusText(h.status, h.test.days)}</small></th>
        <td><strong>{liftText(h.validation)}</strong><small>{sampleText(h.validation)}</small></td>
        <td><strong>{liftText(h.test)}</strong><small>{sampleText(h.test)}</small></td>
      </tr>)}</tbody>
    </table></div>
    <p className="field-hint">{P.liftNote}</p>
    {withFrequency && <Frequency info={info} />}
    {info.h14Comparison && <details className="preview-details"><summary>{P.h14Heading}</summary><ul>{h14Lines(info.h14Comparison).map((line) => <li key={line}>{line}</li>)}</ul></details>}
  </div>;
}
