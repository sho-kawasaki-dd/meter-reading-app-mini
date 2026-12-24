from __future__ import annotations

import csv
import hashlib
import io
import os
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from openpyxl import load_workbook
from pypdf import PdfReader
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from building_manager_mini.pdf_render.weasy_renderer import WeasyPrintRenderer
from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.export_contracts import (
    ExportCellStyle,
    ExportDocument,
    ExportLegendEntry,
)
from shift_mini.core.export_html import build_export_html
from shift_mini.core.export_service import ShiftExportService
from shift_mini.core.master_contracts import TargetMonthlyConditionOverrides
from shift_mini.core.service import ShiftService
from shift_mini.db.boundary_repositories import SQLiteConfirmedAssignmentsReader
from shift_mini.db.confirmation_repositories import SQLiteConfirmationRepository
from shift_mini.db.export_repositories import SQLiteExportRepository
from shift_mini.db.integrity import validate_database
from shift_mini.db.migrations import open_database
from shift_mini.db.month_repositories import SQLiteMonthRepository
from shift_mini.db.repositories import SQLiteShiftMasterRepository
from shift_mini.runtime import _render_pdf
from shift_mini.ui.export_dialogs import ShiftExportDialog
from shift_mini.xlsx_export.writer import render_xlsx


class _Common:
    def __init__(self, staff_id: str) -> None:
        self.staff = CommonStaff(staff_id, "出力担当", True)

    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
        return (self.staff,) if include_inactive or self.staff.is_active else ()

    def get_timezone(self) -> str:
        return "Asia/Tokyo"


@pytest.fixture
def export_environment(tmp_path: Path):
    staff_id = str(uuid4())
    common = _Common(staff_id)
    connection = open_database(tmp_path / "shift.db")
    masters = SQLiteShiftMasterRepository(connection)
    months = SQLiteMonthRepository(connection)
    base = ShiftService(common, masters, months)
    base.save_settings(replace(base.get_settings(), accounting_method="split"))
    fiscal_year = base.calendar.create_fiscal_year(2027)
    category = next(
        item for item in base.list_employment_categories() if item.condition_type == "regular"
    )
    target_id = base.save_shift_target(
        target_id=None,
        staff_id=staff_id,
        employment_category_id=category.employment_category_id,
        employment_start_date=None,
        employment_end_date=None,
        display_order=0,
        is_active=True,
        attribute_ids=(),
        shift_type_preferences=(),
        monthly_overrides=TargetMonthlyConditionOverrides("regular"),
        availability=(),
    )
    base.calendar.save_calendar_month_value(
        fiscal_year.fiscal_year_id, 4, category.employment_category_id, 8, "160"
    )
    for shift_type in base.list_shift_types():
        if shift_type.name == "有休":
            base.save_shift_type(replace(shift_type, credited_hours_start="0"))
        elif shift_type.name == "半休・午前":
            base.save_shift_type(
                replace(
                    shift_type,
                    start_time="13:00",
                    end_time="17:00",
                    credited_hours_start="4",
                )
            )
        elif shift_type.name == "半休・午後":
            base.save_shift_type(
                replace(
                    shift_type,
                    start_time="09:00",
                    end_time="13:00",
                    credited_hours_start="4",
                )
            )
    month_service = base.months
    if month_service is None:
        raise RuntimeError("月間シフトの準備に失敗しました。")
    month_id = month_service.create_month("2027-04", (target_id,))
    month_service.start_drafting(month_id)
    month_service.fill_default_holiday(month_id)
    service = ShiftService(
        common,
        masters,
        months,
        boundary_reader=SQLiteConfirmedAssignmentsReader(connection),
        confirmation_repository=SQLiteConfirmationRepository(connection),
    )
    repo = SQLiteExportRepository(connection)
    exporter = ShiftExportService(
        service,
        repo,
        xlsx_renderer=render_xlsx,
        pdf_renderer=_render_pdf,
        clock=lambda: datetime(2027, 4, 4, 3, 5, tzinfo=UTC),
    )
    try:
        yield connection, service, exporter, month_id, staff_id, common, tmp_path
    finally:
        connection.close()


def _confirm(service: ShiftService, month_id: str, staff_id: str) -> None:
    confirmations = service.confirmations
    assert confirmations is not None
    preview = confirmations.preview(month_id)
    confirmations.confirm(
        month_id,
        expected_input_sha256=preview.input_sha256,
        confirmed_by_staff_id=staff_id,
        required_violation_reason=("運用上の理由" if preview.required_violation_count else None),
    )


