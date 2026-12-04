-- 検針管理アプリ 標準 sqlite3 スキーマ (SCHEMA_VERSION = 9)
-- 将来の設備管理アプリ統合時にも備品在庫管理テーブルと衝突しない命名とする

CREATE TABLE meter_app_metadata (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  source_series_id TEXT NOT NULL CHECK (
    length(source_series_id) = 36
    AND substr(source_series_id, 9, 1) = '-'
    AND substr(source_series_id, 14, 1) = '-'
    AND substr(source_series_id, 19, 1) = '-'
    AND substr(source_series_id, 24, 1) = '-'
    AND length(replace(source_series_id, '-', '')) = 32
    AND source_series_id NOT GLOB '*[^0-9a-f-]*'
  )
);

CREATE TABLE physical_meters (
  meter_id TEXT PRIMARY KEY,
  location_id TEXT NOT NULL,
  location_name TEXT NOT NULL,
  meter_name TEXT NOT NULL,
  category TEXT NOT NULL CHECK (category IN ('electricity','gas','water','boiler','others')),
  meter_serial TEXT,
  is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);
CREATE INDEX idx_physical_meters_location ON physical_meters(location_id);

CREATE TABLE measurement_definitions (
  measurement_definition_id TEXT PRIMARY KEY,
  location_id TEXT NOT NULL,
  meter_id TEXT REFERENCES physical_meters(meter_id),
  display_name TEXT NOT NULL,
  category TEXT NOT NULL CHECK (category IN ('electricity','gas','water','boiler','others')),
  unit TEXT NOT NULL,
  value_schema TEXT NOT NULL CHECK (value_schema IN ('decimal_string','power_factor_percent_phase')),
  multiplier TEXT NOT NULL,
  decimal_places INTEGER CHECK (
    decimal_places IS NULL OR (typeof(decimal_places) = 'integer' AND decimal_places BETWEEN 0 AND 10)
  ),
  warning_threshold TEXT,
  rollover_value TEXT,
  calculation_method TEXT NOT NULL CHECK (calculation_method IN ('delta','raw_only')),
  reading_cycle TEXT NOT NULL CHECK (
    reading_cycle IN ('daily_1x','daily_2x','daily_3x','weekly','monthly','every_two_months')
  ),
  purpose TEXT NOT NULL DEFAULT 'operational' CHECK (purpose IN ('operational','billing','audit')),
  generation_start_date TEXT NOT NULL,
  is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);
CREATE INDEX idx_measurement_defs_location ON measurement_definitions(location_id);

CREATE TABLE measurement_definition_links (
  linked_definition_id TEXT NOT NULL
    REFERENCES measurement_definitions(measurement_definition_id),
  effective_from_date TEXT NOT NULL CHECK (
    length(effective_from_date) = 10
    AND effective_from_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
    AND substr(effective_from_date, 6, 2) BETWEEN '01' AND '12'
  ),
  source_definition_id TEXT
    REFERENCES measurement_definitions(measurement_definition_id),
  staff_id TEXT NOT NULL CHECK (
    length(staff_id) = 36
    AND substr(staff_id, 9, 1) = '-'
    AND substr(staff_id, 14, 1) = '-'
    AND substr(staff_id, 19, 1) = '-'
    AND substr(staff_id, 24, 1) = '-'
    AND length(replace(staff_id, '-', '')) = 32
    AND staff_id NOT GLOB '*[^0-9a-f-]*'
  ),
  staff_name TEXT NOT NULL CHECK (length(trim(staff_name)) > 0),
  reason TEXT CHECK (reason IS NULL OR length(trim(reason)) > 0),
  recorded_at TEXT NOT NULL,
  CHECK (source_definition_id IS NULL OR source_definition_id <> linked_definition_id),
  PRIMARY KEY (linked_definition_id, effective_from_date)
);
CREATE INDEX idx_measurement_definition_links_source
  ON measurement_definition_links(source_definition_id, effective_from_date);

CREATE TABLE measurement_definition_schedules (
  measurement_definition_id TEXT NOT NULL
    REFERENCES measurement_definitions(measurement_definition_id),
  effective_from_date TEXT NOT NULL,
  schedule_json TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (measurement_definition_id, effective_from_date)
);

