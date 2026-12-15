CREATE TABLE shift_settings (
    singleton INTEGER NOT NULL PRIMARY KEY CHECK (singleton = 1),
    fiscal_year_start_month INTEGER NOT NULL CHECK (fiscal_year_start_month BETWEEN 1 AND 12),
    week_start_day INTEGER NOT NULL CHECK (week_start_day BETWEEN 0 AND 6),
    accounting_method TEXT CHECK (accounting_method IN ('start_day', 'split')),
    legal_holiday_mode TEXT NOT NULL CHECK (legal_holiday_mode IN ('weekly_one', 'four_in_four_weeks')),
    four_week_start_date TEXT,
    conversion_unit TEXT NOT NULL CHECK (conversion_unit IN ('0.5', '1')),
    solver_time_limit_seconds INTEGER NOT NULL CHECK (solver_time_limit_seconds > 0),
    solver_worker_limit INTEGER NOT NULL CHECK (solver_worker_limit > 0),
    preference_weight_high INTEGER NOT NULL CHECK (preference_weight_high > 0),
    preference_weight_medium INTEGER NOT NULL CHECK (preference_weight_medium > 0),
    preference_weight_low INTEGER NOT NULL CHECK (preference_weight_low > 0),
    CHECK (legal_holiday_mode != 'four_in_four_weeks' OR four_week_start_date IS NOT NULL)
) STRICT;

CREATE TABLE employment_categories (
    employment_category_id TEXT NOT NULL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0 AND trim(name) = name),
    condition_type TEXT NOT NULL CHECK (condition_type IN ('regular', 'part')),
    display_order INTEGER NOT NULL,
    is_active INTEGER NOT NULL CHECK (is_active IN (0, 1))
) STRICT;

CREATE TABLE monthly_conditions (
    monthly_condition_id TEXT NOT NULL PRIMARY KEY,
    employment_category_id TEXT UNIQUE REFERENCES employment_categories(employment_category_id),
    shift_target_id TEXT UNIQUE REFERENCES shift_targets(shift_target_id),
    regular_hours_range_enabled INTEGER CHECK (regular_hours_range_enabled IN (0, 1)),
    regular_hours_min TEXT,
    regular_hours_max TEXT,
    regular_hours_target_enabled INTEGER CHECK (regular_hours_target_enabled IN (0, 1)),
    regular_hours_target TEXT,
    regular_hours_tolerance TEXT,
    regular_days_range_enabled INTEGER CHECK (regular_days_range_enabled IN (0, 1)),
    regular_days_min TEXT,
    regular_days_max TEXT,
    fixed_days_off_enabled INTEGER CHECK (fixed_days_off_enabled IN (0, 1)),
    fixed_days_off TEXT,
    days_off_source TEXT CHECK (days_off_source IN ('calendar', 'fixed')),
    hours_target_source TEXT CHECK (hours_target_source IN ('calendar', 'fixed')),
    condition_strength TEXT CHECK (condition_strength IN ('required', 'preferred')),
    public_work_auto_assignment INTEGER CHECK (public_work_auto_assignment IN (0, 1)),
    monthly_public_work_limit INTEGER CHECK (monthly_public_work_limit IS NULL OR monthly_public_work_limit >= 0),
    part_method TEXT CHECK (part_method IN ('regular', 'requested_days_only')),
    part_monthly_hours_limit TEXT,
    part_weekly_hours_limit TEXT,
    monthly_public_work_limit_mode TEXT CHECK (
        monthly_public_work_limit_mode IN ('inherit', 'unlimited', 'fixed')
    ),
    CHECK ((employment_category_id IS NOT NULL) != (shift_target_id IS NOT NULL))
) STRICT;

CREATE TABLE attributes (
    attribute_id TEXT NOT NULL PRIMARY KEY,
    attribute_type TEXT NOT NULL CHECK (attribute_type IN ('position', 'qualification', 'label')),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0 AND trim(name) = name),
    display_order INTEGER NOT NULL,
    is_active INTEGER NOT NULL CHECK (is_active IN (0, 1)),
    UNIQUE (attribute_type, name)
) STRICT;