def test_export_document_separates_draft_and_confirmed_version_snapshots(export_environment):
    connection, service, exporter, month_id, staff_id, common, _tmp_path = export_environment
    months = service.months
    confirmations = service.confirmations
    assert months is not None and confirmations is not None
    target = months.list_targets(month_id)[0]
    months.save_request(
        month_id,
        target.shift_month_target_id,
        request_date="2027-04-02",
        request_type="day_off",
        shift_type_id=None,
        start_time=None,
        end_time=None,
        ends_next_day=False,
        priority="high",
        entered_by_staff_id=staff_id,
    )
    request_id = months.list_requests(target.shift_month_target_id)[0].shift_request_id
    _confirm(service, month_id, staff_id)
    before = exporter.prepare(month_id, version=1, exported_by_staff_id=staff_id)
    assert before.title == "シフト表 (版 1)"
    assert before.roster_rows[0][0] == "出力担当"
    assert len(before.day_headers) == 30
    assert before.roster_rows[0][1]
    assert before.roster_rows[0][-6] == "0:00"
    assert before.roster_rows[0][-5] == Decimal("0")
    assert before.roster_rows[0][-2] == Decimal("0")
    assert before.snapshot_sha256
    assert before.content_sha256

    confirmations.start_revision(month_id)
    months.save_request(
        month_id,
        target.shift_month_target_id,
        request_date="2027-04-02",
        request_type="shift_type_want",
        shift_type_id=months.get_snapshot(month_id).shift_types[0].shift_type_id,
        start_time=None,
        end_time=None,
        ends_next_day=False,
        priority="high",
        entered_by_staff_id=staff_id,
        request_id=request_id,
    )
    common.staff = CommonStaff(staff_id, "現在の担当者名", True)
    after = exporter.prepare(month_id, version=1, exported_by_staff_id=staff_id)
    draft = exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id)
    assert after.content_sha256 == before.content_sha256
    assert after.roster_rows == before.roster_rows
    assert after.staffing_rows == before.staffing_rows
    assert draft.title == "【案・未確定】(版 1 の変更案)"
    assert draft.roster_rows[0][0] == "現在の担当者名"
    assert draft.content_sha256 != before.content_sha256
    assert "未確定応援" not in "\n".join(before.day_headers)
    assert connection.execute("SELECT COUNT(*) FROM shift_exports").fetchone() == (0,)


def test_export_document_has_daily_summaries_and_48_interval_details(export_environment):
    _connection, _service, exporter, month_id, staff_id, _common, _tmp_path = export_environment
    document = exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id)

    assert len(document.day_headers) == 30
    assert len(document.roster_rows[0]) == 1 + 30 + 6
    assert document.roster_rows[0][-1] is None
    assert len(document.staffing_rows) == 7
    assert all(len(row) == 1 + len(document.day_headers) for row in document.staffing_rows)
    assert len(document.detail_rows) == len(document.day_headers) * 48
    assert all(len(row) == 12 for row in document.detail_rows)


def test_export_document_builds_roster_styles_and_legend_from_snapshot(
    export_environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    _connection, service, exporter, month_id, staff_id, _common, _tmp_path = export_environment
    month_service = service.months
    assert month_service is not None
    targets = month_service.list_targets(month_id)
    shift_types = month_service.get_snapshot(month_id).shift_types
    dark, white, bright = shift_types[:3]
    month_service.save_assignments(
        month_id,
        tuple(
            (targets[0].shift_month_target_id, f"2027-04-{day:02d}")
            for day in range(1, 31)
            if day not in (2, 3, 4)
        ),
        dark.shift_type_id,
    )
    month_service.save_assignments(
        month_id, ((targets[0].shift_month_target_id, "2027-04-02"),), white.shift_type_id
    )
    month_service.save_assignments(
        month_id, ((targets[0].shift_month_target_id, "2027-04-03"),), bright.shift_type_id
    )
    month_service.save_assignments(
        month_id, ((targets[0].shift_month_target_id, "2027-04-04"),), None
    )

    snapshot = month_service.get_snapshot(month_id)
    styled_types = tuple(
        replace(
            item,
            display_color={
                dark.shift_type_id: "#123456",
                white.shift_type_id: "#FFFFFF",
                bright.shift_type_id: "#F0E000",
            }.get(item.shift_type_id, item.display_color),
            display_order={
                dark.shift_type_id: 20,
                white.shift_type_id: 10,
                bright.shift_type_id: 30,
            }.get(item.shift_type_id, item.display_order),
        )
        for item in snapshot.shift_types
    )
    snapshot = replace(snapshot, shift_types=styled_types)
    monkeypatch.setattr(month_service, "get_snapshot", lambda _month_id: snapshot)
    service.save_shift_type(replace(dark, display_color="#00FF00"))

    document = exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id)

    styles = document.roster_styles[0]
    assert len(styles) == len(document.roster_rows[0])
    assert styles[0] is None
    assert styles[1] == ExportCellStyle("#123456", "#FFFFFF")
    assert styles[2] is None
    assert styles[3] == ExportCellStyle("#F0E000", "#000000")
    assert document.roster_rows[0][4] == ""
    assert styles[4] is None
    assert all(style is None for style in styles[-6:])
    assert [(item.name, item.abbreviation) for item in document.legend] == [
        (white.name, white.abbreviation),
        (dark.name, dark.abbreviation),
        (bright.name, bright.abbreviation),
    ]
    assert document.legend[1].style == ExportCellStyle("#123456", "#FFFFFF")
    assert document.legend[0].style == ExportCellStyle("#FFFFFF", "#000000")


