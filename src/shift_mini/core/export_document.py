from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal

from shift_mini.core.confirmation_contracts import VersionTarget
from shift_mini.core.evaluator import EvaluationResult, StaffingPoint
from shift_mini.core.export_contracts import (
    ExportCell,
    ExportCellStyle,
    ExportDocument,
    ExportKind,
    ExportLegendEntry,
)
from shift_mini.core.month_snapshot import MonthSnapshot
from shift_mini.core.problem import ProblemAssignment, ShiftProblem
from shift_mini.core.support_contracts import SupportSlot

_WEEKDAYS = ("月", "火", "水", "木", "金", "土", "日")
_COLOR = re.compile(r"#[0-9A-Fa-f]{6}\Z")
_SUPPORT_STATUS = {
    "confirmed": "確定",
    "unconfirmed": "未確定",
    "cancelled": "中止",
}


def build_export_document(
    *,
    shift_month_id: str,
    problem: ShiftProblem,
    evaluation: EvaluationResult,
    snapshot: MonthSnapshot,
    targets: tuple[VersionTarget, ...],
    support_slots: tuple[tuple[SupportSlot, tuple[tuple[str, str], ...]], ...],
    export_kind: ExportKind,
    version: int | None,
    confirmed_at: str | None,
    exported_at: datetime,
    exported_by_name: str,
    snapshot_sha256: str,
    content_sha256: str,
) -> ExportDocument:
    if exported_at.utcoffset() is None:
        raise ValueError("出力日時にタイムゾーンがありません。")
    target_by_id = {item.shift_target_id: item for item in targets}
    problem_targets = {item.shift_target_id: item for item in problem.targets}
    if len(target_by_id) != len(targets) or set(target_by_id) != set(problem_targets):
        raise ValueError("出力対象者と月の写しが一致しません。")

    day_types = {item.day_type_id: item.name for item in snapshot.day_types}
    points_by_date: dict[str, list[StaffingPoint]] = {}
    for point in evaluation.staffing:
        points_by_date.setdefault(point.date, []).append(point)
    day_headers: list[str] = []
    roster_rows: list[tuple[ExportCell, ...]] = []
    roster_styles: list[tuple[ExportCellStyle | None, ...]] = []
    ordered_targets = sorted(
        targets, key=lambda item: (item.display_order, item.shift_month_target_id)
    )
    assignments: dict[tuple[str, str], ProblemAssignment] = {
        (item.shift_target_id, item.assignment_date): item
        for item in problem.assignments
        if not item.is_boundary
    }
    shift_types = {item.shift_type_id: item for item in snapshot.shift_types}
    shift_styles: dict[str, ExportCellStyle] = {}
    for shift_type in snapshot.shift_types:
        color = shift_type.display_color
        if _COLOR.fullmatch(color) is None:
            raise ValueError(f"勤務種類の表示色が不正です: {shift_type.name}")
        red, green, blue = (int(color[index : index + 2], 16) for index in (1, 3, 5))
        font_color = (
            "#000000" if (299 * red + 587 * green + 114 * blue) // 1000 >= 128 else "#FFFFFF"
        )
        shift_styles[shift_type.shift_type_id] = ExportCellStyle(color, font_color)
    used_shift_type_ids: set[str] = set()
    summaries = {item.target_id: item for item in evaluation.individuals}

    for day in problem.days:
        parsed_day = date.fromisoformat(day.calendar_date)
        day_type = day_types.get(day.day_type_id, "")
        label = f"{parsed_day.day}\n{_WEEKDAYS[parsed_day.weekday()]}\n{day_type}"
        if day.holiday_name:
            label += f"\n{day.holiday_name}"
        if any(
            point.unconfirmed_support > 0 for point in points_by_date.get(day.calendar_date, ())
        ):
            label += "\n未確定応援"
        day_headers.append(label)

    for target in ordered_targets:
        problem_target = problem_targets[target.shift_target_id]
        summary = summaries.get(target.shift_target_id)
        if summary is None:
            raise ValueError("対象者の評価結果が見つかりません。")
        cells: list[ExportCell] = [target.staff_name_snapshot]
        styles: list[ExportCellStyle | None] = [None]
        for day in problem.days:
            if (
                problem_target.employment_start_date is not None
                and day.calendar_date < problem_target.employment_start_date
            ) or (
                problem_target.employment_end_date is not None
                and day.calendar_date > problem_target.employment_end_date
            ):
                cells.append("／")
                styles.append(None)
                continue
            assignment = assignments.get((target.shift_target_id, day.calendar_date))
            shift_type = None if assignment is None else shift_types.get(assignment.shift_type_id)
            abbreviation = None if shift_type is None else shift_type.abbreviation
            cells.append("" if abbreviation is None else abbreviation)
            style = (
                None
                if shift_type is None or shift_type.display_color.upper() == "#FFFFFF"
                else shift_styles[shift_type.shift_type_id]
            )
            styles.append(style)
            if shift_type is not None:
                used_shift_type_ids.add(shift_type.shift_type_id)
        cells.extend(
            (
                f"{summary.work_minutes // 60}:{summary.work_minutes % 60:02d}",
                Decimal(summary.workday_units) * Decimal(problem.conversion_unit) / Decimal(2),
                summary.days_off,
                summary.public_work_days,
                Decimal(summary.paid_leave_half_units) / Decimal(2),
                None
                if summary.preference_fulfillment_per_mille is None
                else Decimal(summary.preference_fulfillment_per_mille) / 10,
            )
        )
        styles.extend((None,) * (len(cells) - len(styles)))
        roster_rows.append(tuple(cells))
        roster_styles.append(tuple(styles))

    legend = tuple(
        ExportLegendEntry(
            shift_type.name,
            shift_type.abbreviation,
            shift_styles[shift_type.shift_type_id],
        )
        for shift_type in sorted(
            (item for item in snapshot.shift_types if item.shift_type_id in used_shift_type_ids),
            key=lambda item: (item.display_order, item.shift_type_id),
        )
    )
    staffing_rows = _daily_staffing_rows(problem, evaluation)
    detail_rows = _staffing_detail_rows(problem, evaluation, snapshot)
    support_rows = tuple(
        (
            slot.slot_date,
            f"{slot.start_time}–{slot.end_time}",
            slot.staff_count,
            slot.source_name,
            slot.staff_name or "",
            "、".join(
                name
                for attribute_id, name in sorted(attributes)
                if attribute_id in slot.attribute_ids
            ),
            _SUPPORT_STATUS[slot.status],
            slot.notes,
        )
        for slot, attributes in sorted(
            support_slots,
            key=lambda item: (
                item[0].slot_date,
                item[0].start_time,
                item[0].support_slot_id,
            ),
        )
    )
    title = (
        "【案・未確定】"
        if export_kind == "draft" and version is None
        else f"【案・未確定】(版 {version} の変更案)"
        if export_kind == "draft"
        else f"シフト表 (版 {version})"
    )
    return ExportDocument(
        shift_month_id,
        problem.target_month,
        export_kind,
        version,
        confirmed_at,
        exported_at,
        exported_by_name,
        snapshot_sha256,
        content_sha256,
        title,
        tuple(day_headers),
        tuple(roster_rows),
        staffing_rows,
        detail_rows,
        support_rows,
        tuple(roster_styles),
        legend,
    )