CREATE TABLE shift_types (
    shift_type_id TEXT NOT NULL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0 AND trim(name) = name),
    abbreviation TEXT NOT NULL UNIQUE CHECK (length(abbreviation) BETWEEN 1 AND 2),
    category TEXT NOT NULL CHECK (category IN ('work', 'after_night', 'day_off', 'leave')),
    has_working_hours INTEGER NOT NULL CHECK (has_working_hours IN (0, 1)),
    start_time TEXT,
    end_time TEXT,
    ends_next_day INTEGER NOT NULL CHECK (ends_next_day IN (0, 1)),
    credited_hours_start TEXT,
    credited_hours_next_day TEXT NOT NULL DEFAULT '0',
    conversion_value TEXT NOT NULL,
    counts_consecutive_days INTEGER NOT NULL CHECK (counts_consecutive_days IN (0, 1)),
    counts_as_legal_holiday INTEGER NOT NULL CHECK (counts_as_legal_holiday IN (0, 1)),
    counts_as_day_off INTEGER NOT NULL CHECK (counts_as_day_off IN (0, 1)),
    counts_as_public_work INTEGER NOT NULL CHECK (counts_as_public_work IN (0, 1)),
    is_default_holiday INTEGER NOT NULL CHECK (is_default_holiday IN (0, 1)),
    fixed_preference INTEGER NOT NULL CHECK (fixed_preference IN (0, 1)),
    counts_for_staffing INTEGER NOT NULL CHECK (counts_for_staffing IN (0, 1)),
    show_in_daily_report INTEGER NOT NULL CHECK (show_in_daily_report IN (0, 1)),
    display_color TEXT NOT NULL,
    display_order INTEGER NOT NULL,
    is_active INTEGER NOT NULL CHECK (is_active IN (0, 1)),
    auto_assignable INTEGER NOT NULL DEFAULT 1 CHECK (auto_assignable IN (0, 1)),
    paid_leave_half_units INTEGER NOT NULL DEFAULT 0
        CHECK (paid_leave_half_units IN (0, 1, 2)),
    CHECK (
        (has_working_hours = 1 AND start_time IS NOT NULL AND end_time IS NOT NULL
            AND credited_hours_start IS NOT NULL)
        OR
        (has_working_hours = 0 AND start_time IS NULL AND end_time IS NULL
            AND ends_next_day = 0 AND credited_hours_next_day = '0')
        OR
        (has_working_hours = 1 AND start_time IS NULL AND end_time IS NULL
            AND credited_hours_start IS NULL)
    )
) STRICT;
CREATE UNIQUE INDEX one_active_default_holiday_shift_type
    ON shift_types(is_default_holiday) WHERE is_default_holiday = 1 AND is_active = 1;

CREATE TABLE shift_type_breaks (
    shift_type_break_id TEXT NOT NULL PRIMARY KEY,
    shift_type_id TEXT NOT NULL REFERENCES shift_types(shift_type_id),
    break_type TEXT NOT NULL CHECK (break_type IN ('break', 'nap')),
    start_time TEXT NOT NULL,
    start_next_day INTEGER NOT NULL CHECK (start_next_day IN (0, 1)),
    end_time TEXT NOT NULL,
    end_next_day INTEGER NOT NULL CHECK (end_next_day IN (0, 1)),
    counts_for_staffing INTEGER NOT NULL CHECK (counts_for_staffing IN (0, 1)),
    display_order INTEGER NOT NULL,
    CHECK (end_next_day >= start_next_day)
) STRICT;

CREATE TABLE shift_targets (
    shift_target_id TEXT NOT NULL PRIMARY KEY,
    staff_id TEXT NOT NULL UNIQUE,
    staff_name_snapshot TEXT NOT NULL CHECK (length(trim(staff_name_snapshot)) > 0),
    employment_category_id TEXT NOT NULL REFERENCES employment_categories(employment_category_id),
    employment_start_date TEXT,
    employment_end_date TEXT,
    display_order INTEGER NOT NULL,
    is_active INTEGER NOT NULL CHECK (is_active IN (0, 1)),
    CHECK (employment_start_date IS NULL OR employment_end_date IS NULL
        OR employment_start_date <= employment_end_date)
) STRICT;

CREATE TABLE shift_target_attributes (
    shift_target_id TEXT NOT NULL REFERENCES shift_targets(shift_target_id),
    attribute_id TEXT NOT NULL REFERENCES attributes(attribute_id),
    PRIMARY KEY (shift_target_id, attribute_id)
) STRICT;

CREATE TRIGGER one_position_per_shift_target_insert
BEFORE INSERT ON shift_target_attributes
WHEN (SELECT attribute_type FROM attributes WHERE attribute_id = NEW.attribute_id) = 'position'
 AND EXISTS (
    SELECT 1
    FROM shift_target_attributes existing
    JOIN attributes existing_attribute USING (attribute_id)
    WHERE existing.shift_target_id = NEW.shift_target_id
      AND existing_attribute.attribute_type = 'position'
 )
