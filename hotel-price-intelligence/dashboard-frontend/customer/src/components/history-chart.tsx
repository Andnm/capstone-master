"use client";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import dayjs from "dayjs";
import type { ForecastResponse } from "@/types";
import { addDays, shortDate, vnd } from "@/lib/format";
import { isBaselineForecast, L } from "@/lib/labels";
import { padded, tooltipStyle, yTick } from "@/components/chart-format";

interface Row { offset: number; observed?: number; predicted?: number }

/** Lịch sử giá đã quan sát của CHÍNH chuỗi (≤ ngày dữ liệu) + các mốc ước lượng. Trục X là NGÀY QUAN SÁT (khoảng cách theo thời gian thật), không phải ngày check-in. */
export function HistoryChart({ forecast }: { forecast: ForecastResponse }) {
  const base = forecast.dataAsOf;
  const futureLabel = isBaselineForecast(forecast) ? L.chartReference : L.chartPredicted;
  const offsetOf = (date: string) => dayjs(`${date}T12:00:00`).diff(dayjs(`${base}T12:00:00`), "day");
  const rows = new Map<number, Row>();
  for (const p of forecast.history) rows.set(offsetOf(p.date), { offset: offsetOf(p.date), observed: p.price });
  rows.set(0, { ...(rows.get(0) ?? { offset: 0, observed: forecast.currentPrice }), predicted: forecast.currentPrice });
  for (const p of forecast.predictions) rows.set(p.horizon, { ...(rows.get(p.horizon) ?? { offset: p.horizon }), predicted: p.predictedPrice });
  const data = [...rows.values()].sort((a, b) => a.offset - b.offset);
  const first = data[0].offset;
  const last = data[data.length - 1].offset;
  const ticks = [...new Set([first, Math.round(first / 2), 0, last])].sort((a, b) => a - b);
  return <>
    <div className="chart-legend"><span><i className="legend-line my-line" />{L.chartObserved}</span><span><i className="legend-line dashed-line" />{futureLabel}</span></div>
    <div className="chart-frame" role="img" aria-label={`Lịch sử giá đã quan sát nét liền và ${futureLabel.toLowerCase()} nét đứt. Không có dải tin cậy. Giá trị từng mốc được liệt kê trong thẻ bên dưới.`}>
      <ResponsiveContainer width="100%" height="100%" initialDimension={{ width: 600, height: 270 }}>
        <LineChart data={data} margin={{ top: 15, right: 16, bottom: 2, left: 0 }} accessibilityLayer>
          <CartesianGrid stroke="var(--border)" vertical={false} strokeDasharray="3 4" />
          <XAxis type="number" dataKey="offset" domain={[first, last]} ticks={ticks} tickFormatter={(n) => shortDate(addDays(base, Number(n)))} axisLine={false} tickLine={false} tick={{ fill: "var(--muted)", fontSize: 11 }} dy={8} />
          <YAxis domain={padded} tickFormatter={yTick} axisLine={false} tickLine={false} tick={{ fill: "var(--muted)", fontSize: 11 }} width={58} />
          <Tooltip formatter={(value) => vnd(Number(value))} labelFormatter={(n) => shortDate(addDays(base, Number(n)))} contentStyle={tooltipStyle} />
          <Line type="linear" dataKey="observed" name={L.chartObserved} stroke="var(--accent)" strokeWidth={2.5} dot={{ r: 3, fill: "var(--accent)", strokeWidth: 0 }} isAnimationActive={false} />
          <Line type="linear" dataKey="predicted" name={futureLabel} stroke="#0d9488" strokeWidth={2.3} strokeDasharray="5 5" dot={{ r: 4, fill: "var(--surface)", strokeWidth: 2 }} isAnimationActive={false} />
        </LineChart>
      </ResponsiveContainer>
    </div>
    <p className="chart-note">Trục ngang là ngày quan sát (không phải ngày check-in). Không thể hiện dải tin cậy.</p>
    <details className="chart-data"><summary>Xem lịch sử giá</summary><div className="data-grid">{forecast.history.map((p) => <div key={p.date}><strong>{shortDate(p.date)}</strong><span>{vnd(p.price)}</span></div>)}</div></details>
  </>;
}
