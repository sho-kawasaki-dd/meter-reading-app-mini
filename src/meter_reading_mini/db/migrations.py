from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from importlib.resources import files
from pathlib import Path
from uuid import UUID, uuid4

from meter_reading_mini.core.contract_models import SIGNED_DECIMAL_STRING_PATTERN
from meter_reading_mini.core.errors import (
    MigrationError,
    SchemaTooNewError,
    UnmigratedDatabaseError,
    UnsupportedSchemaError,
)
from meter_reading_mini.core.timeutil import parse_utc, utc_now_str
from meter_reading_mini.db.backup import copy_database
from meter_reading_mini.db.connection import connect, connect_readonly, transaction

SCHEMA_VERSION = 9
MIN_SUPPORTED_SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class MigrationStep:
    apply: str | Callable[[sqlite3.Connection], None]
    precheck: Callable[[sqlite3.Connection], list[str]] | None = None
    rebuilds_tables: bool = False


@dataclass(frozen=True, slots=True)
class ColumnSpec:
    name: str
    type: str
    notnull: bool
    default: str | None
    primary_key_order: int


@dataclass(frozen=True, slots=True)
class ForeignKeySpec:
    from_column: str
    to_table: str
    to_column: str
    on_update: str
    on_delete: str
    match: str


@dataclass(frozen=True, slots=True)
class IndexSpec:
    name: str
    table: str
    unique: bool
    columns_or_expressions: tuple[str | None, ...]
    sql: str


@dataclass(frozen=True, slots=True)
class TriggerSpec:
    name: str
    table: str
    sql: str


@dataclass(frozen=True, slots=True)
class TableSpec:
    name: str
    columns: tuple[ColumnSpec, ...]
    foreign_keys: tuple[ForeignKeySpec, ...]
    sql: str


@dataclass(frozen=True, slots=True)
class SchemaSpec:
    tables: tuple[TableSpec, ...]
    indexes: tuple[IndexSpec, ...]
    triggers: tuple[TriggerSpec, ...]


def _read_schema_spec(conn: sqlite3.Connection) -> SchemaSpec:
    table_rows = conn.execute(
        "SELECT name, sql FROM sqlite_master "
        "WHERE type = 'table' AND name NOT GLOB 'sqlite_*' ORDER BY name"
    ).fetchall()
    tables: list[TableSpec] = []
    indexes: list[IndexSpec] = []
    triggers: list[TriggerSpec] = []

    for table_name, table_sql in table_rows:
        columns = tuple(
            ColumnSpec(
                name=str(row[1]),
                type=str(row[2]).upper(),
                notnull=bool(row[3]),
                default=None if row[4] is None else str(row[4]),
                primary_key_order=int(row[5]),
            )
            for row in conn.execute("SELECT * FROM pragma_table_xinfo(?)", (str(table_name),))
        )
        foreign_key_rows = conn.execute(
            "SELECT * FROM pragma_foreign_key_list(?)", (str(table_name),)
        ).fetchall()
        foreign_keys = tuple(
            sorted(
                (
                    ForeignKeySpec(
                        from_column=str(row[3]),
                        to_table=str(row[2]),
                        to_column=str(row[4]),
                        on_update=str(row[5]).upper(),
                        on_delete=str(row[6]).upper(),
                        match=str(row[7]).upper(),
                    )
                    for row in foreign_key_rows
                ),
                key=lambda spec: (
                    spec.from_column,
                    spec.to_table,
                    spec.to_column,
                    spec.on_update,
                    spec.on_delete,
                    spec.match,
                ),
            )
        )
        tables.append(
            TableSpec(
                name=str(table_name),
                columns=columns,
                foreign_keys=foreign_keys,
                sql=str(table_sql),
            )
        )

        for index_row in conn.execute("SELECT * FROM pragma_index_list(?)", (str(table_name),)):
            index_name = str(index_row[1])
            if str(index_row[3]) == "auto":
                continue
            index_sql_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?",
                (index_name,),
            ).fetchone()
            if index_sql_row is None or index_sql_row[0] is None:
                continue
            index_columns = tuple(
                None if row[1] == -2 else str(row[2])
                for row in conn.execute("SELECT * FROM pragma_index_xinfo(?)", (index_name,))
                if row[5]
            )
            indexes.append(
                IndexSpec(
                    name=index_name,
                    table=str(table_name),
                    unique=bool(index_row[2]),
                    columns_or_expressions=index_columns,
                    sql=str(index_sql_row[0]),
                )
            )

    for trigger_name, table_name, trigger_sql in conn.execute(
        "SELECT name, tbl_name, sql FROM sqlite_master "
        "WHERE type = 'trigger' AND name NOT GLOB 'sqlite_*' ORDER BY name"
    ):
        if trigger_sql is not None:
            triggers.append(TriggerSpec(str(trigger_name), str(table_name), str(trigger_sql)))

    return SchemaSpec(tuple(tables), tuple(indexes), tuple(triggers))