def test_html_export_renders_cell_colors_and_escaped_legend(export_environment):
    _connection, _service, exporter, month_id, staff_id, _common, _tmp_path = export_environment
    document = exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id)
    styles = tuple(
        ExportCellStyle("#123456", "#FFFFFF") if index == 1 else None
        for index in range(len(document.roster_rows[0]))
    )
    document = replace(
        document,
        roster_styles=(styles,),
        legend=(
            ExportLegendEntry(
                "勤務 <種類>",
                "<A>",
                ExportCellStyle("#123456", "#FFFFFF"),
            ),
            ExportLegendEntry("白", "W", ExportCellStyle("#FFFFFF", "#000000")),
        ),
    )

    html_text, _stylesheet = build_export_html(document)

    assert '<td style="background-color:#123456;color:#FFFFFF">' in html_text
    assert "勤務 &lt;種類&gt;" in html_text
    assert "&lt;A&gt;" in html_text
    assert "凡例" in html_text
    assert 'style="color:#000000">W</span>' in html_text


def test_export_document_rejects_invalid_snapshot_shift_type_color(export_environment, monkeypatch):
    _connection, service, exporter, month_id, staff_id, _common, _tmp_path = export_environment
    month_service = service.months
    assert month_service is not None
    snapshot = month_service.get_snapshot(month_id)
    invalid_types = (
        replace(snapshot.shift_types[0], display_color="red"),
        *snapshot.shift_types[1:],
    )
    monkeypatch.setattr(
        month_service,
        "get_snapshot",
        lambda _month_id: replace(snapshot, shift_types=invalid_types),
    )

    with pytest.raises(ValueError, match="表示色が不正"):
        exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id)


def test_paid_leave_summary_flows_to_csv_xlsx_and_pdf(export_environment):
    _connection, service, exporter, month_id, staff_id, _common, _tmp_path = export_environment
    month_service = service.months
    assert month_service is not None
    target = month_service.list_targets(month_id)[0]
    shift_types = {item.name: item for item in month_service.get_snapshot(month_id).shift_types}
    month_service.save_assignments(
        month_id, ((target.shift_month_target_id, "2027-04-01"),), shift_types["有休"].shift_type_id
    )
    month_service.save_assignments(
        month_id,
        ((target.shift_month_target_id, "2027-04-02"),),
        shift_types["半休・午前"].shift_type_id,
    )

    document = exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id)
    assert document.roster_rows[0][-2] == Decimal("1.5")

    csv_data = exporter.render(document, format="csv", exported_by_staff_id=staff_id).data.decode(
        "utf-8-sig"
    )
    assert "有休数（日）" in csv_data
    assert ",1.5," in csv_data

    xlsx_data = exporter.render(document, format="xlsx", exported_by_staff_id=staff_id).data
    worksheet = load_workbook(BytesIO(xlsx_data), data_only=True)["シフト表"]
    headers = tuple(cell.value for cell in worksheet[7])
    paid_leave_column = headers.index("有休数（日）") + 1
    assert worksheet.cell(8, paid_leave_column).value == 1.5

    html_text, _stylesheet = build_export_html(document)
    assert "有休数（日）" in html_text
    assert "1.5" in html_text
    pdf_data = exporter.render(document, format="pdf", exported_by_staff_id=staff_id).data
    assert "1.5" in PdfReader(BytesIO(pdf_data)).pages[0].extract_text()