BEGIN
    SELECT RAISE(ABORT, 'shift target may have only one position');
END;

CREATE TRIGGER one_position_per_shift_target_update
BEFORE UPDATE OF shift_target_id, attribute_id ON shift_target_attributes
WHEN (SELECT attribute_type FROM attributes WHERE attribute_id = NEW.attribute_id) = 'position'
 AND EXISTS (
    SELECT 1
    FROM shift_target_attributes existing
    JOIN attributes existing_attribute USING (attribute_id)
    WHERE existing.shift_target_id = NEW.shift_target_id
      AND existing_attribute.attribute_type = 'position'
      AND existing.rowid != OLD.rowid
 )
BEGIN
    SELECT RAISE(ABORT, 'shift target may have only one position');
END;

CREATE TABLE shift_target_shift_types (
    shift_target_id TEXT NOT NULL REFERENCES shift_targets(shift_target_id),
    shift_type_id TEXT NOT NULL REFERENCES shift_types(shift_type_id),
    preference TEXT NOT NULL CHECK (preference IN ('preferred', 'normal', 'avoid')),
    PRIMARY KEY (shift_target_id, shift_type_id)
) STRICT;

CREATE TABLE shift_target_availability (
    availability_id TEXT NOT NULL PRIMARY KEY,
    shift_target_id TEXT NOT NULL REFERENCES shift_targets(shift_target_id),
    weekday INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    ends_next_day INTEGER NOT NULL CHECK (ends_next_day IN (0, 1)),
    display_order INTEGER NOT NULL
) STRICT;

CREATE TABLE day_types (
    day_type_id TEXT NOT NULL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0 AND trim(name) = name),
    display_order INTEGER NOT NULL,
    is_active INTEGER NOT NULL CHECK (is_active IN (0, 1))
) STRICT;

CREATE TABLE fiscal_years (
    fiscal_year_id TEXT NOT NULL PRIMARY KEY,
    identification_year INTEGER NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (start_date, end_date),
    CHECK (start_date <= end_date)
) STRICT;

CREATE TABLE calendar_weekday_rules (
    fiscal_year_id TEXT NOT NULL REFERENCES fiscal_years(fiscal_year_id),
    rule_type TEXT NOT NULL CHECK (rule_type IN ('weekday', 'holiday')),
    weekday INTEGER NOT NULL,
    day_type_id TEXT NOT NULL REFERENCES day_types(day_type_id),
    PRIMARY KEY (fiscal_year_id, rule_type, weekday),
    CHECK ((rule_type = 'weekday' AND weekday BETWEEN 0 AND 6)
        OR (rule_type = 'holiday' AND weekday = -1))
) STRICT;

CREATE TABLE calendar_days (
    calendar_day_id TEXT NOT NULL PRIMARY KEY,
    fiscal_year_id TEXT NOT NULL REFERENCES fiscal_years(fiscal_year_id),
    calendar_date TEXT NOT NULL UNIQUE,
    day_type_id TEXT NOT NULL REFERENCES day_types(day_type_id),
    is_holiday INTEGER NOT NULL CHECK (is_holiday IN (0, 1)),
    holiday_name TEXT,
    is_day_type_overridden INTEGER NOT NULL CHECK (is_day_type_overridden IN (0, 1))
) STRICT;

CREATE TABLE calendar_monthly_values (
    fiscal_year_id TEXT NOT NULL REFERENCES fiscal_years(fiscal_year_id),
    month INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    employment_category_id TEXT NOT NULL REFERENCES employment_categories(employment_category_id),
    prescribed_days_off INTEGER NOT NULL CHECK (prescribed_days_off >= 0),
    prescribed_work_hours TEXT NOT NULL,
    PRIMARY KEY (fiscal_year_id, month, employment_category_id)
) STRICT;

CREATE TABLE staffing_requirements (
    day_type_id TEXT NOT NULL REFERENCES day_types(day_type_id),
    interval_index INTEGER NOT NULL CHECK (interval_index BETWEEN 0 AND 47),
    minimum_staff INTEGER NOT NULL CHECK (minimum_staff BETWEEN 0 AND 99),
    maximum_staff INTEGER CHECK (maximum_staff BETWEEN minimum_staff AND 99),
    PRIMARY KEY (day_type_id, interval_index)
) STRICT;