CREATE TABLE reading_cycle_schedule_defaults (
  reading_cycle TEXT NOT NULL CHECK (
    reading_cycle IN ('daily_1x','daily_2x','daily_3x','weekly','monthly','every_two_months')
  ),
  effective_from_date TEXT NOT NULL,
  schedule_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (reading_cycle, effective_from_date)
);

CREATE TABLE monthly_reading_dates (
  measurement_definition_id TEXT NOT NULL
    REFERENCES measurement_definitions(measurement_definition_id),
  target_month TEXT NOT NULL CHECK (
    length(target_month) = 7
    AND target_month GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]'
    AND substr(target_month, 6, 2) BETWEEN '01' AND '12'
  ),
  revision INTEGER NOT NULL CHECK (typeof(revision) = 'integer' AND revision >= 1),
  reading_date TEXT CHECK (
    reading_date IS NULL
    OR (
      length(reading_date) = 10
      AND reading_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'
      AND substr(reading_date, 1, 7) = target_month
    )
  ),
  staff_id TEXT NOT NULL CHECK (
    length(staff_id) = 36
    AND substr(staff_id, 9, 1) = '-'
    AND substr(staff_id, 14, 1) = '-'
    AND substr(staff_id, 19, 1) = '-'
    AND substr(staff_id, 24, 1) = '-'
    AND length(replace(staff_id, '-', '')) = 32
    AND staff_id NOT GLOB '*[^0-9a-f-]*'
  ),
  staff_name TEXT NOT NULL CHECK (length(trim(staff_name)) > 0),
  reason TEXT CHECK (reason IS NULL OR length(trim(reason)) > 0),
  recorded_at TEXT NOT NULL,
  PRIMARY KEY (measurement_definition_id, target_month, revision)
);

CREATE TABLE reading_session_release_offsets (
  reading_session TEXT NOT NULL CHECK (
    reading_session IN ('00:00','06:00','08:00','14:00','17:00','22:00')
  ),
  effective_from_date TEXT NOT NULL,
  offset_days INTEGER NOT NULL CHECK (typeof(offset_days) = 'integer'),
  created_at TEXT NOT NULL,
  PRIMARY KEY (reading_session, effective_from_date)
);

CREATE TABLE meter_assignments (
  measurement_definition_id TEXT NOT NULL
    REFERENCES measurement_definitions(measurement_definition_id),
  meter_id TEXT NOT NULL REFERENCES physical_meters(meter_id),
  effective_from TEXT NOT NULL,
  effective_to TEXT,
  multiplier TEXT NOT NULL CHECK (length(multiplier) > 0),
  rollover_value TEXT CHECK (rollover_value IS NULL OR length(rollover_value) > 0),
  initial_reading TEXT CHECK (initial_reading IS NULL OR length(initial_reading) > 0),
  CHECK (effective_to IS NULL OR effective_from < effective_to),
  PRIMARY KEY (measurement_definition_id, meter_id, effective_from)
);

CREATE TABLE assignment_review_flags (
  measurement_definition_id TEXT NOT NULL,
  meter_id TEXT NOT NULL,
  assignment_effective_from TEXT NOT NULL,
  reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
  created_at TEXT NOT NULL,
  FOREIGN KEY (measurement_definition_id, meter_id, assignment_effective_from)
    REFERENCES meter_assignments(measurement_definition_id, meter_id, effective_from),
  PRIMARY KEY (measurement_definition_id, meter_id, assignment_effective_from)
);

CREATE TABLE assignment_calculation_corrections (
  correction_id TEXT PRIMARY KEY,
  measurement_definition_id TEXT NOT NULL,
  meter_id TEXT NOT NULL,
  assignment_effective_from TEXT NOT NULL,
  old_multiplier TEXT NOT NULL CHECK (length(old_multiplier) > 0),
  old_rollover_value TEXT,
  new_multiplier TEXT NOT NULL CHECK (length(new_multiplier) > 0),
  new_rollover_value TEXT,
  staff_id TEXT NOT NULL CHECK (
    length(staff_id) = 36
    AND substr(staff_id, 9, 1) = '-'
    AND substr(staff_id, 14, 1) = '-'
    AND substr(staff_id, 19, 1) = '-'
    AND substr(staff_id, 24, 1) = '-'
    AND length(replace(staff_id, '-', '')) = 32
    AND staff_id NOT GLOB '*[^0-9a-f-]*'
  ),
  staff_name TEXT NOT NULL CHECK (length(trim(staff_name)) > 0),
  corrected_at TEXT NOT NULL,
  reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
  FOREIGN KEY (measurement_definition_id, meter_id, assignment_effective_from)
    REFERENCES meter_assignments(measurement_definition_id, meter_id, effective_from)
);
CREATE INDEX idx_assignment_calculation_corrections_assignment
  ON assignment_calculation_corrections(
    measurement_definition_id, meter_id, assignment_effective_from, corrected_at
  );

