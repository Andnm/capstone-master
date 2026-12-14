// Helpers that shape the hotelier API response for display
import type { HotelierResponse } from "@/types";
import { L } from "@/lib/labels";

export type AlertsPanel =
  | { kind: "not_evaluated"; badge: "—"; message: string }
  | { kind: "evaluated_none"; badge: "0"; message: string }
  | { kind: "evaluated_some"; badge: string; message: null };

export function alertsPanel(data: Pick<HotelierResponse, "groupSummary" | "alerts">): AlertsPanel {
  if (data.groupSummary.insufficient) {
    return { kind: "not_evaluated", badge: "—", message: data.groupSummary.reason === "anchor_review_missing" ? L.alertsNotEvaluatedNoReview : L.alertsNotEvaluated };
  }
  if (data.alerts.length === 0) return { kind: "evaluated_none", badge: "0", message: L.noAlerts };
  return { kind: "evaluated_some", badge: String(data.alerts.length), message: null };
}