def _schema_spec_from_ddl(ddl: str) -> SchemaSpec:
    conn = sqlite3.connect(":memory:", autocommit=True)
    try:
        conn.executescript(ddl)
        return _read_schema_spec(conn)
    finally:
        conn.close()


def _precheck_assignment_calculation_migration(conn: sqlite3.Connection) -> list[str]:
    reasons: list[str] = []
    assignments: dict[str, list[tuple[datetime, datetime | None, str]]] = {}
    for table, rowid, parent, _ in conn.execute("PRAGMA foreign_key_check"):
        reasons.append(f"外部キーが不正です: {table}/{rowid}/{parent}")
    rows = conn.execute(
        "SELECT a.measurement_definition_id, a.meter_id, a.effective_from, a.effective_to, "
        "d.multiplier, d.rollover_value FROM meter_assignments AS a "
        "JOIN measurement_definitions AS d "
        "ON d.measurement_definition_id = a.measurement_definition_id"
    ).fetchall()
    for definition_id, meter_id, effective_from, effective_to, multiplier, rollover in rows:
        label = f"{definition_id}/{meter_id}/{effective_from}"
        try:
            start = parse_utc(str(effective_from))
            end = parse_utc(str(effective_to)) if effective_to is not None else None
        except ValueError:
            reasons.append(f"割当日時が不正です: {label}")
            continue
        if end is not None and end <= start:
            reasons.append(f"割当期間が不正です: {label}")
        else:
            assignments.setdefault(str(definition_id), []).append((start, end, str(meter_id)))
        for value, name in ((multiplier, "倍率"), (rollover, "ロールオーバー値")):
            if value is None and name == "ロールオーバー値":
                continue
            if not isinstance(value, str) or not SIGNED_DECIMAL_STRING_PATTERN.fullmatch(value):
                reasons.append(f"{name}が不正です: {label}")
                continue
            text = value
            try:
                number = Decimal(text)
            except InvalidOperation:
                reasons.append(f"{name}が不正です: {label}")
                continue
            if not number.is_finite() or number <= 0 or format(number, "f") != text:
                reasons.append(f"{name}が不正です: {label}")

    for definition_id, periods in assignments.items():
        periods.sort(key=lambda period: (period[0], period[2]))
        previous = periods[0]
        for current in periods[1:]:
            if previous[1] is None or current[0] < previous[1]:
                reasons.append(
                    f"割当期間が重複しています: {definition_id}/{previous[2]}/{current[2]}"
                )
            if previous[1] is not None and (current[1] is None or current[1] > previous[1]):
                previous = current

    boundaries = conn.execute(
        "SELECT b.replacement_event_id, b.measurement_definition_id, "
        "(SELECT COUNT(*) FROM meter_assignments AS a "
        " WHERE a.measurement_definition_id = b.measurement_definition_id "
        " AND a.meter_id = b.old_meter_id AND a.effective_to = b.replaced_at "
        " AND a.effective_from < b.replaced_at), "
        "(SELECT COUNT(*) FROM meter_assignments AS a "
        " WHERE a.measurement_definition_id = b.measurement_definition_id "
        " AND a.meter_id = b.new_meter_id AND a.effective_from = b.replaced_at) "
        "FROM replacement_boundaries AS b"
    ).fetchall()
    for event_id, definition_id, old_count, new_count in boundaries:
        if old_count != 1 or new_count != 1:
            reasons.append(f"交換境界と割当を一意に対応付けられません: {event_id}/{definition_id}")
    return reasons


def _migrate_assignment_calculation_settings(conn: sqlite3.Connection) -> None:
    reasons = _precheck_assignment_calculation_migration(conn)
    if reasons:
        raise MigrationError("割当計算条件を移行できません: " + "、".join(reasons[:20]))

    def create_temporary_table(name: str) -> None:
        ddl = next(table.sql for table in SCHEMA_SPECS[2].tables if table.name == name)
        conn.execute(ddl.replace(f"CREATE TABLE {name}", f"CREATE TABLE {name}_v2", 1))

    create_temporary_table("meter_assignments")
    conn.execute(
        "INSERT INTO meter_assignments_v2 "
        "(measurement_definition_id, meter_id, effective_from, effective_to, "
        "multiplier, rollover_value) "
        "SELECT a.measurement_definition_id, a.meter_id, a.effective_from, a.effective_to, "
        "d.multiplier, d.rollover_value FROM meter_assignments AS a "
        "JOIN measurement_definitions AS d "
        "ON d.measurement_definition_id = a.measurement_definition_id"
    )
    conn.execute("DROP TABLE meter_assignments")
    conn.execute("ALTER TABLE meter_assignments_v2 RENAME TO meter_assignments")

    create_temporary_table("replacement_boundaries")
    conn.execute(
        "INSERT INTO replacement_boundaries_v2 "
        "(replacement_event_id, measurement_definition_id, location_id, business_date, "
        "old_meter_id, new_meter_id, replaced_at, old_assignment_effective_from, "
        "new_assignment_effective_from, previous_measured_reading, "
        "previous_measured_planned_reading_id, old_final_reading, old_meter_usage_delta, "
        "new_initial_reading, created_at, updated_at) "
        "SELECT b.replacement_event_id, b.measurement_definition_id, b.location_id, "
        "b.business_date, b.old_meter_id, b.new_meter_id, b.replaced_at, "
        "(SELECT a.effective_from FROM meter_assignments AS a "
        " WHERE a.measurement_definition_id = b.measurement_definition_id "
        " AND a.meter_id = b.old_meter_id AND a.effective_to = b.replaced_at "
        " AND a.effective_from < b.replaced_at), "
        "b.replaced_at, b.previous_measured_reading, b.previous_measured_planned_reading_id, "
        "b.old_final_reading, b.old_meter_usage_delta, b.new_initial_reading, "
        "b.created_at, b.updated_at FROM replacement_boundaries AS b"
    )
    conn.execute("DROP TABLE replacement_boundaries")
    conn.execute("ALTER TABLE replacement_boundaries_v2 RENAME TO replacement_boundaries")

    correction_table = next(
        table.sql
        for table in SCHEMA_SPECS[2].tables
        if table.name == "assignment_calculation_corrections"
    )
    conn.execute(correction_table)
    correction_index = next(
        index.sql
        for index in SCHEMA_SPECS[2].indexes
        if index.name == "idx_assignment_calculation_corrections_assignment"
    )
    conn.execute(correction_index)