@pytest.mark.parametrize("target_count", [30, 60])
def test_pdf_export_layout_repeats_headers_and_keeps_rows_together(
    export_environment, target_count: int
) -> None:
    _connection, _service, exporter, month_id, staff_id, _common, _tmp_path = export_environment
    base = exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id)
    day_headers = tuple(f"{day:02d}\n月\n平日" for day in range(1, 32))
    roster_rows = tuple(
        (
            f"職員{index:02d}",
            *(f"勤{index:02d}" for _ in range(30)),
            f"最終{index:02d}",
            "160:30",
            Decimal("20"),
            8,
            1,
            Decimal("0.5"),
            Decimal("80"),
        )
        for index in range(target_count)
    )
    staffing_rows = tuple(
        (label, *(1 for _ in day_headers))
        for label in (
            "基準必要人数（最大）",
            "受入応援人数（最大）",
            "自現場必要人数（最大）",
            "不足区間数",
            "不足（人×区間）",
            "上限超過区間数",
            "属性別不足区間数",
        )
    )
    document = replace(
        base,
        target_month="2027-03",
        export_kind="draft" if target_count == 30 else "confirmed",
        version=None if target_count == 30 else 3,
        confirmed_at=None if target_count == 30 else "2027-02-25 08:00:00",
        title="【案・未確定】" if target_count == 30 else "シフト表 (版 3)",
        day_headers=day_headers,
        roster_rows=roster_rows,
        roster_styles=tuple(
            tuple(
                ExportCellStyle("#123456", "#FFFFFF") if column == 1 else None
                for column in range(len(row))
            )
            for row in roster_rows
        ),
        staffing_rows=staffing_rows,
        legend=(ExportLegendEntry("勤務 <種類>", "<A>", ExportCellStyle("#123456", "#FFFFFF")),),
        support_rows=(
            (
                "2027-03-31",
                "09:00–10:00",
                2,
                "派遣元 & <協力>",
                "応援 <script>",
                "資格",
                "確定",
                "備考",
            ),
        ),
    )
    html_text, stylesheet = build_export_html(document)
    assert "<script>" not in html_text
    assert "&lt;script&gt;" in html_text
    assert "勤務 &lt;種類&gt;" in html_text
    assert "&lt;A&gt;" in html_text
    assert "background-color:#123456;color:#FFFFFF" in html_text
    assert "http://" not in html_text and "https://" not in html_text

    renderer = WeasyPrintRenderer()
    layout = renderer.render_layout(html_text, stylesheet)
    rendered_rows: dict[str, set[int]] = {}
    for page_index, page in enumerate(layout.pages):
        assert abs(page.width * 0.75 - 297 * 72 / 25.4) <= 0.1
        assert abs(page.height * 0.75 - 210 * 72 / 25.4) <= 0.1
        for box in _walk_boxes(page._page_box):
            if getattr(box, "element_tag", None) == "table":
                assert box.position_x >= 0
                assert box.position_x + box.width <= page.width + 0.1
            if getattr(box, "element_tag", None) == "tr":
                element = getattr(box, "element", None)
                row_id = element.get("id") if element is not None else None
                if isinstance(row_id, str) and row_id.startswith("target-"):
                    rendered_rows.setdefault(row_id, set()).add(page_index)

    pdf, page_count = renderer.write_pdf(
        layout,
        title=document.title,
        expected_width_mm=297,
        max_height_pt=600,
    )
    pages = PdfReader(BytesIO(pdf)).pages
    assert len(pages) == page_count
    assert page_count >= (2 if target_count > 30 else 1)
    page_texts = [page.extract_text() for page in pages]
    for page_index, text in enumerate(page_texts):
        assert document.title in text
        assert "2027-03" in text
        assert "対象者" in text and "01" in text
        assert "2027-04-04" in text and "出力担当" in text
        assert f"ページ {page_index + 1} / {page_count}" in text
    assert all(f"target-{index}" in rendered_rows for index in range(target_count))
    assert all(len(rendered_rows[f"target-{index}"]) == 1 for index in range(target_count))
    for index in range(target_count):
        row_pages = [
            text for text in page_texts if f"職員{index:02d}" in text or f"最終{index:02d}" in text
        ]
        assert len(row_pages) == 1
        assert f"職員{index:02d}" in row_pages[0] and f"最終{index:02d}" in row_pages[0]
    assert "受入応援" in "\n".join(page_texts)
    assert "派遣元 & <協力>" in "\n".join(page_texts)