CREATE TABLE staffing_attribute_requirements (
    day_type_id TEXT NOT NULL REFERENCES day_types(day_type_id),
    attribute_id TEXT NOT NULL REFERENCES attributes(attribute_id),
    interval_index INTEGER NOT NULL CHECK (interval_index BETWEEN 0 AND 47),
    minimum_staff INTEGER NOT NULL CHECK (minimum_staff BETWEEN 0 AND 99),
    PRIMARY KEY (day_type_id, attribute_id, interval_index)
) STRICT;

CREATE TABLE staffing_date_overrides (
    calendar_day_id TEXT NOT NULL PRIMARY KEY REFERENCES calendar_days(calendar_day_id),
    requirements_json TEXT NOT NULL
) STRICT;

CREATE TABLE staffing_date_attribute_overrides (
    calendar_day_id TEXT NOT NULL REFERENCES calendar_days(calendar_day_id),
    attribute_id TEXT NOT NULL REFERENCES attributes(attribute_id),
    requirements_json TEXT NOT NULL,
    PRIMARY KEY (calendar_day_id, attribute_id)
) STRICT;

CREATE TABLE support_slots (
    support_slot_id TEXT NOT NULL PRIMARY KEY,
    slot_date TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    staff_count INTEGER NOT NULL CHECK (staff_count BETWEEN 1 AND 99),
    source_name TEXT NOT NULL CHECK (length(trim(source_name)) > 0),
    staff_name TEXT,
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('unconfirmed', 'confirmed', 'cancelled')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (start_time < end_time)
) STRICT;

CREATE TABLE support_slot_attributes (
    support_slot_id TEXT NOT NULL REFERENCES support_slots(support_slot_id),
    attribute_id TEXT NOT NULL REFERENCES attributes(attribute_id),
    PRIMARY KEY (support_slot_id, attribute_id)
) STRICT;

CREATE TABLE constraint_rules (
    constraint_rule_id TEXT NOT NULL PRIMARY KEY,
    rule_type TEXT NOT NULL,
    target_scope TEXT NOT NULL CHECK (target_scope IN ('all', 'employment_category', 'attribute', 'individual')),
    target_id TEXT,
    strength TEXT NOT NULL CHECK (strength IN ('required', 'preferred')),
    priority INTEGER CHECK (priority BETWEEN 1 AND 3),
    is_active INTEGER NOT NULL CHECK (is_active IN (0, 1)),
    display_order INTEGER NOT NULL,
    argument_integer INTEGER,
    argument_decimal TEXT,
    CHECK ((strength = 'required' AND priority IS NULL)
        OR (strength = 'preferred' AND priority IS NOT NULL))
) STRICT;

CREATE TABLE constraint_rule_shift_types (
    constraint_rule_id TEXT NOT NULL REFERENCES constraint_rules(constraint_rule_id),
    shift_type_id TEXT NOT NULL REFERENCES shift_types(shift_type_id),
    role TEXT NOT NULL,
    PRIMARY KEY (constraint_rule_id, role, shift_type_id)
) STRICT;

CREATE TABLE constraint_rule_attributes (
    constraint_rule_id TEXT NOT NULL REFERENCES constraint_rules(constraint_rule_id),
    attribute_id TEXT NOT NULL REFERENCES attributes(attribute_id),
    role TEXT NOT NULL,
    PRIMARY KEY (constraint_rule_id, role, attribute_id)
) STRICT;

CREATE TABLE labor_law_warning_rules (
    rule_type TEXT NOT NULL PRIMARY KEY CHECK (
        rule_type IN ('variable_working_hours_total', 'weekly_legal_holiday', 'part_weekly_hours')
    ),
    is_active INTEGER NOT NULL CHECK (is_active IN (0, 1)),
    threshold_decimal TEXT
) STRICT;

CREATE TABLE shift_months (
    shift_month_id TEXT NOT NULL PRIMARY KEY,
    target_month TEXT NOT NULL UNIQUE CHECK (
        target_month GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]'
        AND substr(target_month, 6, 2) BETWEEN '01' AND '12'
    ),
    status TEXT NOT NULL CHECK (
        status IN ('preparing', 'drafting', 'confirmed', 'revising')
    ),
    snapshot_json TEXT NOT NULL,
    snapshot_format_version INTEGER NOT NULL CHECK (snapshot_format_version IN (1, 2, 3)),
    snapshot_sha256 TEXT NOT NULL CHECK (
        length(snapshot_sha256) = 64 AND snapshot_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    snapshot_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    drafting_started_at TEXT,
    revision_started_at TEXT,
    CHECK ((status = 'preparing' AND drafting_started_at IS NULL)
        OR (status != 'preparing' AND drafting_started_at IS NOT NULL)),
    CHECK ((status = 'revising' AND revision_started_at IS NOT NULL)
        OR (status != 'revising' AND revision_started_at IS NULL))
) STRICT;