def _migrate_review_flags_and_replacement_values(conn: sqlite3.Connection) -> None:
    review_table = next(
        table.sql for table in SCHEMA_SPECS[3].tables if table.name == "assignment_review_flags"
    )
    conn.execute(review_table)
    conn.execute(
        "UPDATE replacement_events SET old_final_reading = NULL, new_initial_reading = NULL"
    )

    assignments: dict[tuple[str, str, str], tuple[Decimal | None, list[str]]] = {}
    rows = conn.execute(
        "SELECT measurement_definition_id, meter_id, effective_from, rollover_value "
        "FROM meter_assignments"
    )
    for definition_id, meter_id, effective_from, rollover in rows:
        key = (str(definition_id), str(meter_id), str(effective_from))
        assignments[key] = (
            Decimal(str(rollover)) if rollover is not None else None,
            [],
        )

    def check_value(key: tuple[str, str, str], raw_value: object, *, label: str) -> Decimal | None:
        details = assignments.get(key)
        if details is None or not isinstance(raw_value, str):
            return None
        try:
            value = Decimal(raw_value)
        except InvalidOperation:
            return None
        if not value.is_finite() or value < 0:
            return None
        rollover, reasons = details
        if rollover is not None and value >= rollover:
            reasons.append(f"{label}が現在のロールオーバー値以上です")
        return value

    reading_rows = conn.execute(
        "SELECT p.measurement_definition_id, p.meter_id, a.effective_from, "
        "p.scheduled_at, p.planned_reading_id, r.raw_reading "
        "FROM planned_readings AS p JOIN reading_transactions AS r USING (planned_reading_id) "
        "JOIN meter_assignments AS a ON a.measurement_definition_id = p.measurement_definition_id "
        "AND a.meter_id = p.meter_id AND p.scheduled_at >= a.effective_from "
        "AND (a.effective_to IS NULL OR p.scheduled_at < a.effective_to) "
        "WHERE r.result_status = 'measured' AND r.raw_reading IS NOT NULL "
        "AND p.task_state != 'superseded' "
        "ORDER BY p.measurement_definition_id, p.meter_id, a.effective_from, "
        "p.scheduled_at, p.planned_reading_id"
    )
    previous_values: dict[tuple[str, str, str], Decimal] = {}
    for definition_id, meter_id, effective_from, _, _, raw_value in reading_rows:
        key = (str(definition_id), str(meter_id), str(effective_from))
        value = check_value(key, raw_value, label="過去実測値")
        if value is None:
            continue
        previous = previous_values.get(key)
        rollover = assignments[key][0]
        if previous is not None and value < previous and rollover is None:
            assignments[key][1].append("ロールオーバー未設定で過去実測値が減少しています")
        previous_values[key] = value

    boundary_rows = conn.execute(
        "SELECT b.measurement_definition_id, b.old_meter_id, "
        "b.old_assignment_effective_from, b.new_meter_id, "
        "b.new_assignment_effective_from, b.previous_measured_reading, "
        "b.old_final_reading, b.new_initial_reading "
        "FROM replacement_boundaries AS b"
    )
    for (
        definition_id,
        old_meter,
        old_start,
        new_meter,
        new_start,
        previous,
        old_final,
        new_initial,
    ) in boundary_rows:
        old_key = (str(definition_id), str(old_meter), str(old_start))
        new_key = (str(definition_id), str(new_meter), str(new_start))
        previous_value = check_value(old_key, previous, label="交換境界の前回値")
        final_value = check_value(old_key, old_final, label="交換境界の旧最終値")
        check_value(new_key, new_initial, label="交換境界の新初期値")
        if (
            previous_value is not None
            and final_value is not None
            and final_value < previous_value
            and assignments[old_key][0] is None
        ):
            assignments[old_key][1].append("ロールオーバー未設定で交換境界の値が減少しています")

    created_at = utc_now_str()
    for (definition_id, meter_id, effective_from), (_, reasons) in assignments.items():
        if reasons:
            conn.execute(
                "INSERT INTO assignment_review_flags "
                "(measurement_definition_id, meter_id, assignment_effective_from, "
                "reason, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    definition_id,
                    meter_id,
                    effective_from,
                    "、".join(dict.fromkeys(reasons)),
                    created_at,
                ),
            )


