// Price, date and duration formatting for the scraper UI
import dayjs from "dayjs";
import utc from "dayjs/plugin/utc";
import timezone from "dayjs/plugin/timezone";

dayjs.extend(utc);
dayjs.extend(timezone);

const DISPLAY_TIMEZONE = "Asia/Ho_Chi_Minh";

export function formatDate(value: string | Date | null | undefined): string {
  if (!value) return "—";
  return dayjs(value).format("DD/MM/YYYY");
}

export function formatDateTime(value: string | Date | null | undefined): string {
  if (!value) return "—";
  return dayjs(value).tz(DISPLAY_TIMEZONE).format("DD/MM/YYYY HH:mm");
}

export function toISODate(date: Date): string {
  return dayjs(date).format("YYYY-MM-DD");
}

export function fromISODate(value: string): Date {
  return dayjs(value, "YYYY-MM-DD").toDate();
}

export function isPastDate(value: string | Date): boolean {
  return dayjs(value).startOf("day").isBefore(dayjs().startOf("day"));
}