def _daily_staffing_rows(
    problem: ShiftProblem, evaluation: EvaluationResult
) -> tuple[tuple[ExportCell, ...], ...]:
    grouped: dict[str, list[StaffingPoint]] = {}
    for point in evaluation.staffing:
        if point.attribute_id is None:
            grouped.setdefault(point.date, []).append(point)
    labels = (
        "基準必要人数（最大）",
        "受入応援人数（最大）",
        "自現場必要人数（最大）",
        "不足区間数",
        "不足（人×区間）",
        "上限超過区間数",
        "属性別不足区間数",
    )
    values: list[list[ExportCell]] = [[label] for label in labels]
    for day in problem.days:
        points = grouped.get(day.calendar_date, [])
        attributes = [
            item
            for item in evaluation.staffing
            if item.date == day.calendar_date and item.attribute_id is not None
        ]
        daily = (
            max((item.minimum_staff for item in points), default=0),
            max((item.confirmed_support + item.unconfirmed_support for item in points), default=0),
            max((item.own_required for item in points), default=0),
            sum(item.shortage > 0 for item in points),
            sum(item.shortage for item in points),
            sum(item.excess > 0 for item in points),
            sum(item.shortage > 0 for item in attributes),
        )
        for row, value in zip(values, daily, strict=True):
            row.append(value)
    return tuple(tuple(row) for row in values)


def _staffing_detail_rows(
    problem: ShiftProblem, evaluation: EvaluationResult, snapshot: MonthSnapshot
) -> tuple[tuple[ExportCell, ...], ...]:
    names = {item.attribute_id: item.name for item in snapshot.attributes}
    rows: list[tuple[ExportCell, ...]] = []
    for point in evaluation.staffing:
        target = (
            "一般" if point.attribute_id is None else names.get(point.attribute_id, "不明な属性")
        )
        interval_start = f"{point.interval_index // 2:02d}:{(point.interval_index % 2) * 30:02d}"
        rows.append(
            (
                point.date,
                interval_start,
                target,
                point.minimum_staff,
                point.maximum_staff,
                point.confirmed_support,
                point.unconfirmed_support,
                point.cancelled_support,
                point.own_required,
                point.assigned_staff,
                point.shortage,
                point.excess,
            )
        )
    return tuple(rows)