CREATE TABLE planned_readings (
  planned_reading_id TEXT PRIMARY KEY,
  measurement_definition_id TEXT NOT NULL
    REFERENCES measurement_definitions(measurement_definition_id),
  meter_id TEXT NOT NULL REFERENCES physical_meters(meter_id),
  location_id TEXT NOT NULL,
  business_date TEXT NOT NULL,
  release_date TEXT NOT NULL,
  reading_session TEXT NOT NULL,
  scheduled_at TEXT NOT NULL,
  task_state TEXT NOT NULL DEFAULT 'open' CHECK (
    task_state IN ('open','completed','auto_closed','superseded')
  ),
  closed_at TEXT,
  close_reason TEXT CHECK (
    close_reason IS NULL OR close_reason IN (
      'cutoff_elapsed','meter_replaced','schedule_recomposed','definition_deactivated'
    )
  ),
  superseded_by_planned_reading_id TEXT REFERENCES planned_readings(planned_reading_id)
);
CREATE INDEX idx_planned_readings_def_sched
  ON planned_readings(measurement_definition_id, scheduled_at, planned_reading_id);
CREATE INDEX idx_planned_readings_business_date ON planned_readings(business_date);
CREATE INDEX idx_planned_readings_release_date ON planned_readings(release_date);

CREATE TABLE reading_transactions (
  planned_reading_id TEXT PRIMARY KEY
    REFERENCES planned_readings(planned_reading_id),
  result_status TEXT NOT NULL CHECK (
    result_status IN ('measured','skipped','unreachable','meter_fault','replaced')
  ),
  recorded_at TEXT NOT NULL,
  client_updated_at TEXT NOT NULL,
  raw_reading TEXT,
  last_reading TEXT,
  usage_delta TEXT,
  structured_payload_json TEXT,
  device_id TEXT NOT NULL DEFAULT '',
  updated_by TEXT NOT NULL,
  signature TEXT NOT NULL,
  note TEXT,
  result_source TEXT NOT NULL CHECK (result_source IN ('mobile_html','manual')),
  arrival_sequence INTEGER NOT NULL DEFAULT 1,
  linked_source_planned_reading_id TEXT REFERENCES planned_readings(planned_reading_id),
  CHECK (
    linked_source_planned_reading_id IS NULL
    OR linked_source_planned_reading_id <> planned_reading_id
  )
);