def _migrate_aggregation_formulas(conn: sqlite3.Connection) -> None:
    for name in (
        "aggregation_formulas",
        "aggregation_formula_versions",
        "aggregation_formula_terms",
    ):
        ddl = next(table.sql for table in SCHEMA_SPECS[4].tables if table.name == name)
        conn.execute(ddl)
    for name in ("idx_aggregation_formula_initial", "idx_aggregation_formula_terms_definition"):
        ddl = next(index.sql for index in SCHEMA_SPECS[4].indexes if index.name == name)
        conn.execute(ddl)


def _migrate_assignment_initial_reading(conn: sqlite3.Connection) -> None:
    ddl = next(table.sql for table in SCHEMA_SPECS[5].tables if table.name == "meter_assignments")
    conn.execute(
        ddl.replace("CREATE TABLE meter_assignments", "CREATE TABLE meter_assignments_v5", 1)
    )
    conn.execute(
        "INSERT INTO meter_assignments_v5 "
        "(measurement_definition_id, meter_id, effective_from, effective_to, "
        "multiplier, rollover_value, initial_reading) "
        "SELECT measurement_definition_id, meter_id, effective_from, effective_to, "
        "multiplier, rollover_value, NULL FROM meter_assignments"
    )
    conn.execute("DROP TABLE meter_assignments")
    conn.execute("ALTER TABLE meter_assignments_v5 RENAME TO meter_assignments")


def _migrate_reading_route(conn: sqlite3.Connection) -> None:
    for name in (
        "reading_route_locations",
        "reading_route_categories",
        "reading_route_definitions",
    ):
        ddl = next(table.sql for table in SCHEMA_SPECS[6].tables if table.name == name)
        conn.execute(ddl)


def _migrate_definition_links(conn: sqlite3.Connection) -> None:
    ddl = next(
        table.sql for table in SCHEMA_SPECS[9].tables if table.name == "reading_transactions"
    )
    conn.execute(
        ddl.replace("CREATE TABLE reading_transactions", "CREATE TABLE reading_transactions_v9", 1)
    )
    columns = (
        "planned_reading_id, result_status, recorded_at, client_updated_at, raw_reading, "
        "last_reading, usage_delta, structured_payload_json, device_id, updated_by, signature, "
        "note, result_source, arrival_sequence"
    )
    conn.execute(
        f"INSERT INTO reading_transactions_v9 ({columns}) "
        f"SELECT {columns} FROM reading_transactions"
    )
    conn.execute("DROP TABLE reading_transactions")
    conn.execute("ALTER TABLE reading_transactions_v9 RENAME TO reading_transactions")
    conn.execute(
        next(
            table.sql
            for table in SCHEMA_SPECS[9].tables
            if table.name == "measurement_definition_links"
        )
    )
    conn.execute(
        next(
            index.sql
            for index in SCHEMA_SPECS[9].indexes
            if index.name == "idx_measurement_definition_links_source"
        )
    )


def _validate_uuid(value: object, *, label: str) -> str:
    if not isinstance(value, str):
        raise MigrationError(f"{label} は UUID 形式の文字列で指定してください。")
    try:
        if str(UUID(value)) != value:
            raise ValueError("UUID の表記が正規形ではありません。")
    except ValueError as error:
        raise MigrationError(f"{label} が不正です: {value}") from error
    return value