def _walk_boxes(box: Any) -> Iterator[Any]:
    yield box
    for child in getattr(box, "children", ()):
        yield from _walk_boxes(child)


def test_export_preserves_support_attribute_snapshots_and_marks_unconfirmed_days(
    export_environment,
):
    _connection, service, exporter, month_id, staff_id, _common, _tmp_path = export_environment
    attribute_id = service.save_attribute(
        attribute_id=None,
        attribute_type="qualification",
        name="旧資格名",
        display_order=0,
        is_active=True,
    )
    service.support_slots.save(
        support_slot_id=None,
        slot_date="2027-04-02",
        start_time="09:00",
        end_time="10:00",
        staff_count=1,
        source_name="派遣元",
        staff_name="応援者",
        notes="確定枠",
        status="confirmed",
        attribute_ids=(attribute_id,),
    )
    _confirm(service, month_id, staff_id)
    confirmed = exporter.prepare(month_id, version=1, exported_by_staff_id=staff_id)
    assert confirmed.support_rows[0][5] == "旧資格名"

    confirmations = service.confirmations
    assert confirmations is not None
    confirmations.start_revision(month_id)
    service.save_attribute(
        attribute_id=attribute_id,
        attribute_type="qualification",
        name="新資格名",
        display_order=0,
        is_active=True,
    )
    service.support_slots.save(
        support_slot_id=None,
        slot_date="2027-04-03",
        start_time="10:00",
        end_time="11:00",
        staff_count=2,
        source_name="派遣元",
        staff_name=None,
        notes="未確定枠",
        status="unconfirmed",
        attribute_ids=(attribute_id,),
    )
    revision = exporter.prepare(month_id, version=1, exported_by_staff_id=staff_id)
    draft = exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id)

    assert revision.support_rows[0][5] == "旧資格名"
    assert draft.support_rows[0][5] == "新資格名"
    assert draft.support_rows[1][6] == "未確定"
    assert "未確定応援" in draft.day_headers[2]


def test_export_csv_and_xlsx_keep_formula_like_values_as_text():
    document = ExportDocument(
        str(uuid4()),
        "2027-04",
        "draft",
        None,
        None,
        datetime(2027, 4, 4, 12, 5, tzinfo=UTC),
        "出力担当",
        "a" * 64,
        "b" * 64,
        "【案・未確定】",
        ("1\n木\n平日",),
        (("=1+1", "+cmd", "-2", "@SUM(A1)", "\ttext", "\rtext", Decimal("1.5")),),
        (("不足区間数", 1),),
        (("2027-04-01", "00:00", "一般", 2, None, 0, 0, 0, 2, 1, 1, 0),),
        (),
        ((ExportCellStyle("#123456", "#FFFFFF"),) + (None,) * 6,),
        (
            ExportLegendEntry("勤務", "=legend", ExportCellStyle("#F0E000", "#000000")),
            ExportLegendEntry("白", "W", ExportCellStyle("#FFFFFF", "#000000")),
        ),
    )
    from shift_mini.core.csv_export import render_csv

    csv_bytes = render_csv(document)
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in csv_bytes
    assert b"'=1+1" in csv_bytes and b"'+cmd" in csv_bytes and b"'-2" in csv_bytes
    assert b",1.5\r\n" in csv_bytes
    csv_rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8-sig"), newline="")))
    assert tuple(csv_rows[7]) == (
        "'=1+1",
        "'+cmd",
        "'-2",
        "'@SUM(A1)",
        "'\ttext",
        "'\rtext",
        "1.5",
    )

    xlsx_bytes = render_xlsx(document)
    workbook = load_workbook(BytesIO(xlsx_bytes), data_only=False)
    assert workbook.sheetnames == ["シフト表", "充足詳細", "受入応援", "出力情報"]
    roster = workbook["シフト表"]
    assert roster.freeze_panes == "B8"
    for column, value in enumerate(("=1+1", "+cmd", "-2", "@SUM(A1)", "\ttext"), start=1):
        cell = roster.cell(8, column)
        assert cell.value == value
        assert cell.data_type == "s"
        assert cell.quotePrefix is True
    assert roster["A8"].fill.fgColor.rgb == "FF123456"
    assert roster["A8"].font.color is not None
    assert roster["A8"].font.color.rgb == "FFFFFFFF"
    assert roster["A13"].value == "勤務"
    assert roster["B13"].value == "=legend"
    assert roster["B13"].data_type == "s"
    assert roster["B13"].quotePrefix is True
    assert roster["B13"].fill.fgColor.rgb == "FFF0E000"
    assert roster["B13"].font.color is not None
    assert roster["B13"].font.color.rgb == "FF000000"
    assert roster["B14"].fill.fill_type is None
    assert roster["B14"].font.color is not None
    assert roster["B14"].font.color.rgb == "FF000000"
    assert roster["F8"].data_type == "s"
    assert roster["F8"].quotePrefix is True
    assert str(roster["G8"].value) == "1.5"
    assert roster["G8"].data_type == "n"
    detail = workbook["充足詳細"]
    assert detail["D2"].value == 2 and detail["D2"].data_type == "n"
    assert "法的適合を保証しません" in str(workbook["出力情報"]["B9"].value)
    workbook.close()

    with zipfile.ZipFile(BytesIO(xlsx_bytes)) as archive:
        worksheet_xml = archive.read("xl/worksheets/sheet1.xml")
        style_xml = archive.read("xl/styles.xml")
    assert b't="inlineStr"' in worksheet_xml
    assert b"=1+1" in worksheet_xml
    assert b"\rtext" in worksheet_xml
    assert b'quotePrefix="1"' in style_xml