CREATE TABLE replacement_events (
  replacement_event_id TEXT PRIMARY KEY,
  location_id TEXT NOT NULL,
  old_meter_id TEXT NOT NULL REFERENCES physical_meters(meter_id),
  new_meter_id TEXT NOT NULL REFERENCES physical_meters(meter_id),
  replaced_at TEXT NOT NULL,
  old_final_reading TEXT,
  new_initial_reading TEXT,
  client_updated_at TEXT NOT NULL,
  updated_by TEXT NOT NULL,
  note TEXT,
  arrival_sequence INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX idx_replacement_events_location ON replacement_events(location_id);

CREATE TABLE replacement_boundaries (
  replacement_event_id TEXT NOT NULL REFERENCES replacement_events(replacement_event_id),
  measurement_definition_id TEXT NOT NULL
    REFERENCES measurement_definitions(measurement_definition_id),
  location_id TEXT NOT NULL,
  business_date TEXT NOT NULL,
  old_meter_id TEXT NOT NULL REFERENCES physical_meters(meter_id),
  new_meter_id TEXT NOT NULL REFERENCES physical_meters(meter_id),
  replaced_at TEXT NOT NULL,
  old_assignment_effective_from TEXT NOT NULL,
  new_assignment_effective_from TEXT NOT NULL,
  previous_measured_reading TEXT,
  previous_measured_planned_reading_id TEXT,
  old_final_reading TEXT,
  old_meter_usage_delta TEXT,
  new_initial_reading TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY (measurement_definition_id, old_meter_id, old_assignment_effective_from)
    REFERENCES meter_assignments(measurement_definition_id, meter_id, effective_from),
  FOREIGN KEY (measurement_definition_id, new_meter_id, new_assignment_effective_from)
    REFERENCES meter_assignments(measurement_definition_id, meter_id, effective_from),
  PRIMARY KEY (replacement_event_id, measurement_definition_id)
);

CREATE TABLE meter_app_settings (
  setting_key TEXT PRIMARY KEY,
  setting_value TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE aggregation_formulas (
  formula_id TEXT NOT NULL PRIMARY KEY,
  display_name TEXT NOT NULL CHECK (length(trim(display_name)) > 0),
  unit TEXT NOT NULL CHECK (length(trim(unit)) > 0),
  category TEXT NOT NULL CHECK (category IN ('electricity','gas','water','boiler','others')),
  cycle_group TEXT NOT NULL CHECK (cycle_group IN ('daily','weekly','monthly','every_two_months')),
  purpose TEXT NOT NULL CHECK (purpose IN ('operational','billing','audit')),
  decimal_places INTEGER CHECK (
    decimal_places IS NULL OR (typeof(decimal_places) = 'integer' AND decimal_places BETWEEN 0 AND 10)
  )
);

CREATE TABLE aggregation_formula_versions (
  formula_id TEXT NOT NULL REFERENCES aggregation_formulas(formula_id),
  effective_from_date TEXT NOT NULL CHECK (
    effective_from_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
  ),
  is_active INTEGER NOT NULL CHECK (is_active IN (0, 1)),
  is_initial INTEGER NOT NULL CHECK (is_initial IN (0, 1)),
  created_at TEXT NOT NULL,
  registered_business_date TEXT NOT NULL CHECK (
    registered_business_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
  ),
  PRIMARY KEY (formula_id, effective_from_date)
);
CREATE UNIQUE INDEX idx_aggregation_formula_initial
  ON aggregation_formula_versions(formula_id) WHERE is_initial = 1;

CREATE TABLE aggregation_formula_terms (
  formula_id TEXT NOT NULL,
  effective_from_date TEXT NOT NULL,
  measurement_definition_id TEXT NOT NULL
    REFERENCES measurement_definitions(measurement_definition_id),
  coefficient TEXT NOT NULL CHECK (
    length(coefficient) > 0
    AND coefficient GLOB '*[1-9]*'
    AND coefficient NOT GLOB '*[^0-9.-]*'
    AND instr(substr(coefficient, 2), '-') = 0
    AND substr(coefficient, 1, 1) != '.'
    AND substr(coefficient, 1, 2) != '-.'
    AND substr(coefficient, -1) != '.'
    AND length(coefficient) - length(replace(coefficient, '.', '')) <= 1
  ),
  sort_order INTEGER NOT NULL CHECK (typeof(sort_order) = 'integer' AND sort_order >= 0),
  FOREIGN KEY (formula_id, effective_from_date)
    REFERENCES aggregation_formula_versions(formula_id, effective_from_date),
  PRIMARY KEY (formula_id, effective_from_date, measurement_definition_id),
  UNIQUE (formula_id, effective_from_date, sort_order)
);
CREATE INDEX idx_aggregation_formula_terms_definition
  ON aggregation_formula_terms(measurement_definition_id);

CREATE TABLE reading_route_locations (
  location_id TEXT NOT NULL PRIMARY KEY CHECK (length(trim(location_id)) > 0),
  sort_order INTEGER NOT NULL UNIQUE CHECK (typeof(sort_order) = 'integer' AND sort_order >= 0)
);

CREATE TABLE reading_route_categories (
  location_id TEXT NOT NULL CHECK (length(trim(location_id)) > 0),
  category TEXT NOT NULL CHECK (category IN ('electricity','gas','water','boiler','others')),
  sort_order INTEGER NOT NULL CHECK (typeof(sort_order) = 'integer' AND sort_order >= 0),
  PRIMARY KEY (location_id, category),
  UNIQUE (location_id, sort_order)
);

CREATE TABLE reading_route_definitions (
  measurement_definition_id TEXT NOT NULL PRIMARY KEY
    REFERENCES measurement_definitions(measurement_definition_id),
  sort_order INTEGER NOT NULL CHECK (typeof(sort_order) = 'integer' AND sort_order >= 0)
);