CREATE TABLE shift_month_targets (
    shift_month_target_id TEXT NOT NULL PRIMARY KEY,
    shift_month_id TEXT NOT NULL REFERENCES shift_months(shift_month_id) ON DELETE CASCADE,
    shift_target_id TEXT NOT NULL REFERENCES shift_targets(shift_target_id),
    staff_id TEXT NOT NULL,
    staff_name_snapshot TEXT NOT NULL CHECK (length(trim(staff_name_snapshot)) > 0),
    display_order INTEGER NOT NULL CHECK (display_order >= 0),
    notes TEXT NOT NULL DEFAULT '',
    added_at TEXT NOT NULL,
    UNIQUE (shift_month_id, shift_target_id)
) STRICT;

CREATE TABLE shift_requests (
    shift_request_id TEXT NOT NULL PRIMARY KEY,
    shift_month_target_id TEXT NOT NULL REFERENCES shift_month_targets(shift_month_target_id) ON DELETE CASCADE,
    request_date TEXT NOT NULL,
    request_type TEXT NOT NULL CHECK (request_type IN (
        'fixed_leave', 'unavailable', 'part_available', 'day_off',
        'shift_type_want', 'shift_type_avoid'
    )),
    shift_type_id TEXT REFERENCES shift_types(shift_type_id),
    start_time TEXT,
    end_time TEXT,
    ends_next_day INTEGER NOT NULL CHECK (ends_next_day IN (0, 1)),
    priority TEXT CHECK (priority IN ('high', 'medium', 'low')),
    entered_by_staff_id TEXT NOT NULL,
    entered_by_name_snapshot TEXT NOT NULL CHECK (length(trim(entered_by_name_snapshot)) > 0),
    entered_at TEXT NOT NULL,
    CHECK ((request_type IN ('fixed_leave', 'shift_type_want', 'shift_type_avoid')
        AND shift_type_id IS NOT NULL)
        OR (request_type NOT IN ('fixed_leave', 'shift_type_want', 'shift_type_avoid')
        AND shift_type_id IS NULL)),
    CHECK ((request_type IN ('day_off', 'shift_type_want', 'shift_type_avoid')
        AND priority IS NOT NULL)
        OR (request_type NOT IN ('day_off', 'shift_type_want', 'shift_type_avoid')
        AND priority IS NULL)),
    CHECK ((request_type = 'unavailable' AND start_time IS NULL AND end_time IS NULL
            AND ends_next_day = 0)
        OR (request_type IN ('unavailable', 'part_available')
            AND start_time IS NOT NULL AND end_time IS NOT NULL)
        OR (request_type NOT IN ('unavailable', 'part_available')
            AND start_time IS NULL AND end_time IS NULL AND ends_next_day = 0))
) STRICT;

CREATE TABLE shift_assignments (
    shift_month_target_id TEXT NOT NULL REFERENCES shift_month_targets(shift_month_target_id) ON DELETE CASCADE,
    assignment_date TEXT NOT NULL,
    shift_type_id TEXT NOT NULL REFERENCES shift_types(shift_type_id),
    is_fixed INTEGER NOT NULL CHECK (is_fixed IN (0, 1)),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (shift_month_target_id, assignment_date)
) STRICT;

CREATE TABLE shift_objective_weights (
    objective_term TEXT NOT NULL PRIMARY KEY CHECK (objective_term IN (
        'staffing_shortage', 'changed_cells', 'public_work',
        'monthly_condition_deviation', 'soft_rule_violation',
        'day_off_preference_high', 'work_hour_balance_range',
        'day_off_preference_medium', 'day_off_preference_low',
        'shift_type_want_high', 'shift_type_want_medium', 'shift_type_want_low',
        'shift_type_avoid_high', 'shift_type_avoid_medium', 'shift_type_avoid_low',
        'shift_avoidance', 'staffing_excess'
    )),
    weight INTEGER NOT NULL CHECK (weight > 0)
) STRICT;

