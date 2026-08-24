-- Migration: duplicate option count on crawl items

USE hotel_price_intel;

ALTER TABLE crawl_run_items
  ADD COLUMN duplicate_options_count INT NOT NULL DEFAULT 0
  AFTER rejected_options_count;
