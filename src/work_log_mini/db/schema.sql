CREATE TABLE work_log_settings (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    max_photo_count INTEGER NOT NULL DEFAULT 10 CHECK (max_photo_count BETWEEN 1 AND 50)
);

CREATE TABLE weather_settings (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    available_time TEXT NOT NULL DEFAULT '06:00' CHECK (
        length(available_time) = 5
        AND available_time GLOB '[0-2][0-9]:[0-5][0-9]'
        AND substr(available_time, 1, 2) < '24'
    )
);

CREATE TABLE weather_stations (
    station_id TEXT PRIMARY KEY CHECK (
        length(station_id) = 36
        AND substr(station_id, 9, 1) = '-'
        AND substr(station_id, 14, 1) = '-'
        AND substr(station_id, 19, 1) = '-'
        AND substr(station_id, 24, 1) = '-'
        AND length(replace(station_id, '-', '')) = 32
        AND replace(station_id, '-', '') NOT GLOB '*[^0-9a-f]*'
    ),
    station_kind TEXT NOT NULL CHECK (station_kind IN ('s1', 'a1')),
    prec_no TEXT NOT NULL CHECK (
        length(prec_no) = 2 AND prec_no NOT GLOB '*[^0-9]*'
    ),
    block_no TEXT NOT NULL CHECK (
        length(block_no) BETWEEN 4 AND 5 AND block_no NOT GLOB '*[^0-9]*'
    ),
    jma_station_name TEXT NOT NULL CHECK (length(trim(jma_station_name)) > 0),
    display_name TEXT NOT NULL CHECK (length(trim(display_name)) > 0),
    observes_weather_day INTEGER NOT NULL CHECK (observes_weather_day IN (0, 1)),
    observes_weather_night INTEGER NOT NULL CHECK (observes_weather_night IN (0, 1)),
    observes_temperature_max INTEGER NOT NULL CHECK (observes_temperature_max IN (0, 1)),
    observes_temperature_min INTEGER NOT NULL CHECK (observes_temperature_min IN (0, 1)),
    observes_humidity_average INTEGER NOT NULL CHECK (observes_humidity_average IN (0, 1)),
    observes_humidity_minimum INTEGER NOT NULL CHECK (observes_humidity_minimum IN (0, 1)),
    confirmed_at TEXT NOT NULL,
    is_active INTEGER NOT NULL CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL,
    observes_precipitation_total INTEGER NOT NULL DEFAULT 0 CHECK (
        observes_precipitation_total IN (0, 1)
    ),
    observes_precipitation_max_1h INTEGER NOT NULL DEFAULT 0 CHECK (
        observes_precipitation_max_1h IN (0, 1)
    ),
    observes_temperature_average INTEGER NOT NULL DEFAULT 0 CHECK (
        observes_temperature_average IN (0, 1)
    ),
    CHECK (station_kind != 'a1' OR (observes_weather_day = 0 AND observes_weather_night = 0)),
    UNIQUE (station_kind, prec_no, block_no)
);

CREATE TABLE client_weather_stations (
    client_id TEXT PRIMARY KEY,
    summary_station_id TEXT REFERENCES weather_stations(station_id),
    measurement_station_id TEXT REFERENCES weather_stations(station_id),
    updated_at TEXT NOT NULL
);

CREATE TABLE client_weather_hidden_items (
    client_id TEXT NOT NULL,
    item_id TEXT NOT NULL CHECK (
        item_id IN (
            'weather_day', 'weather_night', 'precipitation_total', 'precipitation_max_1h',
            'temperature_max', 'temperature_average', 'temperature_min',
            'humidity_average', 'humidity_minimum'
        )
    ),
    PRIMARY KEY (client_id, item_id)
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
        reason IN (
            'journal_saved', 'incident_changed', 'meter_imported', 'shift_imported', 'weather_updated'
        )
    ),
    PRIMARY KEY (journal_id, revision)
);