def migrate_v6_to_v7(
    conn: sqlite3.Connection,
    *,
    source_series_id: str,
    staff_id_map: Mapping[int, str],
) -> None:
    """共通 DB で確定した UUID 対応を使い、検針 DB v6 を v7 へ移行する。"""

    if conn.in_transaction:
        raise MigrationError("v6 から v7 への移行はトランザクション外で開始してください。")
    version_row = conn.execute("PRAGMA user_version").fetchone()
    if version_row is None or version_row[0] != 6:
        raise UnsupportedSchemaError("専用移行の対象は検針 DB v6 です。")
    reasons = inspect_schema(conn, 6)
    if reasons:
        raise UnsupportedSchemaError("v6 のスキーマが不正です: " + "、".join(reasons))

    series_id = _validate_uuid(source_series_id, label="移行元系統 UUID")
    if any(type(staff_id) is not int for staff_id in staff_id_map):
        raise MigrationError("旧担当者 ID の対応表が不正です。")
    old_staff_ids = {int(row[0]) for row in conn.execute("SELECT id FROM staff")}
    if set(staff_id_map) != old_staff_ids:
        raise MigrationError("旧担当者 ID の対応表に欠落または余分な ID があります。")
    mapped_ids = {
        old_id: _validate_uuid(value, label=f"担当者 ID {old_id} の UUID")
        for old_id, value in staff_id_map.items()
    }
    if len(set(mapped_ids.values())) != len(mapped_ids):
        raise MigrationError("異なる旧担当者 ID に同じ UUID は指定できません。")

    correction_rows = conn.execute(
        "SELECT correction_id, measurement_definition_id, meter_id, "
        "assignment_effective_from, old_multiplier, old_rollover_value, "
        "new_multiplier, new_rollover_value, staff_id, staff_name, corrected_at, reason "
        "FROM assignment_calculation_corrections"
    ).fetchall()
    referenced_staff_ids = {int(row[8]) for row in correction_rows}
    if not referenced_staff_ids <= old_staff_ids:
        raise MigrationError("訂正記録が存在しない旧担当者 ID を参照しています。")
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        with transaction(conn):
            correction_ddl = next(
                table.sql
                for table in SCHEMA_SPECS[7].tables
                if table.name == "assignment_calculation_corrections"
            )
            conn.execute(
                correction_ddl.replace(
                    "CREATE TABLE assignment_calculation_corrections",
                    "CREATE TABLE assignment_calculation_corrections_v7",
                    1,
                )
            )
            conn.executemany(
                "INSERT INTO assignment_calculation_corrections_v7 "
                "(correction_id, measurement_definition_id, meter_id, "
                "assignment_effective_from, old_multiplier, old_rollover_value, "
                "new_multiplier, new_rollover_value, staff_id, staff_name, corrected_at, reason) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(*row[:8], mapped_ids[int(row[8])], *row[9:]) for row in correction_rows],
            )
            conn.execute("DROP TABLE assignment_calculation_corrections")
            conn.execute(
                "ALTER TABLE assignment_calculation_corrections_v7 "
                "RENAME TO assignment_calculation_corrections"
            )
            correction_index = next(
                index.sql
                for index in SCHEMA_SPECS[7].indexes
                if index.name == "idx_assignment_calculation_corrections_assignment"
            )
            conn.execute(correction_index)
            conn.execute("DROP TABLE staff")
            conn.execute("DELETE FROM meter_app_settings WHERE setting_key = 'app.timezone.v1'")
            metadata_ddl = next(
                table.sql for table in SCHEMA_SPECS[7].tables if table.name == "meter_app_metadata"
            )
            conn.execute(metadata_ddl)
            conn.execute(
                "INSERT INTO meter_app_metadata (singleton, source_series_id) VALUES (1, ?)",
                (series_id,),
            )
            _set_user_version(conn, 7)
            foreign_key_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
            if foreign_key_errors:
                raise UnsupportedSchemaError(
                    "移行後の外部キー検査に失敗しました: "
                    + ", ".join(str(row) for row in foreign_key_errors[:20])
                )
            reasons = inspect_schema(conn, 7)
            if reasons:
                raise UnsupportedSchemaError(
                    "スキーマ版 7 の検査に失敗しました: " + "、".join(reasons)
                )
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


MIGRATIONS: dict[int, MigrationStep | str] = {
    2: MigrationStep(
        _migrate_assignment_calculation_settings,
        precheck=_precheck_assignment_calculation_migration,
        rebuilds_tables=True,
    ),
    3: MigrationStep(_migrate_review_flags_and_replacement_values),
    4: MigrationStep(_migrate_aggregation_formulas),
    5: MigrationStep(_migrate_assignment_initial_reading, rebuilds_tables=True),
    6: MigrationStep(_migrate_reading_route),
    8: "CREATE TABLE monthly_reading_dates "
    "(measurement_definition_id TEXT NOT NULL REFERENCES measurement_definitions"
    "(measurement_definition_id), target_month TEXT NOT NULL CHECK "
    "(length(target_month) = 7 AND target_month GLOB "
    "'[0-9][0-9][0-9][0-9]-[0-1][0-9]' "
    "AND substr(target_month, 6, 2) BETWEEN '01' AND '12'), "
    "revision INTEGER NOT NULL CHECK (typeof(revision) = 'integer' AND revision >= 1), "
    "reading_date TEXT CHECK (reading_date IS NULL OR "
    "(length(reading_date) = 10 "
    "AND reading_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]' "
    "AND substr(reading_date, 1, 7) = target_month)), "
    "staff_id TEXT NOT NULL CHECK (length(staff_id) = 36 "
    "AND substr(staff_id, 9, 1) = '-' AND substr(staff_id, 14, 1) = '-' "
    "AND substr(staff_id, 19, 1) = '-' AND substr(staff_id, 24, 1) = '-' "
    "AND length(replace(staff_id, '-', '')) = 32 "
    "AND staff_id NOT GLOB '*[^0-9a-f-]*'), "
    "staff_name TEXT NOT NULL CHECK (length(trim(staff_name)) > 0), "
    "reason TEXT CHECK (reason IS NULL OR length(trim(reason)) > 0), "
    "recorded_at TEXT NOT NULL, "
    "PRIMARY KEY (measurement_definition_id, target_month, revision));",
    9: MigrationStep(_migrate_definition_links, rebuilds_tables=True),
}

