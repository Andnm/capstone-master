-- Migration: city constraint on the Vietnam holiday table

USE hotel_price_intel;

ALTER TABLE vn_holidays
  DROP CHECK chk_vn_holidays_scope_city;

ALTER TABLE vn_holidays
  ADD CONSTRAINT chk_vn_holidays_scope_city CHECK (
    (scope = 'national' AND city IS NULL)
    OR
    (scope = 'city' AND city IS NOT NULL)
  );
