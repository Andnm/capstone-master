import { HOLIDAYS, type HolidayRow } from "./holidays-data";

export interface HolidayContext { name: string; provisional: boolean }

/** Sự kiện trong lịch trùng ngày nhận phòng: toàn quốc, hoặc đúng thành phố của khách sạn. Chỉ là ngữ cảnh, không đi vào ước lượng. */
export function holidaysOn(date: string, city: string, rows: readonly HolidayRow[] = HOLIDAYS): HolidayContext[] {
  return rows.filter((row) => row[0] === date && (row[1] === null || row[1] === city)).map((row) => ({ name: row[2], provisional: row[3] }));
}