def test_xlsx_module_import_does_not_load_openpyxl() -> None:
    source = Path(__file__).resolve().parents[2] / "src"
    code = (
        "import sys; "
        f"sys.path.insert(0, {str(source)!r}); "
        "import shift_mini.xlsx_export.writer; "
        "assert 'openpyxl' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_export_saves_history_and_restores_existing_file_when_replace_fails(
    export_environment, monkeypatch: pytest.MonkeyPatch
):
    _connection, service, exporter, month_id, staff_id, _common, tmp_path = export_environment
    document = exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id)
    output = exporter.render(document, format="csv", exported_by_staff_id=staff_id)
    destination = tmp_path / "shift.csv"
    destination.write_bytes(b"old")
    real_replace = os.replace

    def fail_install(source, target):
        source_path = Path(source)
        if source_path.name.startswith(".shift-export-") and not source_path.name.startswith(
            ".shift-export-backup-"
        ):
            raise OSError("install failed")
        real_replace(source, target)

    monkeypatch.setattr("shift_mini.core.export_service.os.replace", fail_install)
    with pytest.raises(OSError, match="install failed"):
        exporter.save(output, destination)
    assert destination.read_bytes() == b"old"
    assert exporter.history(month_id) == ()
    assert not list(tmp_path.glob(".shift-export-*"))
    assert service.get_last_confirmation_staff_id() is None


def test_export_cleans_up_when_temporary_file_write_fails(
    export_environment, monkeypatch: pytest.MonkeyPatch
):
    _connection, _service, exporter, month_id, staff_id, _common, tmp_path = export_environment
    output = exporter.render(
        exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id),
        format="csv",
        exported_by_staff_id=staff_id,
    )
    destination = tmp_path / "existing.csv"
    destination.write_bytes(b"old")
    temporary_path = tmp_path / ".shift-export-write-failure"

    class FailingTemporaryFile:
        name = str(temporary_path)

        def __enter__(self):
            temporary_path.touch()
            return self

        def __exit__(self, *_args: object) -> bool:
            return False

        def write(self, _data: bytes) -> None:
            raise OSError("disk full")

    monkeypatch.setattr(
        "shift_mini.core.export_service.tempfile.NamedTemporaryFile",
        lambda **_kwargs: FailingTemporaryFile(),
    )
    with pytest.raises(OSError, match="disk full"):
        exporter.save(output, destination)

    assert destination.read_bytes() == b"old"
    assert not temporary_path.exists()
    assert exporter.history(month_id) == ()


