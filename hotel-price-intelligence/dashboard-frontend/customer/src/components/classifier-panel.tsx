// Direction label panel of the customer app
import type { ForecastResponse } from "@/types";
import { directionShort, disagreement, horizonLabel, L } from "@/lib/labels";

export function ClassifierPanel({ forecast }: { forecast: ForecastResponse }) {
  const { classifier } = forecast;
  const mismatch = disagreement(forecast);
  return <section className="panel classifier-panel">
    <div className="section-title"><div><span className="section-kicker">{L.classifierTitle.toUpperCase()}</span><h2>Lớp hướng giá (phụ)</h2></div></div>
    {!classifier.available || classifier.results.length === 0
      ? <p className="muted">{L.classifierMissing}</p>
      : <ul className="classifier-list">{classifier.results.map((r) => <li key={r.horizon}><span>{horizonLabel(r.horizon)}</span><strong>{directionShort(r.label)}</strong></li>)}</ul>}
    {mismatch && <p className="field-hint">{mismatch}</p>}
    <p className="field-hint">{L.classifierNote}</p>
  </section>;
}
