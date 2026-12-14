-- Migration: composite key between anomaly signals and their detector config

USE hotel_price_intel;

ALTER TABLE anomaly_signal_configs
  ADD UNIQUE KEY uq_configs_hash_version (config_sha256, method_version);

ALTER TABLE price_anomaly_signals
  DROP FOREIGN KEY fk_signals_config,
  ADD CONSTRAINT fk_signals_config_composite FOREIGN KEY (config_sha256, method_version)
    REFERENCES anomaly_signal_configs(config_sha256, method_version);