CREATE TABLE journal_weather_items (
    journal_id TEXT NOT NULL REFERENCES journals(journal_id) ON DELETE CASCADE,
    item_id TEXT NOT NULL CHECK (
        item_id IN (
            'weather_day', 'weather_night', 'precipitation_total', 'precipitation_max_1h',
            'temperature_max', 'temperature_average', 'temperature_min',
            'humidity_average', 'humidity_minimum'
        )
    ),
    source TEXT NOT NULL CHECK (source IN ('fetched', 'manual')),
    value_json TEXT NOT NULL,
    station_id TEXT REFERENCES weather_stations(station_id),
    station_kind TEXT CHECK (station_kind IN ('s1', 'a1')),
    prec_no TEXT CHECK (
        prec_no IS NULL OR (length(prec_no) = 2 AND prec_no NOT GLOB '*[^0-9]*')
    ),
    block_no TEXT CHECK (
        block_no IS NULL OR (length(block_no) BETWEEN 4 AND 5 AND block_no NOT GLOB '*[^0-9]*')
    ),
    jma_station_name TEXT,
    observed_date TEXT CHECK (
        observed_date IS NULL OR (
            length(observed_date) = 10
            AND observed_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
        )
    ),
    retrieved_at TEXT,
    comparison_hash TEXT CHECK (
        comparison_hash IS NULL OR (
            length(comparison_hash) = 64 AND comparison_hash NOT GLOB '*[^0-9a-f]*'
        )
    ),
    CHECK (
        (source = 'fetched'
            AND station_id IS NOT NULL AND station_kind IS NOT NULL
            AND prec_no IS NOT NULL AND block_no IS NOT NULL
            AND jma_station_name IS NOT NULL AND length(trim(jma_station_name)) > 0
            AND observed_date IS NOT NULL AND retrieved_at IS NOT NULL
            AND comparison_hash IS NOT NULL)
        OR
        (source = 'manual'
            AND station_id IS NULL AND station_kind IS NULL
            AND prec_no IS NULL AND block_no IS NULL AND jma_station_name IS NULL
            AND observed_date IS NULL AND retrieved_at IS NULL AND comparison_hash IS NULL)
    ),
    CHECK (item_id NOT IN ('weather_day', 'weather_night') OR station_kind != 'a1'),
    PRIMARY KEY (journal_id, item_id)
);

CREATE TABLE journal_weather_item_reviews (
    journal_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    review_number INTEGER NOT NULL CHECK (review_number >= 1),
    selection TEXT NOT NULL CHECK (selection IN ('kept', 'updated')),
    comparison_state TEXT NOT NULL CHECK (comparison_state IN ('match', 'changed')),
    reviewed_snapshot_hash TEXT NOT NULL CHECK (
        length(reviewed_snapshot_hash) = 64
        AND reviewed_snapshot_hash NOT GLOB '*[^0-9a-f]*'
    ),
    reviewed_latest_hash TEXT NOT NULL CHECK (
        length(reviewed_latest_hash) = 64
        AND reviewed_latest_hash NOT GLOB '*[^0-9a-f]*'
    ),
    staff_id TEXT NOT NULL,
    staff_name TEXT NOT NULL CHECK (length(trim(staff_name)) > 0),
    reviewed_at TEXT NOT NULL,
    PRIMARY KEY (journal_id, item_id, review_number),
    FOREIGN KEY (journal_id, item_id)
        REFERENCES journal_weather_items(journal_id, item_id) ON DELETE CASCADE
);

CREATE TABLE journal_weather_fetch_attempts (
    journal_id TEXT NOT NULL REFERENCES journals(journal_id) ON DELETE CASCADE,
    station_role TEXT NOT NULL CHECK (station_role IN ('summary', 'measurement')),
    result TEXT NOT NULL CHECK (result IN ('pending_unpublished', 'failed')),
    reason_code TEXT NOT NULL CHECK (length(trim(reason_code)) > 0),
    attempted_at TEXT NOT NULL,
    PRIMARY KEY (journal_id, station_role)
);