CREATE TABLE shift_generation_runs (
    generation_run_id TEXT NOT NULL PRIMARY KEY,
    shift_month_id TEXT NOT NULL REFERENCES shift_months(shift_month_id) ON DELETE CASCADE,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    input_sha256 TEXT NOT NULL CHECK (
        length(input_sha256) = 64 AND input_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    input_format_version INTEGER NOT NULL CHECK (input_format_version = 1),
    snapshot_sha256 TEXT NOT NULL CHECK (
        length(snapshot_sha256) = 64 AND snapshot_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    start_date TEXT NOT NULL,
    minimize_changes INTEGER NOT NULL CHECK (minimize_changes IN (0, 1)),
    time_limit_seconds INTEGER NOT NULL CHECK (time_limit_seconds > 0),
    configured_worker_count INTEGER NOT NULL CHECK (configured_worker_count > 0),
    worker_count INTEGER NOT NULL CHECK (worker_count > 0),
    random_seed INTEGER NOT NULL CHECK (random_seed >= 0),
    objective_weights_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('running', 'optimal', 'feasible', 'infeasible', 'unknown', 'error')
    ),
    stop_reason TEXT CHECK (stop_reason IN ('completed', 'time_limit', 'user_stop')),
    objective_value INTEGER CHECK (objective_value IS NULL OR objective_value >= 0),
    objective_breakdown_json TEXT,
    assignments_json TEXT,
    build_ms INTEGER CHECK (build_ms IS NULL OR build_ms >= 0),
    solve_ms INTEGER CHECK (solve_ms IS NULL OR solve_ms >= 0),
    changed_cells INTEGER CHECK (changed_cells IS NULL OR changed_cells >= 0),
    previous_month_confirmed INTEGER NOT NULL CHECK (previous_month_confirmed IN (0, 1)),
    evaluator_mismatch INTEGER CHECK (evaluator_mismatch IN (0, 1)),
    infeasibility_candidates_json TEXT,
    adoption_status TEXT NOT NULL CHECK (
        adoption_status IN ('pending', 'adopted', 'discarded', 'no_solution')
    ),
    adoption_decided_at TEXT,
    snapshot_json TEXT,
    CHECK (
        (status = 'running'
            AND finished_at IS NULL AND stop_reason IS NULL
            AND objective_value IS NULL AND objective_breakdown_json IS NULL
            AND assignments_json IS NULL
            AND build_ms IS NULL AND solve_ms IS NULL AND changed_cells IS NULL
            AND evaluator_mismatch IS NULL AND infeasibility_candidates_json IS NULL
            AND adoption_status = 'pending' AND adoption_decided_at IS NULL)
        OR
        (status IN ('optimal', 'feasible')
            AND finished_at IS NOT NULL AND stop_reason IS NOT NULL
            AND objective_value IS NOT NULL AND objective_breakdown_json IS NOT NULL
            AND assignments_json IS NOT NULL
            AND build_ms IS NOT NULL AND solve_ms IS NOT NULL AND changed_cells IS NOT NULL
            AND evaluator_mismatch IS NOT NULL
            AND adoption_status IN ('pending', 'adopted', 'discarded')
            AND ((adoption_status = 'pending' AND adoption_decided_at IS NULL)
                OR (adoption_status IN ('adopted', 'discarded')
                    AND adoption_decided_at IS NOT NULL)))
        OR
        (status IN ('infeasible', 'unknown')
            AND finished_at IS NOT NULL AND stop_reason IS NOT NULL
            AND objective_value IS NULL AND objective_breakdown_json IS NULL
            AND assignments_json IS NULL
            AND build_ms IS NOT NULL AND solve_ms IS NOT NULL AND changed_cells IS NULL
            AND evaluator_mismatch IS NULL AND adoption_status = 'no_solution'
            AND adoption_decided_at IS NULL
            AND (status = 'infeasible' OR infeasibility_candidates_json IS NULL))
        OR
        (status = 'error'
            AND finished_at IS NOT NULL
            AND (stop_reason IS NULL OR stop_reason IN ('completed', 'user_stop'))
            AND objective_value IS NULL AND objective_breakdown_json IS NULL
            AND assignments_json IS NULL
            AND changed_cells IS NULL
            AND evaluator_mismatch IS NULL AND adoption_status = 'no_solution'
            AND adoption_decided_at IS NULL)
    )
) STRICT;

CREATE INDEX shift_generation_runs_by_month
    ON shift_generation_runs(shift_month_id, started_at DESC, generation_run_id);

CREATE TABLE shift_month_versions (
    shift_month_id TEXT NOT NULL REFERENCES shift_months(shift_month_id) ON DELETE RESTRICT,
    version INTEGER NOT NULL CHECK (version >= 1),
    confirmed_at TEXT NOT NULL,
    confirmed_by_staff_id TEXT NOT NULL,
    confirmed_by_name_snapshot TEXT NOT NULL CHECK (length(trim(confirmed_by_name_snapshot)) > 0),
    change_reason TEXT,
    required_violation_reason TEXT,
    unconfirmed_support_reason TEXT,
    snapshot_sha256 TEXT NOT NULL CHECK (
        length(snapshot_sha256) = 64 AND snapshot_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    content_sha256 TEXT NOT NULL CHECK (
        length(content_sha256) = 64 AND content_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    evaluation_json TEXT NOT NULL,
    required_violation_count INTEGER NOT NULL CHECK (required_violation_count >= 0),
    warning_count INTEGER NOT NULL CHECK (warning_count >= 0),
    shortage_interval_count INTEGER NOT NULL CHECK (shortage_interval_count >= 0),
    previous_month_id TEXT,
    previous_version INTEGER,
    next_month_id TEXT,
    next_version INTEGER,
    PRIMARY KEY (shift_month_id, version),
    CHECK ((version = 1 AND change_reason IS NULL)
        OR (version > 1 AND change_reason IS NOT NULL
            AND length(trim(change_reason)) BETWEEN 1 AND 2000)),
    CHECK ((required_violation_count = 0 AND required_violation_reason IS NULL)
        OR (required_violation_count > 0 AND required_violation_reason IS NOT NULL
            AND length(trim(required_violation_reason)) BETWEEN 1 AND 2000)),
    CHECK ((previous_month_id IS NULL) = (previous_version IS NULL)),
    CHECK ((next_month_id IS NULL) = (next_version IS NULL)),
    FOREIGN KEY (previous_month_id, previous_version)
        REFERENCES shift_month_versions(shift_month_id, version) ON DELETE RESTRICT,
    FOREIGN KEY (next_month_id, next_version)
        REFERENCES shift_month_versions(shift_month_id, version) ON DELETE RESTRICT
) STRICT;

CREATE TABLE shift_version_targets (
    shift_month_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    shift_month_target_id TEXT NOT NULL,
    shift_target_id TEXT NOT NULL,
    staff_id TEXT NOT NULL,
    staff_name_snapshot TEXT NOT NULL CHECK (length(trim(staff_name_snapshot)) > 0),
    display_order INTEGER NOT NULL CHECK (display_order >= 0),
    PRIMARY KEY (shift_month_id, version, shift_month_target_id),
    UNIQUE (shift_month_id, version, shift_target_id),
    FOREIGN KEY (shift_month_id, version)
        REFERENCES shift_month_versions(shift_month_id, version) ON DELETE CASCADE,
    FOREIGN KEY (shift_month_target_id)
        REFERENCES shift_month_targets(shift_month_target_id) ON DELETE RESTRICT
) STRICT;

CREATE TABLE shift_version_assignments (
    shift_month_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    shift_month_target_id TEXT NOT NULL,
    assignment_date TEXT NOT NULL,
    shift_type_id TEXT NOT NULL,
    is_fixed INTEGER NOT NULL CHECK (is_fixed IN (0, 1)),
    PRIMARY KEY (shift_month_id, version, shift_month_target_id, assignment_date),
    FOREIGN KEY (shift_month_id, version, shift_month_target_id)
        REFERENCES shift_version_targets(
            shift_month_id, version, shift_month_target_id
        ) ON DELETE CASCADE
) STRICT;

CREATE TABLE shift_version_requests (
    shift_month_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    shift_request_id TEXT NOT NULL,
    shift_month_target_id TEXT NOT NULL,
    request_date TEXT NOT NULL,
    request_type TEXT NOT NULL CHECK (request_type IN (
        'fixed_leave', 'unavailable', 'part_available', 'day_off',
        'shift_type_want', 'shift_type_avoid'
    )),
    shift_type_id TEXT,
    start_time TEXT,
    end_time TEXT,
    ends_next_day INTEGER NOT NULL CHECK (ends_next_day IN (0, 1)),
    priority TEXT CHECK (priority IN ('high', 'medium', 'low')),
    entered_by_staff_id TEXT NOT NULL,
    entered_by_name_snapshot TEXT NOT NULL CHECK (length(trim(entered_by_name_snapshot)) > 0),
    entered_at TEXT NOT NULL,
    PRIMARY KEY (shift_month_id, version, shift_request_id),
    FOREIGN KEY (shift_month_id, version, shift_month_target_id)
        REFERENCES shift_version_targets(
            shift_month_id, version, shift_month_target_id
        ) ON DELETE CASCADE
) STRICT;

CREATE TABLE shift_version_assignment_changes (
    shift_month_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 2),
    shift_month_target_id TEXT NOT NULL,
    assignment_date TEXT NOT NULL,
    before_shift_type_id TEXT,
    after_shift_type_id TEXT,
    PRIMARY KEY (shift_month_id, version, shift_month_target_id, assignment_date),
    CHECK ((before_shift_type_id IS NOT NULL) != (after_shift_type_id IS NOT NULL)
        OR before_shift_type_id != after_shift_type_id),
    FOREIGN KEY (shift_month_id, version)
        REFERENCES shift_month_versions(shift_month_id, version) ON DELETE CASCADE,
    FOREIGN KEY (shift_month_id, version, shift_month_target_id)
        REFERENCES shift_version_targets(
            shift_month_id, version, shift_month_target_id
        ) ON DELETE CASCADE
) STRICT;

CREATE TABLE shift_version_support_slots (
    shift_month_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    support_slot_id TEXT NOT NULL REFERENCES support_slots(support_slot_id) ON DELETE RESTRICT,
    slot_date TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    staff_count INTEGER NOT NULL CHECK (staff_count BETWEEN 1 AND 99),
    source_name TEXT NOT NULL,
    staff_name TEXT,
    notes TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('unconfirmed', 'confirmed', 'cancelled')),
    attributes_json TEXT NOT NULL,
    PRIMARY KEY (shift_month_id, version, support_slot_id),
    FOREIGN KEY (shift_month_id, version)
        REFERENCES shift_month_versions(shift_month_id, version) ON DELETE CASCADE
) STRICT;

CREATE TABLE shift_version_support_changes (
    shift_month_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 2),
    support_slot_id TEXT NOT NULL REFERENCES support_slots(support_slot_id) ON DELETE RESTRICT,
    change_type TEXT NOT NULL CHECK (change_type IN ('added', 'updated', 'cancelled')),
    before_json TEXT,
    after_json TEXT NOT NULL,
    PRIMARY KEY (shift_month_id, version, support_slot_id),
    CHECK ((change_type = 'added' AND before_json IS NULL)
        OR (change_type != 'added' AND before_json IS NOT NULL)),
    FOREIGN KEY (shift_month_id, version)
        REFERENCES shift_month_versions(shift_month_id, version) ON DELETE CASCADE
) STRICT;