def test_export_rolls_back_when_history_insert_fails(export_environment):
    connection, service, _exporter, month_id, staff_id, _common, tmp_path = export_environment

    class FailingRepository(SQLiteExportRepository):
        def record_export(self, record) -> None:
            super().record_export(record)
            raise RuntimeError("history insert failed")

    exporter = ShiftExportService(service, FailingRepository(connection), xlsx_renderer=render_xlsx)
    output = exporter.render(
        exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id),
        format="csv",
        exported_by_staff_id=staff_id,
    )
    destination = tmp_path / "existing.csv"
    destination.write_bytes(b"old")
    with pytest.raises(RuntimeError, match="history insert failed"):
        exporter.save(output, destination)
    assert destination.read_bytes() == b"old"
    assert connection.execute("SELECT COUNT(*) FROM shift_exports").fetchone() == (0,)
    assert not list(tmp_path.glob(".shift-export-*"))


def test_xlsx_export_history_timestamp_passes_database_validation(export_environment):
    _connection, _service, exporter, month_id, staff_id, _common, tmp_path = export_environment
    document = exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id)
    output = exporter.render(document, format="xlsx", exported_by_staff_id=staff_id)

    exporter.save(output, tmp_path / "schedule.xlsx")

    exported_at = _connection.execute(
        "SELECT exported_at FROM shift_exports WHERE shift_month_id = ?",
        (month_id,),
    ).fetchone()[0]
    assert exported_at == "2027-04-04T03:05:00Z"
    validate_database(tmp_path / "shift.db")


def test_export_warns_when_post_commit_operator_memory_fails(
    export_environment, monkeypatch: pytest.MonkeyPatch
):
    _connection, service, exporter, month_id, staff_id, _common, tmp_path = export_environment
    document = exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id)
    output = exporter.render(document, format="csv", exported_by_staff_id=staff_id)

    def fail_remembering(_staff_id: str) -> None:
        raise OSError("settings unavailable")

    monkeypatch.setattr(service, "set_last_confirmation_staff_id", fail_remembering)
    destination = tmp_path / "saved.csv"
    result = exporter.save(output, destination)

    assert destination.is_file()
    assert len(exporter.history(month_id)) == 1
    assert result.warning is not None
    assert "出力と履歴は保存されました" in result.warning


def test_export_rejects_stale_content_preparing_month_and_invalid_staff(export_environment):
    connection, service, exporter, month_id, staff_id, _common, tmp_path = export_environment
    output = exporter.render(
        exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id),
        format="csv",
        exported_by_staff_id=staff_id,
    )
    target = service.months.list_targets(month_id)[0]
    shift_type_id = next(
        item.shift_type_id
        for item in service.months.get_snapshot(month_id).shift_types
        if not item.is_default_holiday
    )
    service.months.save_assignments(
        month_id, ((target.shift_month_target_id, "2027-04-01"),), shift_type_id
    )
    with pytest.raises(ValueError, match="内容が変更"):
        exporter.save(output, tmp_path / "stale.csv")
    with pytest.raises(ValueError, match="有効な出力担当者"):
        exporter.prepare(month_id, version=None, exported_by_staff_id=str(uuid4()))
    with pytest.raises(ValueError, match="拡張子"):
        exporter.save(output, tmp_path / "wrong.xlsx")
    with pytest.raises(ValueError, match="ページ数"):
        exporter.save(replace(output, page_count=0), tmp_path / "invalid-page-count.csv")
    connection.execute(
        "UPDATE shift_months SET status = 'preparing', drafting_started_at = NULL "
        "WHERE shift_month_id = ?",
        (month_id,),
    )
    with pytest.raises(ValueError, match="準備中"):
        exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id)


def test_export_does_not_open_network_connections(export_environment):
    _connection, _service, exporter, month_id, staff_id, _common, tmp_path = export_environment
    observed: list[str] = []
    active = True

    def audit(event: str, _args: tuple[object, ...]) -> None:
        if active and event.startswith(("socket.", "urllib.", "http.client.")):
            observed.append(event)

    sys.addaudithook(audit)
    document = exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id)
    output = exporter.render(document, format="csv", exported_by_staff_id=staff_id)
    exporter.save(output, tmp_path / "offline.csv")
    pdf_output = exporter.render(document, format="pdf", exported_by_staff_id=staff_id)
    exporter.save(pdf_output, tmp_path / "offline.pdf")
    active = False
    assert observed == []