SCHEMA_SPECS: dict[int, SchemaSpec] = {
    1: _schema_spec_from_ddl(
        files("meter_reading_mini.db").joinpath("schema_v1.sql").read_text(encoding="utf-8")
    ),
    2: _schema_spec_from_ddl(
        files("meter_reading_mini.db")
        .joinpath("schema_v3.sql")
        .read_text(encoding="utf-8")
        .replace(
            "CREATE TABLE assignment_review_flags (\n"
            "  measurement_definition_id TEXT NOT NULL,\n"
            "  meter_id TEXT NOT NULL,\n"
            "  assignment_effective_from TEXT NOT NULL,\n"
            "  reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),\n"
            "  created_at TEXT NOT NULL,\n"
            "  FOREIGN KEY (measurement_definition_id, meter_id, assignment_effective_from)\n"
            "    REFERENCES meter_assignments("
            "measurement_definition_id, meter_id, effective_from),\n"
            "  PRIMARY KEY (measurement_definition_id, meter_id, assignment_effective_from)\n"
            ");\n\n",
            "",
        )
    ),
    3: _schema_spec_from_ddl(
        files("meter_reading_mini.db").joinpath("schema_v3.sql").read_text(encoding="utf-8")
    ),
    4: _schema_spec_from_ddl(
        files("meter_reading_mini.db").joinpath("schema_v4.sql").read_text(encoding="utf-8")
    ),
    5: _schema_spec_from_ddl(
        files("meter_reading_mini.db").joinpath("schema_v5.sql").read_text(encoding="utf-8")
    ),
    6: _schema_spec_from_ddl(
        files("meter_reading_mini.db").joinpath("schema_v6.sql").read_text(encoding="utf-8")
    ),
    7: _schema_spec_from_ddl(
        files("meter_reading_mini.db").joinpath("schema_v7.sql").read_text(encoding="utf-8")
    ),
    8: _schema_spec_from_ddl(
        files("meter_reading_mini.db").joinpath("schema_v8.sql").read_text(encoding="utf-8")
    ),
    9: _schema_spec_from_ddl(
        files("meter_reading_mini.db").joinpath("schema.sql").read_text(encoding="utf-8")
    ),
}


def normalize_sql(sql: str) -> str:
    tokens: list[str] = []
    position = 0
    length = len(sql)

    while position < length:
        char = sql[position]
        if char.isspace():
            position += 1
            continue
        if sql.startswith("--", position):
            newline = sql.find("\n", position + 2)
            position = length if newline == -1 else newline + 1
            continue
        if sql.startswith("/*", position):
            end = sql.find("*/", position + 2)
            position = length if end == -1 else end + 2
            continue

        if char in {"'", '"', "`", "["}:
            closing = "]" if char == "[" else char
            start = position
            position += 1
            while position < length:
                if sql[position] == closing:
                    if position + 1 < length and sql[position + 1] == closing:
                        position += 2
                        continue
                    position += 1
                    break
                position += 1
            token = sql[start:position]
            if char == '"':
                identifier = token[1:-1].replace('""', '"')
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", identifier):
                    tokens.append(identifier.lower())
                else:
                    tokens.append(token)
            else:
                tokens.append(token)
            continue

        if char.isalnum() or char in {"_", "$"} or ord(char) > 127:
            start = position
            position += 1
            while position < length and (
                sql[position].isalnum() or sql[position] in {"_", "$"} or ord(sql[position]) > 127
            ):
                position += 1
            tokens.append(sql[start:position].lower())
            continue

        tokens.append(char)
        position += 1

    return " ".join(tokens)