CREATE TABLE shift_exports (
    export_id TEXT NOT NULL PRIMARY KEY,
    shift_month_id TEXT NOT NULL REFERENCES shift_months(shift_month_id) ON DELETE CASCADE,
    export_kind TEXT NOT NULL CHECK (export_kind IN ('confirmed', 'draft')),
    version INTEGER,
    format TEXT NOT NULL CHECK (format IN ('csv', 'xlsx', 'pdf')),
    content_sha256 TEXT NOT NULL CHECK (
        length(content_sha256) = 64 AND content_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    file_name TEXT NOT NULL CHECK (length(trim(file_name)) > 0),
    byte_count INTEGER NOT NULL CHECK (byte_count >= 0),
    file_sha256 TEXT NOT NULL CHECK (
        length(file_sha256) = 64 AND file_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    page_count INTEGER,
    exported_by_staff_id TEXT NOT NULL,
    exported_by_name_snapshot TEXT NOT NULL CHECK (length(trim(exported_by_name_snapshot)) > 0),
    exported_at TEXT NOT NULL,
    CHECK ((export_kind = 'confirmed' AND version IS NOT NULL AND version >= 1)
        OR (export_kind = 'draft' AND version IS NULL OR
            (export_kind = 'draft' AND version >= 1))),
    CHECK ((format = 'pdf' AND page_count IS NOT NULL AND page_count >= 1)
        OR (format != 'pdf' AND page_count IS NULL)),
    FOREIGN KEY (shift_month_id, version)
        REFERENCES shift_month_versions(shift_month_id, version) ON DELETE RESTRICT
) STRICT;

CREATE INDEX shift_month_versions_by_date
    ON shift_month_versions(shift_month_id, confirmed_at DESC, version DESC);
CREATE INDEX shift_exports_by_month
    ON shift_exports(shift_month_id, exported_at DESC, export_id);
