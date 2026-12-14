-- Migration: requested URL stored next to the final URL of a crawl item

USE hotel_price_intel;

ALTER TABLE crawl_run_items
  ADD COLUMN requested_hotel_link TEXT NULL
  AFTER source_hotel_link;
