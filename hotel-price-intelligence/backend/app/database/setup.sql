-- Database schema for the hotel price crawler, reference tracking and anomaly review

CREATE DATABASE IF NOT EXISTS hotel_price_intel
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

USE hotel_price_intel;

CREATE TABLE hotels (
  hotel_id              VARCHAR(255) PRIMARY KEY,
  name                  VARCHAR(500) NOT NULL,
  name_normalized       VARCHAR(500),
  hotel_link            TEXT NOT NULL,
  address               TEXT,
  city                  VARCHAR(100),
  review_score          DECIMAL(3,1),
  review_count          INT,
  amenities             JSON,
  booking_status        ENUM('active','not_bookable','not_listed') NOT NULL DEFAULT 'active',
  booking_status_reason VARCHAR(500),
  booking_status_checked_at DATETIME NULL,
  attributes_updated_at TIMESTAMP NULL,
  created_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_hotels_city (city),
  INDEX idx_hotels_booking_status (booking_status),
  INDEX idx_hotels_city_review (city, review_score)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE crawl_runs (
  id                BIGINT AUTO_INCREMENT PRIMARY KEY,
  status            ENUM('queued','running','completed','failed') NOT NULL DEFAULT 'queued',
  trigger_type      ENUM('scheduled','manual') NOT NULL DEFAULT 'manual',
  source_file       VARCHAR(500),
  source_original_filename VARCHAR(500),
  source_file_sha256 CHAR(64),
  source_file_size BIGINT,
  save_artifacts    BOOLEAN NOT NULL DEFAULT FALSE,
  crawl_context     JSON,
  scraper_version   VARCHAR(50),
  selector_version  VARCHAR(50),
  git_commit        VARCHAR(64),
  storage_timezone  VARCHAR(64) NOT NULL DEFAULT 'UTC',
  retry_of_run_id   BIGINT,
  date_mode         ENUM('lead_time','explicit') NOT NULL DEFAULT 'lead_time',
  lead_time_buckets VARCHAR(100),
  checkin_dates     JSON,
  total             INT NOT NULL DEFAULT 0,
  processed         INT NOT NULL DEFAULT 0,
  success_count     INT NOT NULL DEFAULT 0,
  partial_count     INT NOT NULL DEFAULT 0,
  sold_out_count    INT NOT NULL DEFAULT 0,
  not_bookable_count INT NOT NULL DEFAULT 0,
  error_count       INT NOT NULL DEFAULT 0,
  started_at        TIMESTAMP NULL,
  finished_at       TIMESTAMP NULL,
  error_message     TEXT,
  created_at        TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at        TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  INDEX idx_runs_status (status),
  INDEX idx_runs_created (created_at DESC),
  FOREIGN KEY (retry_of_run_id) REFERENCES crawl_runs(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE crawl_run_items (
  id              BIGINT AUTO_INCREMENT PRIMARY KEY,
  crawl_run_id    BIGINT NOT NULL,
  source_hotel_link TEXT NOT NULL,
  requested_hotel_link TEXT NULL,
  source_link_hash CHAR(64) NOT NULL,
  hotel_link      TEXT NOT NULL,
  hotel_name_hint VARCHAR(500),
  market_hint     VARCHAR(100),
  hotel_name      VARCHAR(500),
  hotel_id        VARCHAR(255),
  checkin_date    DATE NOT NULL,
  checkout_date   DATE NOT NULL,
  status          ENUM('queued','running','success','partial','sold_out','not_bookable','error') NOT NULL DEFAULT 'queued',
  attempt_count   INT NOT NULL DEFAULT 0,
  claimed_at      DATETIME NULL,
  heartbeat_at    DATETIME NULL,
  finished_at     DATETIME NULL,
  worker_id       VARCHAR(100),
  last_error_code VARCHAR(50),
  next_retry_at   DATETIME NULL,
  dom_room_row_count  INT NOT NULL DEFAULT 0,
  candidate_rate_count INT NOT NULL DEFAULT 0,
  parsed_options_count INT NOT NULL DEFAULT 0,
  rejected_options_count INT NOT NULL DEFAULT 0,
  duplicate_options_count INT NOT NULL DEFAULT 0,
  raw_options_count   INT NOT NULL DEFAULT 0,
  saved_options_count INT NOT NULL DEFAULT 0,
  parse_warning_count INT NOT NULL DEFAULT 0,
  rejected_options JSON,
  reference_match_status ENUM('calibrating','exact','alias','unavailable','ambiguous','not_applicable') NOT NULL DEFAULT 'calibrating',
  dead_link_confirmation JSON NULL,
  driver_start_ms INT,
  page_load_ms INT,
  availability_wait_ms INT,
  parse_ms INT,
  db_write_ms INT,
  item_total_ms INT,
  artifact_html_path VARCHAR(1000),
  screenshot_path VARCHAR(1000),
  error_message   TEXT,
  created_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  FOREIGN KEY (crawl_run_id) REFERENCES crawl_runs(id) ON DELETE CASCADE,
  INDEX idx_run_items_run (crawl_run_id),
  INDEX idx_run_items_claim (status, next_retry_at, created_at),
  INDEX idx_run_items_source (crawl_run_id, source_link_hash),
  UNIQUE KEY uq_run_item (crawl_run_id, source_link_hash, checkin_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE crawler_workers (
  worker_id       VARCHAR(100) PRIMARY KEY,
  status          ENUM('online','waiting_network','stopping','offline') NOT NULL DEFAULT 'online',
  started_at      DATETIME NOT NULL,
  heartbeat_at    DATETIME NOT NULL,
  current_item_id BIGINT,
  scraper_version VARCHAR(50),
  host_name       VARCHAR(255),
  process_id      INT,
  status_reason   VARCHAR(500),
  paused_at       DATETIME,
  next_probe_at   DATETIME,
  network_failure_count INT NOT NULL DEFAULT 0,
  INDEX idx_worker_heartbeat (heartbeat_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE hotel_link_health (
  source_link_hash            CHAR(64) PRIMARY KEY,
  hotel_id                    VARCHAR(255) NULL,
  source_hotel_link           TEXT NOT NULL,
  consecutive_dead_link_days  INT NOT NULL DEFAULT 0,
  dead_link_streak_started_on DATE NULL,
  dead_link_last_confirmed_on DATE NULL,
  dead_link_review_required   BOOLEAN NOT NULL DEFAULT FALSE,
  updated_at                  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  INDEX idx_link_health_review (dead_link_review_required),
  CONSTRAINT chk_link_health_streak_nonneg CHECK (consecutive_dead_link_days >= 0),
  CONSTRAINT chk_link_health_review_needs_streak CHECK (
    dead_link_review_required = FALSE OR consecutive_dead_link_days >= 3
  )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE hotel_room_candidates (
  hotel_id             VARCHAR(255) NOT NULL,
  checkin_date         DATE NOT NULL,
  room_identity_key    CHAR(64) NOT NULL,
  rate_plan_key        CHAR(64) NOT NULL,
  room_type_anchor_raw VARCHAR(500) NOT NULL,
  room_type_norm       VARCHAR(100),
  max_occupancy        INT,
  bed_config           VARCHAR(500),
  room_area            VARCHAR(50),
  breakfast_included   BOOLEAN,
  free_cancellation    BOOLEAN,
  observation_count    INT NOT NULL DEFAULT 0,
  distinct_run_count   INT NOT NULL DEFAULT 0,
  distinct_item_count  INT NOT NULL DEFAULT 0,
  eligible_item_count  INT NOT NULL DEFAULT 0,
  item_coverage        DECIMAL(5,4) NOT NULL DEFAULT 0,
  first_seen_at        DATETIME NOT NULL,
  last_seen_at         DATETIME NOT NULL,
  aliases              JSON,
  PRIMARY KEY (hotel_id, checkin_date, room_identity_key, rate_plan_key),
  FOREIGN KEY (hotel_id) REFERENCES hotels(hotel_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE hotel_reference_rooms (
  id                   BIGINT AUTO_INCREMENT PRIMARY KEY,
  hotel_id             VARCHAR(255) NOT NULL,
  checkin_date         DATE NOT NULL,
  room_identity_key    CHAR(64) NOT NULL,
  rate_plan_key        CHAR(64) NOT NULL,
  room_type_anchor_raw VARCHAR(500) NOT NULL,
  room_type_norm       VARCHAR(100),
  max_occupancy        INT,
  bed_config           VARCHAR(500),
  room_area            VARCHAR(50),
  breakfast_included   BOOLEAN,
  free_cancellation    BOOLEAN,
  selection_method     ENUM('auto','manual') NOT NULL DEFAULT 'auto',
  status               ENUM('proposed','approved','retired') NOT NULL DEFAULT 'proposed',
  coverage             DECIMAL(5,4) NOT NULL DEFAULT 0,
  confidence_score     DECIMAL(5,4) NOT NULL DEFAULT 0,
  observation_count    INT NOT NULL DEFAULT 0,
  distinct_run_count   INT NOT NULL DEFAULT 0,
  distinct_item_count  INT NOT NULL DEFAULT 0,
  eligible_item_count  INT NOT NULL DEFAULT 0,
  aliases              JSON,
  active_from          DATETIME NULL,
  active_to            DATETIME NULL,
  created_at           TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at           TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  FOREIGN KEY (hotel_id) REFERENCES hotels(hotel_id) ON DELETE CASCADE,
  INDEX idx_reference_hotel_checkin_status (hotel_id, checkin_date, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE price_observations (
  record_id            BIGINT AUTO_INCREMENT PRIMARY KEY,
  hotel_id             VARCHAR(255) NOT NULL,
  crawl_run_id         BIGINT NOT NULL,
  crawl_run_item_id    BIGINT NOT NULL,
  crawl_trigger        ENUM('scheduled','manual') NOT NULL DEFAULT 'manual',

  observed_at          DATETIME NOT NULL,
  checkin_date         DATE NOT NULL,
  checkout_date        DATE NOT NULL,
  lead_time            INT NOT NULL,

  price_total          DECIMAL(15,2),
  price_per_night      DECIMAL(15,2),
  original_price       DECIMAL(15,2),
  discount_percent     DECIMAL(5,2),
  taxes_fees           DECIMAL(15,2),
  price_includes_tax   BOOLEAN,

  room_type_raw        TEXT,
  room_type_norm       VARCHAR(100),
  room_option_index    INT NOT NULL,
  room_option_key      CHAR(64) NOT NULL,
  room_identity_key    CHAR(64),
  rate_plan_key        CHAR(64),
  is_reference_room    BOOLEAN NOT NULL DEFAULT FALSE,
  reference_definition_id BIGINT,
  reference_match_status ENUM('calibrating','exact','alias','unavailable','ambiguous','not_reference','not_applicable') NOT NULL DEFAULT 'calibrating',
  reference_match_score DECIMAL(5,4),
  max_occupancy        INT,
  bed_config           TEXT,
  room_area            VARCHAR(50),

  breakfast_included   BOOLEAN,
  free_cancellation    BOOLEAN,
  cancellation_policy  TEXT,
  rooms_left           INT,

  is_sold_out          BOOLEAN NOT NULL DEFAULT FALSE,
  availability_status  ENUM('available','sold_out','not_listed') NOT NULL DEFAULT 'available',
  is_anomaly           BOOLEAN NOT NULL DEFAULT FALSE,

  created_at           TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,

  FOREIGN KEY (hotel_id) REFERENCES hotels(hotel_id) ON DELETE CASCADE,
  FOREIGN KEY (crawl_run_id) REFERENCES crawl_runs(id) ON DELETE CASCADE,
  FOREIGN KEY (crawl_run_item_id) REFERENCES crawl_run_items(id) ON DELETE CASCADE,
  FOREIGN KEY (reference_definition_id) REFERENCES hotel_reference_rooms(id) ON DELETE SET NULL,
  UNIQUE KEY uq_dedup (crawl_run_item_id, room_option_index),
  INDEX idx_po_hotel_checkin_observed (hotel_id, checkin_date, observed_at),
  INDEX idx_po_checkin_observed (checkin_date, observed_at),
  INDEX idx_po_reference_room (hotel_id, checkin_date, is_reference_room)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE file_cleanup_logs (
  id             BIGINT AUTO_INCREMENT PRIMARY KEY,
  cleanup_type   ENUM('upload','artifact') NOT NULL,
  file_path      VARCHAR(1000) NOT NULL,
  file_size      BIGINT NOT NULL DEFAULT 0,
  action         ENUM('dry_run','deleted','skipped','error') NOT NULL,
  reason         VARCHAR(500),
  created_at     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_cleanup_created (created_at DESC)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE competitive_sets (
  id                    BIGINT AUTO_INCREMENT PRIMARY KEY,
  hotel_id              VARCHAR(255) NOT NULL,
  competitor_hotel_id   VARCHAR(255) NOT NULL,
  created_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (hotel_id) REFERENCES hotels(hotel_id) ON DELETE CASCADE,
  FOREIGN KEY (competitor_hotel_id) REFERENCES hotels(hotel_id) ON DELETE CASCADE,
  UNIQUE KEY uq_compset (hotel_id, competitor_hotel_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE vn_holidays (
  holiday_date  DATE NOT NULL,
  event_code    VARCHAR(50) NOT NULL,
  name          VARCHAR(255) NOT NULL,
  event_type    ENUM('public_holiday', 'festival', 'major_event') NOT NULL DEFAULT 'public_holiday',
  scope         ENUM('national', 'city') NOT NULL DEFAULT 'national',
  city          VARCHAR(100),
  is_tet        BOOLEAN NOT NULL DEFAULT FALSE,
  status        ENUM('confirmed', 'provisional') NOT NULL DEFAULT 'confirmed',
  source_url    VARCHAR(500),
  PRIMARY KEY (holiday_date, event_code),
  KEY idx_vn_holidays_city_date (city, holiday_date),
  KEY idx_vn_holidays_type_date (event_type, holiday_date),
  CONSTRAINT chk_vn_holidays_scope_city CHECK (
    (scope = 'national' AND city IS NULL) OR
    (scope = 'city' AND city IS NOT NULL)
  )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE weather_data (
  city                        VARCHAR(100) NOT NULL,
  weather_date                DATE NOT NULL,
  temperature                 DECIMAL(5,2),
  precipitation_probability   DECIMAL(5,2),
  humidity                    DECIMAL(5,2),
  PRIMARY KEY (city, weather_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE tourism_stats (
  city              VARCHAR(100) NOT NULL,
  stat_month        CHAR(7) NOT NULL,
  tourist_arrivals  INT,
  PRIMARY KEY (city, stat_month)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE anomaly_signal_configs (
  config_sha256   CHAR(64) PRIMARY KEY,
  method_version  VARCHAR(20) NOT NULL,
  config_json     JSON NOT NULL,
  created_at      DATETIME NOT NULL,
  UNIQUE KEY uq_configs_method_version (method_version),
  UNIQUE KEY uq_configs_hash_version (config_sha256, method_version)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE price_anomaly_signals (
  record_id             BIGINT NOT NULL,
  method_version        VARCHAR(20) NOT NULL,
  signal_code           VARCHAR(40) NOT NULL,
  severity              VARCHAR(20) NOT NULL,
  config_sha256         CHAR(64) NOT NULL,
  record_observed_at    DATETIME NOT NULL,
  evidence_available_at DATETIME NOT NULL,
  computed_at           DATETIME NOT NULL,
  metrics_json          JSON NOT NULL,
  PRIMARY KEY (record_id, method_version, signal_code),
  CONSTRAINT fk_signals_record FOREIGN KEY (record_id)
    REFERENCES price_observations(record_id) ON DELETE CASCADE,
  CONSTRAINT fk_signals_config_composite FOREIGN KEY (config_sha256, method_version)
    REFERENCES anomaly_signal_configs(config_sha256, method_version),
  INDEX idx_signals_signal_code (signal_code),
  INDEX idx_signals_evidence_available (evidence_available_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE anomaly_review_decisions (
  review_id                VARCHAR(64) PRIMARY KEY,
  decision                 ENUM('exclude_from_train','keep_as_valid','needs_review') NOT NULL,
  reason_code               VARCHAR(60) NOT NULL,
  rationale                  TEXT NOT NULL,
  evidence_json               JSON NOT NULL,
  reviewer                     VARCHAR(60) NOT NULL,
  decided_at                    DATETIME NOT NULL,
  state                          ENUM('active','superseded','retracted') NOT NULL DEFAULT 'active',
  member_count                    INT NULL,
  member_checksum                   CHAR(64) NULL,
  superseded_by_review_id             VARCHAR(64) NULL,
  created_at                            DATETIME NOT NULL,
  CONSTRAINT fk_decisions_superseded_by FOREIGN KEY (superseded_by_review_id)
    REFERENCES anomaly_review_decisions(review_id),
  INDEX idx_decisions_state (state)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE anomaly_review_members (
  review_id             VARCHAR(64) NOT NULL,
  source_code           VARCHAR(20) NOT NULL,
  source_record_id      BIGINT NOT NULL,
  source_record_sha256  CHAR(64) NOT NULL,
  materialized_at       DATETIME NOT NULL,
  PRIMARY KEY (review_id, source_code, source_record_id),
  CONSTRAINT fk_members_decision FOREIGN KEY (review_id)
    REFERENCES anomaly_review_decisions(review_id) ON DELETE RESTRICT,
  CONSTRAINT fk_members_record FOREIGN KEY (source_record_id)
    REFERENCES price_observations(record_id) ON DELETE RESTRICT,
  CONSTRAINT chk_members_source_code_format CHECK (source_code REGEXP '^[a-z][a-z0-9_]{0,19}$')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE anomaly_review_resolutions (
  source_code       VARCHAR(20) NOT NULL,
  source_record_id  BIGINT NOT NULL,
  review_id         VARCHAR(64) NOT NULL,
  resolved_at       DATETIME NOT NULL,
  PRIMARY KEY (source_code, source_record_id),
  CONSTRAINT fk_resolutions_member FOREIGN KEY (review_id, source_code, source_record_id)
    REFERENCES anomaly_review_members(review_id, source_code, source_record_id) ON DELETE RESTRICT,
  INDEX idx_resolutions_review (review_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE anomaly_registry_events_applied (
  event_id              VARCHAR(64) PRIMARY KEY,
  sequence_no           INT NOT NULL,
  event_payload_sha256  CHAR(64) NOT NULL,
  action                ENUM('activate','supersede','retract') NOT NULL,
  review_id             VARCHAR(64) NOT NULL,
  member_count          INT NOT NULL DEFAULT 0,
  applied_at            DATETIME NOT NULL,
  UNIQUE KEY uq_events_sequence (sequence_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE anomaly_registry_sync_runs (
  sync_id                       BIGINT AUTO_INCREMENT PRIMARY KEY,
  source_code                   VARCHAR(20) NOT NULL,
  registry_file_sha256          CHAR(64) NOT NULL,
  started_at                    DATETIME NOT NULL,
  finished_at                   DATETIME NULL,
  status                        ENUM('running','success','failed') NOT NULL DEFAULT 'running',
  expected_event_count          INT NOT NULL,
  applied_through_sequence      INT NULL,
  active_resolution_checksum    CHAR(64) NULL,
  anomaly_projection_checksum   CHAR(64) NULL,
  error_message                 TEXT NULL,
  CONSTRAINT chk_sync_runs_source_code_format CHECK (source_code REGEXP '^[a-z][a-z0-9_]{0,19}$'),
  INDEX idx_sync_runs_source_status (source_code, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE anomaly_registry_source_identity (
  id             TINYINT NOT NULL PRIMARY KEY DEFAULT 1,
  source_code    VARCHAR(20) NOT NULL,
  configured_at  DATETIME NOT NULL,
  CONSTRAINT chk_identity_single_row CHECK (id = 1),
  CONSTRAINT chk_identity_source_code_format CHECK (source_code REGEXP '^[a-z][a-z0-9_]{0,19}$')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

SELECT 'hotel_price_intel schema created successfully!' AS message;
