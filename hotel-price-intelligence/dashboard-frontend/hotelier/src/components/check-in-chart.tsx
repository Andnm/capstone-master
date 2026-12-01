"use client";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { HotelierResponse } from "@/types";
import { shortDate, vnd } from "@/lib/format";
import { L } from "@/lib/labels";
import { padded, tooltipStyle, yTick } from "@/components/chart-format";

/** So sánh giá theo các ngày check-in được hỗ trợ của khách sạn; trục Y TỰ ĐỘNG theo dữ liệu (giá thật có thể tới hàng chục triệu); khoảng trống giữ nguyên khoảng trống (null không thành 0). */
export function CheckInChart({ points }: { points: HotelierResponse["checkInPrices"] }) {
  return <>
    <div className="chart-legend"><span><i className="legend-line my-line" />{L.chartAnchor}</span><span><i className="legend-line group-line" />{L.chartGroup}</span></div>
    <div className="chart-frame" role="img" aria-label="Giá niêm yết đã quan sát theo ngày check-in: đường tím là khách sạn của bạn, đường xanh là trung vị nhóm so sánh. Bảng số liệu nằm dưới biểu đồ.">
      <ResponsiveContainer width="100%" height="100%" initialDimension={{ width: 600, height: 270 }}>
        <LineChart data={points} margin={{ top: 12, right: 12, bottom: 2, left: 0 }} accessibilityLayer>
          <CartesianGrid stroke="var(--border)" vertical={false} strokeDasharray="3 4" />
          <XAxis dataKey="checkIn" tickFormatter={shortDate} axisLine={false} tickLine={false} tick={{ fill: "var(--muted)", fontSize: 11 }} minTickGap={22} dy={8} />
          <YAxis tickFormatter={yTick} domain={padded} axisLine={false} tickLine={false} tick={{ fill: "var(--muted)", fontSize: 11 }} width={58} />
          <Tooltip formatter={(value) => (value === null || value === undefined ? L.unavailable : vnd(Number(value)))} labelFormatter={(label) => `Check-in ${shortDate(String(label))}`} contentStyle={tooltipStyle} />
          <Line type="linear" dataKey="anchorPrice" name={L.chartAnchor} stroke="var(--accent)" strokeWidth={2.5} dot={{ r: 3 }} activeDot={{ r: 4 }} isAnimationActive={false} />
          <Line type="linear" dataKey="groupMedianPrice" name={L.chartGroup} stroke="#0d9488" strokeWidth={2.2} dot={{ r: 3 }} activeDot={{ r: 4 }} connectNulls={false} isAnimationActive={false} />
        </LineChart>
      </ResponsiveContainer>
    </div>
    <details className="chart-data"><summary>Xem số liệu biểu đồ</summary><div className="data-grid">{points.map((p) => <div key={p.checkIn}><strong>{shortDate(p.checkIn)}</strong><span>{L.chartAnchor}: {vnd(p.anchorPrice)}</span><span>{L.chartGroup}: {p.groupMedianPrice === null ? L.unavailable : vnd(p.groupMedianPrice)} (n={p.n})</span></div>)}</div></details>
  </>;
}
