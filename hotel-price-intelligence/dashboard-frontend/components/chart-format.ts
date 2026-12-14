// Axis tick formatting for the price charts
export const yTick = (value: number) => (value >= 1_000_000 ? `${(value / 1_000_000).toLocaleString("vi-VN", { maximumFractionDigits: 1 })}tr` : `${Math.round(value / 1000)}k`);
export const padded = ([min, max]: readonly [number, number]): [number, number] => [Math.max(0, Math.floor(min * 0.9)), Math.ceil(max * 1.1)];
export const tooltipStyle = { borderRadius: 12, border: "1px solid var(--border)", fontSize: 12, background: "var(--surface)", color: "var(--foreground)" };