CREATE TABLE journal_weather_hidden_items (
    journal_id TEXT NOT NULL REFERENCES journals(journal_id) ON DELETE CASCADE,
    item_id TEXT NOT NULL CHECK (
        item_id IN (
            'weather_day', 'weather_night', 'precipitation_total', 'precipitation_max_1h',
            'temperature_max', 'temperature_average', 'temperature_min',
            'humidity_average', 'humidity_minimum'
        )
    ),
    PRIMARY KEY (journal_id, item_id)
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

CREATE TABLE journal_exports (
    export_id TEXT PRIMARY KEY CHECK (
        length(export_id) = 36
        AND substr(export_id, 9, 1) = '-'
        AND substr(export_id, 14, 1) = '-'
        AND substr(export_id, 19, 1) = '-'
        AND substr(export_id, 24, 1) = '-'
        AND length(replace(export_id, '-', '')) = 32
        AND replace(export_id, '-', '') NOT GLOB '*[^0-9a-f]*'
    ),
    client_id TEXT NOT NULL,
    export_type TEXT NOT NULL CHECK (
        export_type IN ('daily_html', 'daily_pdf', 'monthly_pdf')
    ),
    period_start_date TEXT NOT NULL CHECK (
        length(period_start_date) = 10
        AND period_start_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    ),
    period_end_date TEXT NOT NULL CHECK (
        length(period_end_date) = 10
        AND period_end_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
        AND period_start_date <= period_end_date
    ),
    exported_at TEXT NOT NULL,
    exported_by_staff_id TEXT NOT NULL,
    exported_by_name TEXT NOT NULL CHECK (length(trim(exported_by_name)) > 0),
    file_name TEXT NOT NULL CHECK (
        length(trim(file_name)) > 0
        AND instr(file_name, '/') = 0
        AND instr(file_name, char(92)) = 0
    ),
    byte_count INTEGER NOT NULL CHECK (byte_count > 0),
    sha256 TEXT NOT NULL CHECK (
        length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    page_count INTEGER,
    warnings_json TEXT NOT NULL CHECK (
        json_valid(warnings_json) AND json_type(warnings_json) = 'array'
    ),
    CHECK (
        (export_type = 'daily_html' AND period_start_date = period_end_date
            AND page_count IS NULL)
        OR
        (export_type = 'daily_pdf' AND period_start_date = period_end_date
            AND page_count IS NOT NULL AND page_count >= 1)
        OR
        (export_type = 'monthly_pdf'
            AND substr(period_start_date, 1, 7) = substr(period_end_date, 1, 7)
            AND substr(period_start_date, 9, 2) = '01'
            AND page_count IS NOT NULL AND page_count >= 1)
    )
);

CREATE TABLE journal_export_entries (
    export_id TEXT NOT NULL REFERENCES journal_exports(export_id),
    journal_id TEXT NOT NULL,
    business_date TEXT NOT NULL CHECK (
        length(business_date) = 10
        AND business_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    ),
    revision INTEGER NOT NULL CHECK (revision >= 1),
    content_hash TEXT NOT NULL CHECK (
        length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'
    ),
    PRIMARY KEY (export_id, journal_id),
    FOREIGN KEY (journal_id, revision)
        REFERENCES journal_revisions(journal_id, revision)
);

CREATE TABLE journal_export_photos (
    export_id TEXT NOT NULL,
    journal_id TEXT NOT NULL,
    incident_id TEXT NOT NULL,
    photo_id TEXT NOT NULL,
    display_order INTEGER NOT NULL CHECK (display_order >= 0),
    source_sha256 TEXT NOT NULL CHECK (
        length(source_sha256) = 64 AND source_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    output_sha256 TEXT NOT NULL CHECK (
        length(output_sha256) = 64 AND output_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    PRIMARY KEY (export_id, journal_id, incident_id, photo_id),
    FOREIGN KEY (export_id, journal_id)
        REFERENCES journal_export_entries(export_id, journal_id)
);

CREATE INDEX journal_export_entries_journal_revision
    ON journal_export_entries(journal_id, revision);

CREATE UNIQUE INDEX journals_journal_client ON journals(journal_id, client_id);
CREATE UNIQUE INDEX journal_exports_export_type ON journal_exports(export_id, export_type);

CREATE TABLE client_mail_recipients (
    recipient_id TEXT PRIMARY KEY CHECK (
        length(recipient_id) = 36
        AND substr(recipient_id, 9, 1) = '-'
        AND substr(recipient_id, 14, 1) = '-'
        AND substr(recipient_id, 19, 1) = '-'
        AND substr(recipient_id, 24, 1) = '-'
        AND length(replace(recipient_id, '-', '')) = 32
        AND replace(recipient_id, '-', '') NOT GLOB '*[^0-9a-f]*'
    ),
    client_id TEXT NOT NULL,
    recipient_type TEXT NOT NULL CHECK (recipient_type IN ('to', 'cc', 'bcc')),
    address TEXT NOT NULL CHECK (
        length(address) BETWEEN 3 AND 254
        AND instr(address, char(0)) = 0
        AND address NOT GLOB '*[^!-~]*'
        AND length(address) - length(replace(address, '@', '')) = 1
        AND instr(address, '@') BETWEEN 2 AND 65
        AND instr(substr(address, instr(address, '@') + 1), '.') > 0
        AND substr(address, -1) != '.'
        AND substr(address, 1, 1) != '.'
        AND substr(address, instr(address, '@') - 1, 1) != '.'
        AND substr(address, instr(address, '@') + 1, 1) != '.'
        AND instr(address, '..') = 0
        AND instr(address, ',') = 0 AND instr(address, ';') = 0
        AND instr(address, '<') = 0 AND instr(address, '>') = 0
        AND instr(address, '"') = 0 AND instr(address, char(39)) = 0
        AND instr(address, '(') = 0 AND instr(address, ')') = 0
        AND instr(address, '[') = 0 AND instr(address, ']') = 0
        AND instr(address, char(92)) = 0
    ),
    display_name TEXT NOT NULL DEFAULT '' CHECK (
        length(display_name) <= 100
        AND instr(display_name, char(0)) = 0
        AND instr(display_name, char(8232)) = 0 AND instr(display_name, char(8233)) = 0
        AND display_name NOT GLOB '*[' || char(1) || '-' || char(31)
            || char(127) || '-' || char(159) || ']*'
    ),
    display_order INTEGER NOT NULL CHECK (display_order >= 0),
    state TEXT NOT NULL CHECK (state IN ('active', 'inactive', 'deleted')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (recipient_id, client_id)
);

CREATE UNIQUE INDEX client_mail_recipients_address
    ON client_mail_recipients(client_id, lower(address)) WHERE state != 'deleted';
CREATE UNIQUE INDEX client_mail_recipients_order
    ON client_mail_recipients(client_id, display_order) WHERE state != 'deleted';

CREATE TABLE client_mail_templates (
    client_id TEXT PRIMARY KEY,
    subject_template TEXT NOT NULL,
    body_template TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by_staff_id TEXT NOT NULL,
    updated_by_name TEXT NOT NULL CHECK (length(trim(updated_by_name)) > 0)
);

CREATE TABLE mail_dispatches (
    dispatch_id TEXT PRIMARY KEY CHECK (
        length(dispatch_id) = 36
        AND substr(dispatch_id, 9, 1) = '-'
        AND substr(dispatch_id, 14, 1) = '-'
        AND substr(dispatch_id, 19, 1) = '-'
        AND substr(dispatch_id, 24, 1) = '-'
        AND length(replace(dispatch_id, '-', '')) = 32
        AND replace(dispatch_id, '-', '') NOT GLOB '*[^0-9a-f]*'
    ),
    client_id TEXT NOT NULL,
    journal_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    content_hash TEXT NOT NULL CHECK (
        length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'
    ),
    export_id TEXT NOT NULL UNIQUE,
    export_type TEXT NOT NULL CHECK (export_type = 'daily_pdf'),
    pdf_sha256 TEXT NOT NULL CHECK (
        length(pdf_sha256) = 64 AND pdf_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    pdf_byte_count INTEGER NOT NULL CHECK (pdf_byte_count > 0),
    attachment_name TEXT NOT NULL CHECK (
        length(trim(attachment_name)) > 0
        AND instr(attachment_name, '/') = 0 AND instr(attachment_name, char(92)) = 0
    ),
    dispatched_by_staff_id TEXT NOT NULL,
    dispatched_by_name TEXT NOT NULL CHECK (length(trim(dispatched_by_name)) > 0),
    sender_address TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    subject_replaced INTEGER NOT NULL CHECK (subject_replaced IN (0, 1)),
    body_method TEXT NOT NULL CHECK (body_method IN ('message_file', 'manual_copy')),
    transport TEXT NOT NULL CHECK (transport = 'thunderbird'),
    created_at TEXT NOT NULL,
    state TEXT NOT NULL CHECK (
        state IN ('composing', 'launch_requested', 'launch_failed', 'sent_confirmed', 'not_sent')
    ),
    launch_requested_at TEXT,
    launch_failure TEXT,
    confirmed_by_staff_id TEXT,
    confirmed_by_name TEXT,
    confirmed_at TEXT,
    files_deleted_at TEXT,
    CHECK (
        (state = 'composing' AND launch_requested_at IS NULL AND launch_failure IS NULL
            AND confirmed_by_staff_id IS NULL AND confirmed_by_name IS NULL
            AND confirmed_at IS NULL AND files_deleted_at IS NULL)
        OR
        (state = 'launch_requested' AND launch_requested_at IS NOT NULL AND launch_failure IS NULL
            AND confirmed_by_staff_id IS NULL AND confirmed_by_name IS NULL
            AND confirmed_at IS NULL AND files_deleted_at IS NULL)
        OR
        (state = 'launch_failed' AND launch_requested_at IS NULL AND launch_failure IS NOT NULL
            AND launch_failure IN (
            'executable_missing', 'profile_unavailable', 'identity_mismatch',
            'invalid_arguments', 'process_error', 'abnormal_exit'
        ) AND confirmed_by_staff_id IS NULL
            AND confirmed_by_name IS NULL AND confirmed_at IS NULL)
        OR
        (state IN ('sent_confirmed', 'not_sent') AND launch_failure IS NULL
            AND confirmed_by_staff_id IS NOT NULL AND confirmed_by_name IS NOT NULL
            AND length(trim(confirmed_by_name)) > 0 AND confirmed_at IS NOT NULL)
    ),
    UNIQUE (dispatch_id, client_id),
    FOREIGN KEY (journal_id, client_id) REFERENCES journals(journal_id, client_id),
    FOREIGN KEY (journal_id, revision) REFERENCES journal_revisions(journal_id, revision),
    FOREIGN KEY (export_id, export_type) REFERENCES journal_exports(export_id, export_type),
    FOREIGN KEY (export_id, journal_id) REFERENCES journal_export_entries(export_id, journal_id)
);

CREATE TABLE mail_dispatch_recipients (
    dispatch_id TEXT NOT NULL,
    recipient_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    recipient_type TEXT NOT NULL CHECK (recipient_type IN ('to', 'cc', 'bcc')),
    address TEXT NOT NULL,
    display_name TEXT NOT NULL,
    display_order INTEGER NOT NULL CHECK (display_order >= 0),
    PRIMARY KEY (dispatch_id, recipient_id),
    FOREIGN KEY (dispatch_id, client_id) REFERENCES mail_dispatches(dispatch_id, client_id),
    FOREIGN KEY (recipient_id, client_id)
        REFERENCES client_mail_recipients(recipient_id, client_id)
);

CREATE TABLE client_shift_settings (
    client_id TEXT PRIMARY KEY,
    include_in_daily_report INTEGER NOT NULL CHECK (include_in_daily_report IN (0, 1)),
    updated_at TEXT NOT NULL
);

CREATE TABLE journal_shift_snapshots (
    journal_id TEXT PRIMARY KEY REFERENCES journals(journal_id) ON DELETE CASCADE,
    source_application TEXT NOT NULL CHECK (source_application = 'shift'),
    source_schema_version INTEGER NOT NULL CHECK (source_schema_version >= 1),
    source_api_version INTEGER NOT NULL CHECK (source_api_version >= 1),
    status TEXT NOT NULL CHECK (status IN ('confirmed', 'unconfirmed')),
    target_month TEXT NOT NULL CHECK (
        length(target_month) = 7
        AND target_month GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]'
        AND substr(target_month, 6, 2) BETWEEN '01' AND '12'
    ),
    shift_month_id TEXT,
    version INTEGER CHECK (version IS NULL OR version >= 1),
    confirmed_at TEXT,
    unconfirmed_reason TEXT CHECK (
        unconfirmed_reason IS NULL OR unconfirmed_reason IN ('no_month', 'preparing', 'drafting')
    ),
    value_json TEXT NOT NULL,
    daily_content_hash TEXT NOT NULL CHECK (
        length(daily_content_hash) = 64 AND daily_content_hash NOT GLOB '*[^0-9a-f]*'
    ),
    retrieved_at TEXT NOT NULL,
    CHECK (
        (status = 'confirmed' AND shift_month_id IS NOT NULL AND version IS NOT NULL
            AND confirmed_at IS NOT NULL AND unconfirmed_reason IS NULL)
        OR
        (status = 'unconfirmed' AND version IS NULL AND confirmed_at IS NULL
            AND unconfirmed_reason IS NOT NULL)
    ),
    CHECK (
        (unconfirmed_reason = 'no_month' AND shift_month_id IS NULL)
        OR (unconfirmed_reason IN ('preparing', 'drafting') AND shift_month_id IS NOT NULL)
        OR (status = 'confirmed' AND shift_month_id IS NOT NULL)
    )
);

CREATE TABLE journal_shift_reviews (
    journal_id TEXT NOT NULL REFERENCES journal_shift_snapshots(journal_id) ON DELETE CASCADE,
    review_number INTEGER NOT NULL CHECK (review_number >= 1),
    selection TEXT NOT NULL CHECK (selection IN ('kept', 'updated')),
    comparison_state TEXT NOT NULL CHECK (comparison_state IN ('match', 'changed')),
    reviewed_snapshot_hash TEXT NOT NULL CHECK (
        length(reviewed_snapshot_hash) = 64
        AND reviewed_snapshot_hash NOT GLOB '*[^0-9a-f]*'
    ),
    reviewed_latest_hash TEXT NOT NULL CHECK (
        length(reviewed_latest_hash) = 64
        AND reviewed_latest_hash NOT GLOB '*[^0-9a-f]*'
    ),
    staff_id TEXT NOT NULL,
    staff_name TEXT NOT NULL CHECK (length(trim(staff_name)) > 0),
    reviewed_at TEXT NOT NULL,
    PRIMARY KEY (journal_id, review_number)
);

CREATE TABLE journal_shift_auto_import_opt_outs (
    journal_id TEXT PRIMARY KEY
        REFERENCES journal_shift_snapshots(journal_id) ON DELETE CASCADE,
    recorded_at TEXT NOT NULL
);

PRAGMA user_version = 8;