def inspect_schema(
    conn: sqlite3.Connection,
    version: int,
    specs: dict[int, SchemaSpec] = SCHEMA_SPECS,
) -> list[str]:
    expected = specs.get(version)
    if expected is None:
        return [f"スキーマ版 {version} の検査定義がありません"]

    actual = _read_schema_spec(conn)
    reasons: list[str] = []
    expected_tables = {table.name: table for table in expected.tables}
    actual_tables = {table.name: table for table in actual.tables}
    if expected_tables.keys() != actual_tables.keys():
        missing = sorted(expected_tables.keys() - actual_tables.keys())
        unexpected = sorted(actual_tables.keys() - expected_tables.keys())
        if missing:
            reasons.append("不足しているテーブル: " + ", ".join(missing))
        if unexpected:
            reasons.append("未定義のテーブル: " + ", ".join(unexpected))

    for name in sorted(expected_tables.keys() & actual_tables.keys()):
        expected_table = expected_tables[name]
        actual_table = actual_tables[name]
        if expected_table.columns != actual_table.columns:
            reasons.append(f"テーブル {name} の列定義が一致しません")
        if expected_table.foreign_keys != actual_table.foreign_keys:
            reasons.append(f"テーブル {name} の外部キーが一致しません")
        if normalize_sql(expected_table.sql) != normalize_sql(actual_table.sql):
            reasons.append(f"テーブル {name} のDDLが一致しません")

    expected_indexes = {index.name: index for index in expected.indexes}
    actual_indexes = {index.name: index for index in actual.indexes}
    if expected_indexes.keys() != actual_indexes.keys():
        missing = sorted(expected_indexes.keys() - actual_indexes.keys())
        unexpected = sorted(actual_indexes.keys() - expected_indexes.keys())
        if missing:
            reasons.append("不足しているインデックス: " + ", ".join(missing))
        if unexpected:
            reasons.append("未定義のインデックス: " + ", ".join(unexpected))
    for name in sorted(expected_indexes.keys() & actual_indexes.keys()):
        expected_index = expected_indexes[name]
        actual_index = actual_indexes[name]
        if (
            expected_index.table != actual_index.table
            or expected_index.unique != actual_index.unique
            or expected_index.columns_or_expressions != actual_index.columns_or_expressions
        ):
            reasons.append(f"インデックス {name} の属性が一致しません")
        if normalize_sql(expected_index.sql) != normalize_sql(actual_index.sql):
            reasons.append(f"インデックス {name} のDDLが一致しません")

    expected_triggers = {trigger.name: trigger for trigger in expected.triggers}
    actual_triggers = {trigger.name: trigger for trigger in actual.triggers}
    if expected_triggers.keys() != actual_triggers.keys():
        missing = sorted(expected_triggers.keys() - actual_triggers.keys())
        unexpected = sorted(actual_triggers.keys() - expected_triggers.keys())
        if missing:
            reasons.append("不足しているトリガー: " + ", ".join(missing))
        if unexpected:
            reasons.append("未定義のトリガー: " + ", ".join(unexpected))
    for name in sorted(expected_triggers.keys() & actual_triggers.keys()):
        expected_trigger = expected_triggers[name]
        actual_trigger = actual_triggers[name]
        if expected_trigger.table != actual_trigger.table:
            reasons.append(f"トリガー {name} の対象テーブルが一致しません")
        if normalize_sql(expected_trigger.sql) != normalize_sql(actual_trigger.sql):
            reasons.append(f"トリガー {name} のDDLが一致しません")

    views = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'view' AND name NOT GLOB 'sqlite_*'"
    ).fetchall()
    if views:
        reasons.append("未定義のビュー: " + ", ".join(sorted(str(row[0]) for row in views)))
    return reasons


def check_migration_path(
    from_version: int,
    to_version: int,
    migrations: Mapping[int, MigrationStep | str] = MIGRATIONS,
) -> None:
    if from_version < 0 or to_version < from_version:
        raise UnsupportedSchemaError("不正なマイグレーション経路です")
    missing = [
        version for version in range(from_version + 1, to_version + 1) if version not in migrations
    ]
    if missing:
        raise UnsupportedSchemaError(
            "マイグレーション経路がありません: " + ", ".join(map(str, missing))
        )


def _migration_step(value: MigrationStep | str) -> MigrationStep:
    return value if isinstance(value, MigrationStep) else MigrationStep(value)


def check_migration_prechecks(
    conn: sqlite3.Connection,
    from_version: int,
    to_version: int,
    migrations: Mapping[int, MigrationStep | str] = MIGRATIONS,
) -> None:
    violations: list[str] = []
    for target_version in range(from_version + 1, to_version + 1):
        precheck = _migration_step(migrations[target_version]).precheck
        if precheck is not None:
            violations.extend(precheck(conn))
    violations = list(dict.fromkeys(violations))
    if violations:
        details = "、".join(violations[:20])
        if len(violations) > 20:
            details += f"、ほか {len(violations) - 20} 件"
        raise MigrationError(
            f"移行前検査に失敗しました: {details}。データベースは変更されていません"
        )


def migrate_schema(
    conn: sqlite3.Connection,
    from_version: int,
    to_version: int,
    migrations: Mapping[int, MigrationStep | str] = MIGRATIONS,
    specs: dict[int, SchemaSpec] = SCHEMA_SPECS,
) -> None:
    check_migration_path(from_version, to_version, migrations)
    for target_version in range(from_version + 1, to_version + 1):
        step = _migration_step(migrations[target_version])
        if step.rebuilds_tables:
            conn.execute("PRAGMA foreign_keys = OFF")
        try:
            with transaction(conn):
                if isinstance(step.apply, str):
                    conn.executescript(step.apply)
                else:
                    step.apply(conn)
                if step.rebuilds_tables:
                    foreign_key_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
                    if foreign_key_errors:
                        raise UnsupportedSchemaError(
                            "外部キー検査に失敗しました: "
                            + ", ".join(str(row) for row in foreign_key_errors[:20])
                        )
                reasons = inspect_schema(conn, target_version, specs)
                if reasons:
                    raise UnsupportedSchemaError(
                        f"スキーマ版 {target_version} の検査に失敗しました: " + "、".join(reasons)
                    )
                _set_user_version(conn, target_version)
        finally:
            if step.rebuilds_tables:
                conn.execute("PRAGMA foreign_keys = ON")