def test_export_dialog_records_output_and_generation_gate(
    export_environment, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
):
    _connection, service, exporter, month_id, staff_id, _common, tmp_path = export_environment
    month = service.months.list_months()[0]
    dialog = ShiftExportDialog(service, exporter, month)
    assert dialog.target_combo.currentData() == "draft"
    assert dialog.staff_combo.currentData() == staff_id
    destination = tmp_path / "dialog-output"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(destination), ""))
    messages = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: messages.append(args))
    dialog._save()
    assert (tmp_path / "dialog-output.csv").is_file()
    assert dialog.history_table.rowCount() == 1
    assert messages
    entry = exporter.history(month_id)[0]
    saved = tmp_path / "dialog-output.csv"
    assert entry.exported_by_staff_id == staff_id
    assert entry.export_kind == "draft" and entry.version is None
    assert entry.format == "csv"
    assert entry.byte_count == saved.stat().st_size
    assert entry.file_sha256 == hashlib.sha256(saved.read_bytes()).hexdigest()
    assert entry.content_sha256
    dialog.format_combo.setCurrentIndex(dialog.format_combo.findData("pdf"))
    dialog._save()
    pdf_saved = tmp_path / "dialog-output.pdf"
    assert pdf_saved.is_file()
    assert QApplication.overrideCursor() is None
    assert dialog.history_table.rowCount() == 2
    pdf_entry = next(item for item in exporter.history(month_id) if item.format == "pdf")
    assert pdf_entry.format == "pdf"
    assert pdf_entry.page_count is not None and pdf_entry.page_count >= 1
    dialog.close()

    from shift_mini.ui.month_pages import ShiftMonthsPage

    page = ShiftMonthsPage(service)
    page.configure_export(exporter)
    page.set_generation_active(False)
    assert page.export_button.isEnabled()
    page.set_generation_active(True)
    assert not page.export_button.isEnabled()
    page.close()
    assert QApplication.instance() is qapp


def test_shift_runtime_import_does_not_load_weasyprint() -> None:
    source = Path(__file__).resolve().parents[2] / "src"
    code = (
        "import sys; "
        f"sys.path.insert(0, {str(source)!r}); "
        "import shift_mini.runtime; "
        "assert 'weasyprint' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


@pytest.mark.skipif(
    not os.environ.get("SHIFT_LIBREOFFICE_CHECK"),
    reason="LibreOffice の自動確認は CI 専用です。",
)
def test_libreoffice_import_export_keeps_formula_like_cells_text(
    export_environment, tmp_path: Path
) -> None:
    soffice = shutil.which("soffice")
    assert soffice is not None, "SHIFT_LIBREOFFICE_CHECK が有効ですが soffice がありません。"
    _connection, _service, exporter, month_id, staff_id, _common, work = export_environment
    document = exporter.prepare(month_id, version=None, exported_by_staff_id=staff_id)
    formulas = ("=1+1", "+cmd", "-2", "@SUM(A1)", "\ttext", "\rtext")
    document = replace(
        document,
        roster_rows=(formulas,),
        roster_styles=(tuple(None for _ in formulas),),
        day_headers=(),
    )
    csv_path = work / "libreoffice.csv"
    from shift_mini.core.csv_export import render_csv

    csv_path.write_bytes(render_csv(document))
    csv_converted = tmp_path / "csv-converted"
    csv_converted.mkdir()
    subprocess.run(
        [
            soffice,
            "--headless",
            "--convert-to",
            "xlsx",
            "--outdir",
            str(csv_converted),
            str(csv_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    imported = load_workbook(csv_converted / "libreoffice.xlsx", data_only=False)
    worksheet = imported.active
    assert worksheet is not None
    imported_formula = worksheet["A8"]
    assert imported_formula.data_type == "s"
    assert str(imported_formula.value).removeprefix("'") == "=1+1"
    imported.close()

    xlsx_path = work / "libreoffice.xlsx"
    xlsx_path.write_bytes(
        exporter.render(document, format="xlsx", exported_by_staff_id=staff_id).data
    )
    xlsx_converted = tmp_path / "xlsx-converted"
    xlsx_converted.mkdir()
    subprocess.run(
        [
            soffice,
            "--headless",
            "--convert-to",
            "csv",
            "--outdir",
            str(xlsx_converted),
            str(xlsx_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    with (xlsx_converted / "libreoffice.csv").open(
        encoding="utf-8-sig", newline=""
    ) as converted_csv:
        rows = list(csv.reader(converted_csv))
    imported_values = tuple(rows[7][: len(formulas)])
    assert tuple(value.removeprefix("'") for value in imported_values[:5]) == formulas[:5]
    assert imported_values[5] in {"\rtext", "\ntext"}
