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
  district              VARCHAR(100),
  latitude              DECIMAL(10,7),
  longitude             DECIMAL(10,7),
  review_score          DECIMAL(3,1),
  review_count          INT,
  amenities             JSON,
  amenity_count         INT,
  is_chain              BOOLEAN DEFAULT FALSE,
  chain_name            VARCHAR(255),
  distance_to_center    DECIMAL(6,2),
  distance_to_beach     DECIMAL(6,2),
  attributes_updated_at TIMESTAMP NULL,
  created_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_hotels_city (city),
  INDEX idx_hotels_city_review (city, review_score)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE crawl_runs (
  id                BIGINT AUTO_INCREMENT PRIMARY KEY,
  status            ENUM('queued','running','completed','failed') NOT NULL DEFAULT 'queued',
  trigger_type      ENUM('scheduled','manual') NOT NULL DEFAULT 'manual',
  source_file       VARCHAR(500),
  date_mode         ENUM('lead_time','explicit') NOT NULL DEFAULT 'lead_time',
  lead_time_buckets VARCHAR(100),
  checkin_dates     JSON,
  total             INT NOT NULL DEFAULT 0,
  processed         INT NOT NULL DEFAULT 0,
  success_count     INT NOT NULL DEFAULT 0,
  error_count       INT NOT NULL DEFAULT 0,
  started_at        TIMESTAMP NULL,
  finished_at       TIMESTAMP NULL,
  error_message     TEXT,
  created_at        TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at        TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  INDEX idx_runs_status (status),
  INDEX idx_runs_created (created_at DESC)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE crawl_run_items (
  id              BIGINT AUTO_INCREMENT PRIMARY KEY,
  crawl_run_id    BIGINT NOT NULL,
  hotel_link      TEXT NOT NULL,
  hotel_name_hint VARCHAR(500),
  hotel_name      VARCHAR(500),
  hotel_id        VARCHAR(255),
  checkin_date    DATE NOT NULL,
  status          ENUM('success','sold_out','error') NOT NULL,
  error_message   TEXT,
  created_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (crawl_run_id) REFERENCES crawl_runs(id) ON DELETE CASCADE,
  INDEX idx_run_items_run (crawl_run_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE price_observations (
  record_id            BIGINT AUTO_INCREMENT PRIMARY KEY,
  hotel_id             VARCHAR(255) NOT NULL,
  crawl_run_id         BIGINT NOT NULL,
  crawl_trigger        ENUM('scheduled','manual') NOT NULL DEFAULT 'manual',

  observed_at          DATETIME NOT NULL,
  checkin_date         DATE NOT NULL,
  checkout_date        DATE NOT NULL,
  lead_time            INT NOT NULL,

  price_total          DECIMAL(15,2),
  price_per_night      DECIMAL(15,2),
  original_price       DECIMAL(15,2),
  discount_percent     DECIMAL(5,2),

  room_type_raw        TEXT,
  room_type_norm       VARCHAR(100),
  is_reference_room    BOOLEAN NOT NULL DEFAULT FALSE,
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
  UNIQUE KEY uq_dedup (hotel_id, checkin_date, observed_at, room_type_norm),
  INDEX idx_po_hotel_checkin_observed (hotel_id, checkin_date, observed_at),
  INDEX idx_po_checkin_observed (checkin_date, observed_at),
  INDEX idx_po_reference_room (hotel_id, checkin_date, is_reference_room)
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
    (scope = 'city' AND city IN ('Hồ Chí Minh', 'Hà Nội', 'Đà Nẵng', 'Nha Trang', 'Phú Quốc'))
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

SELECT 'hotel_price_intel schema created successfully!' AS message;
