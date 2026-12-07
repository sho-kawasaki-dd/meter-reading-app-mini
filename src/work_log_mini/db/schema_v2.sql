CREATE TABLE work_log_settings (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    max_photo_count INTEGER NOT NULL DEFAULT 10 CHECK (max_photo_count BETWEEN 1 AND 50)
);

CREATE TABLE client_template_fields (
    field_id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    label TEXT NOT NULL CHECK (length(trim(label)) > 0),
    input_type TEXT NOT NULL CHECK (input_type IN ('time', 'text', 'number')),
    display_order INTEGER NOT NULL CHECK (display_order >= 0),
    UNIQUE (client_id, display_order)
);

CREATE TABLE journals (
    journal_id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    business_date TEXT NOT NULL CHECK (
        length(business_date) = 10
        AND business_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    ),
    revision INTEGER NOT NULL CHECK (revision >= 1),
    content_hash TEXT NOT NULL CHECK (
        length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'
    ),
    content_hash_version INTEGER NOT NULL CHECK (content_hash_version = 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by_staff_id TEXT NOT NULL,
    updated_by_name TEXT NOT NULL CHECK (length(trim(updated_by_name)) > 0),
    UNIQUE (client_id, business_date)
);

CREATE TABLE journal_fields (
    journal_id TEXT NOT NULL REFERENCES journals(journal_id) ON DELETE CASCADE,
    field_id TEXT NOT NULL,
    label TEXT NOT NULL CHECK (length(trim(label)) > 0),
    input_type TEXT NOT NULL CHECK (input_type IN ('time', 'text', 'number')),
    display_order INTEGER NOT NULL CHECK (display_order >= 0),
    value TEXT,
    note TEXT,
    PRIMARY KEY (journal_id, field_id),
    UNIQUE (journal_id, display_order)
);

CREATE TABLE journal_revisions (
    journal_id TEXT NOT NULL REFERENCES journals(journal_id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    saved_at TEXT NOT NULL,
    saved_by_staff_id TEXT NOT NULL,
    saved_by_name TEXT NOT NULL CHECK (length(trim(saved_by_name)) > 0),
    content_hash TEXT NOT NULL CHECK (
        length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'
    ),
    content_hash_version INTEGER NOT NULL CHECK (content_hash_version = 1),
    reason TEXT NOT NULL CHECK (
        reason IN ('journal_saved', 'incident_changed', 'meter_imported')
    ),
    PRIMARY KEY (journal_id, revision)
);

CREATE TABLE incidents (
    incident_id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    content TEXT NOT NULL CHECK (length(trim(content)) > 0),
    created_order INTEGER NOT NULL CHECK (created_order >= 1),
    saved_by_staff_id TEXT NOT NULL,
    saved_by_name TEXT NOT NULL CHECK (length(trim(saved_by_name)) > 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (starts_at < ends_at),
    UNIQUE (client_id, created_order)
);

CREATE TABLE incident_staff (
    incident_id TEXT NOT NULL REFERENCES incidents(incident_id) ON DELETE CASCADE,
    staff_id TEXT NOT NULL,
    staff_name TEXT NOT NULL CHECK (length(trim(staff_name)) > 0),
    display_order INTEGER NOT NULL CHECK (display_order >= 0),
    PRIMARY KEY (incident_id, staff_id),
    UNIQUE (incident_id, display_order)
);

CREATE TABLE incident_photos (
    photo_id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL REFERENCES incidents(incident_id) ON DELETE CASCADE,
    image_data BLOB NOT NULL,
    image_format TEXT NOT NULL CHECK (image_format = 'jpeg'),
    width INTEGER NOT NULL CHECK (width > 0),
    height INTEGER NOT NULL CHECK (height > 0),
    byte_count INTEGER NOT NULL CHECK (byte_count > 0),
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
    original_filename TEXT NOT NULL,
    captured_at TEXT,
    description TEXT NOT NULL DEFAULT '',
    include_in_submission INTEGER NOT NULL CHECK (include_in_submission IN (0, 1)),
    display_order INTEGER NOT NULL CHECK (display_order >= 0),
    UNIQUE (incident_id, display_order)
);

CREATE TABLE handover_notes (
    note_id TEXT PRIMARY KEY,
    content TEXT NOT NULL CHECK (length(trim(content)) > 0),
    due_date TEXT,
    state TEXT NOT NULL CHECK (state IN ('open', 'completed', 'deleted')),
    content_version INTEGER NOT NULL CHECK (content_version >= 1),
    created_by_staff_id TEXT NOT NULL,
    created_by_name TEXT NOT NULL CHECK (length(trim(created_by_name)) > 0),
    created_at TEXT NOT NULL,
    completed_by_staff_id TEXT,
    completed_by_name TEXT,
    completed_at TEXT,
    deleted_by_staff_id TEXT,
    deleted_by_name TEXT,
    deleted_at TEXT,
    CHECK (
        (state = 'completed' AND completed_by_staff_id IS NOT NULL
            AND completed_by_name IS NOT NULL AND completed_at IS NOT NULL)
        OR (state != 'completed' AND completed_by_staff_id IS NULL
            AND completed_by_name IS NULL AND completed_at IS NULL)
    ),
    CHECK (
        (state = 'deleted' AND deleted_by_staff_id IS NOT NULL
            AND deleted_by_name IS NOT NULL AND deleted_at IS NOT NULL)
        OR (state != 'deleted' AND deleted_by_staff_id IS NULL
            AND deleted_by_name IS NULL AND deleted_at IS NULL)
    )
);

CREATE TABLE handover_note_history (
    note_id TEXT NOT NULL REFERENCES handover_notes(note_id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    content TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('open', 'completed', 'deleted')),
    due_date TEXT,
    changed_by_staff_id TEXT NOT NULL,
    changed_by_name TEXT NOT NULL CHECK (length(trim(changed_by_name)) > 0),
    changed_at TEXT NOT NULL,
    PRIMARY KEY (note_id, revision)
);

CREATE TABLE handover_note_reads (
    note_id TEXT NOT NULL REFERENCES handover_notes(note_id) ON DELETE CASCADE,
    staff_id TEXT NOT NULL,
    read_content_version INTEGER NOT NULL CHECK (read_content_version >= 1),
    read_at TEXT NOT NULL,
    PRIMARY KEY (note_id, staff_id)
);

CREATE TABLE client_meter_permissions (
    client_id TEXT NOT NULL,
    source_series_id TEXT NOT NULL,
    measurement_definition_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (client_id, source_series_id, measurement_definition_id)
);

CREATE TABLE client_meter_items (
    item_id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    source_series_id TEXT NOT NULL,
    target_type TEXT NOT NULL CHECK (target_type IN ('definition', 'formula')),
    target_id TEXT NOT NULL,
    value_kind TEXT NOT NULL CHECK (
        value_kind IN ('period_total', 'daily_usage', 'day_readings', 'period_max', 'period_min')
    ),
    show_on_reading_days_only INTEGER NOT NULL CHECK (show_on_reading_days_only IN (0, 1)),
    label TEXT NOT NULL CHECK (length(trim(label)) > 0),
    display_order INTEGER NOT NULL CHECK (display_order >= 0),
    CHECK (
        (target_type = 'definition')
        OR (target_type = 'formula' AND value_kind IN ('period_total', 'daily_usage'))
    ),
    UNIQUE (client_id, display_order),
    UNIQUE (client_id, source_series_id, target_type, target_id, value_kind)
);

CREATE TABLE journal_meter_items (
    journal_meter_item_id TEXT PRIMARY KEY,
    journal_id TEXT NOT NULL REFERENCES journals(journal_id) ON DELETE CASCADE,
    client_meter_item_id TEXT NOT NULL,
    display_order INTEGER NOT NULL CHECK (display_order >= 0),
    label TEXT NOT NULL CHECK (length(trim(label)) > 0),
    value_kind TEXT NOT NULL CHECK (
        value_kind IN ('period_total', 'daily_usage', 'day_readings', 'period_max', 'period_min')
    ),
    target_type TEXT NOT NULL CHECK (target_type IN ('definition', 'formula')),
    target_id TEXT NOT NULL,
    purpose TEXT NOT NULL CHECK (purpose IN ('operational', 'billing', 'audit')),
    show_on_reading_days_only INTEGER NOT NULL CHECK (show_on_reading_days_only IN (0, 1)),
    source_application TEXT NOT NULL CHECK (source_application = 'meter-reading'),
    source_series_id TEXT NOT NULL,
    source_schema_version INTEGER NOT NULL CHECK (source_schema_version >= 1),
    source_api_version INTEGER NOT NULL CHECK (source_api_version >= 1),
    period_start_date TEXT NOT NULL CHECK (
        length(period_start_date) = 10
        AND period_start_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    ),
    period_end_date TEXT NOT NULL CHECK (
        length(period_end_date) = 10
        AND period_end_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    ),
    retrieved_at TEXT NOT NULL,
    value_json TEXT NOT NULL,
    comparison_hash TEXT NOT NULL CHECK (
        length(comparison_hash) = 64 AND comparison_hash NOT GLOB '*[^0-9a-f]*'
    ),
    CHECK (
        (target_type = 'definition')
        OR (target_type = 'formula' AND value_kind IN ('period_total', 'daily_usage'))
    ),
    CHECK (period_start_date < period_end_date),
    UNIQUE (journal_id, display_order),
    UNIQUE (journal_id, source_series_id, target_type, target_id, value_kind)
);

CREATE TABLE journal_meter_item_sources (
    source_id TEXT PRIMARY KEY,
    journal_meter_item_id TEXT NOT NULL
        REFERENCES journal_meter_items(journal_meter_item_id) ON DELETE CASCADE,
    measurement_definition_id TEXT NOT NULL,
    formula_effective_from_date TEXT CHECK (
        formula_effective_from_date IS NULL
        OR (
            length(formula_effective_from_date) = 10
            AND formula_effective_from_date
                GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
        )
    ),
    UNIQUE (journal_meter_item_id, measurement_definition_id, formula_effective_from_date)
);

CREATE TABLE journal_meter_item_reviews (
    journal_meter_item_id TEXT NOT NULL
        REFERENCES journal_meter_items(journal_meter_item_id) ON DELETE CASCADE,
    review_number INTEGER NOT NULL CHECK (review_number >= 1),
    selection TEXT NOT NULL CHECK (selection IN ('kept', 'updated')),
    comparison_state TEXT NOT NULL,
    reviewed_latest_hash TEXT CHECK (
        reviewed_latest_hash IS NULL
        OR (
            length(reviewed_latest_hash) = 64
            AND reviewed_latest_hash NOT GLOB '*[^0-9a-f]*'
        )
    ),
    staff_id TEXT NOT NULL,
    staff_name TEXT NOT NULL CHECK (length(trim(staff_name)) > 0),
    reviewed_at TEXT NOT NULL,
    PRIMARY KEY (journal_meter_item_id, review_number)
);

CREATE INDEX incidents_client_period ON incidents(client_id, starts_at, ends_at);
CREATE INDEX handover_notes_visible ON handover_notes(state, due_date, created_at);
PRAGMA user_version = 2;