def _set_user_version(conn: sqlite3.Connection, version: int) -> None:
    if type(version) is not int or version < 0:
        raise ValueError("スキーマ版数は 0 以上の整数で指定してください")
    conn.execute(f"PRAGMA user_version = {version}")


def create_schema(
    conn: sqlite3.Connection,
    schema_sql: str | None = None,
    *,
    version: int = SCHEMA_VERSION,
    specs: dict[int, SchemaSpec] = SCHEMA_SPECS,
    source_series_id: str | None = None,
) -> None:
    if schema_sql is None:
        schema_sql = (
            files("meter_reading_mini.db").joinpath("schema.sql").read_text(encoding="utf-8")
        )
    with transaction(conn):
        conn.executescript(schema_sql)
        reasons = inspect_schema(conn, version, specs)
        if reasons:
            raise UnsupportedSchemaError("新規スキーマの検査に失敗しました: " + "、".join(reasons))
        if source_series_id is not None:
            conn.execute(
                "INSERT INTO meter_app_metadata (singleton, source_series_id) VALUES (1, ?)",
                (_validate_uuid(source_series_id, label="系統 UUID"),),
            )
        _set_user_version(conn, version)


def _remove_database_files(path: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(f"{path}{suffix}")
        if candidate.exists():
            candidate.unlink()


def _validate_version_configuration(schema_version: int, min_supported: int) -> None:
    for value, label in (
        (schema_version, "schema_version"),
        (min_supported, "min_supported"),
    ):
        if type(value) is not int or value < 1:
            raise ValueError(f"{label} は 1 以上の整数で指定してください")
    if min_supported > schema_version:
        raise ValueError("min_supported は schema_version 以下にしてください")


def open_database(
    path: Path,
    backup_dir: Path,
    *,
    backup_timestamp: Callable[[], str],
    schema_version: int = SCHEMA_VERSION,
    min_supported: int = MIN_SUPPORTED_SCHEMA_VERSION,
    migrations: Mapping[int, MigrationStep | str] = MIGRATIONS,
    specs: dict[int, SchemaSpec] = SCHEMA_SPECS,
) -> sqlite3.Connection:
    _validate_version_configuration(schema_version, min_supported)
    path = Path(path)
    backup_dir = Path(backup_dir)
    existed_before_connect = path.exists()
    conn: sqlite3.Connection | None = None

    try:
        if existed_before_connect and schema_version == SCHEMA_VERSION:
            with closing(connect_readonly(path)) as current:
                current_version = int(current.execute("PRAGMA user_version").fetchone()[0])
                if current_version in SCHEMA_SPECS and current_version < SCHEMA_VERSION:
                    reasons = inspect_schema(current, current_version, specs)
                    if reasons:
                        raise UnsupportedSchemaError(
                            "スキーマが一致しません: " + "、".join(reasons)
                        )
                    if current_version <= 6:
                        raise UnmigratedDatabaseError(
                            f"検針 DB v{current_version} は共通設定への移行が必要です。"
                            "この起動経路では変更せず、移行処理の完了後に再試行してください。"
                        )

        conn = connect(path)
        if not existed_before_connect:
            create_schema(
                conn,
                version=schema_version,
                specs=specs,
                source_series_id=str(uuid4()) if schema_version == SCHEMA_VERSION else None,
            )
            return conn

        current_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current_version > schema_version:
            raise SchemaTooNewError(
                f"データベースのスキーマ版 {current_version} は、このアプリの対応版 "
                f"{schema_version} より新しいため開けません"
            )
        if current_version == 0 or current_version < min_supported:
            raise UnsupportedSchemaError(
                f"データベースのスキーマ版 {current_version} はサポートされていません"
            )

        reasons = inspect_schema(conn, current_version, specs)
        if reasons:
            raise UnsupportedSchemaError("スキーマが一致しません: " + "、".join(reasons))
        if current_version == schema_version:
            return conn

        check_migration_path(current_version, schema_version, migrations)
        check_migration_prechecks(conn, current_version, schema_version, migrations)
        try:
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup_path = backup_dir / (f"pre-migrate_v{current_version}_{backup_timestamp()}.db")
            copy_database(conn, backup_path)
        except Exception as error:
            raise MigrationError(
                f"マイグレーション前のバックアップを作成できません: {error}"
            ) from error

        try:
            migrate_schema(conn, current_version, schema_version, migrations, specs)
        except Exception as error:
            raise MigrationError(
                f"スキーマ版 {schema_version} への移行に失敗しました: {error}",
                backup_path=backup_path,
            ) from error
        return conn
    except BaseException:
        if conn is not None:
            conn.close()
        if not existed_before_connect:
            _remove_database_files(path)
        raise
