"""検針データ公開読取 API の独立した契約。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

METER_PUBLIC_API_VERSION = 1


class MeterPublicTargetType(StrEnum):
    """公開読取の対象種別。"""

    DEFINITION = "definition"
    FORMULA = "formula"


class MeterPublicValueKind(StrEnum):
    """業務日誌へ提供する値の種類。"""

    PERIOD_TOTAL = "period_total"
    DAILY_USAGE = "daily_usage"
    DAY_READINGS = "day_readings"
    PERIOD_MAX = "period_max"
    PERIOD_MIN = "period_min"


class MeterPublicValueStatus(StrEnum):
    """公開読取値の確定状態。"""

    CONFIRMED = "確定"
    REFERENCE_WITH_MISSING = "参考値 (欠測あり)"
    UNAVAILABLE = "算出不可"
    NOT_APPLICABLE = "該当なし"
    NOT_READING_DAY = "検針日以外"


class MeterPublicPurpose(StrEnum):
    """検針データの集計目的。"""

    OPERATIONAL = "operational"
    BILLING = "billing"
    AUDIT = "audit"


class MeterPublicCategory(StrEnum):
    """測定対象のカテゴリ。"""

    ELECTRICITY = "electricity"
    GAS = "gas"
    WATER = "water"
    BOILER = "boiler"
    OTHERS = "others"


class MeterPublicCalculationMethod(StrEnum):
    """測定定義の計算方式。"""

    DELTA = "delta"
    RAW_ONLY = "raw_only"


class MeterPublicValueSchema(StrEnum):
    """測定値の表現形式。"""

    DECIMAL_STRING = "decimal_string"
    POWER_FACTOR_PERCENT_PHASE = "power_factor_percent_phase"


class MeterPublicReadingCycle(StrEnum):
    """測定定義の検針周期。"""

    DAILY_1X = "daily_1x"
    DAILY_2X = "daily_2x"
    DAILY_3X = "daily_3x"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    EVERY_TWO_MONTHS = "every_two_months"


class MeterPublicFormulaCycleGroup(StrEnum):
    """集計式の検針周期グループ。"""

    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    EVERY_TWO_MONTHS = "every_two_months"


class MeterPublicMissingReasonCode(StrEnum):
    """値を確定できない理由。"""

    UNMEASURED = "MISSING_UNMEASURED"
    NON_MEASURED = "MISSING_NON_MEASURED"
    PARTIAL_ITEMS = "MISSING_PARTIAL_ITEMS"
    GAP_BETWEEN_BASELINE = "MISSING_GAP_BETWEEN_BASELINE"
    NO_BASELINE = "MISSING_NO_BASELINE"
    REPLACEMENT_READING = "MISSING_REPLACEMENT_READING"
    ASSIGNMENT_PENDING = "MISSING_ASSIGNMENT_PENDING"
    PLANNED_READING_NOT_GENERATED = "MISSING_PLANNED_READING_NOT_GENERATED"


class MeterPublicWarningCode(StrEnum):
    """読取値に付随する警告。"""

    NEGATIVE = "WARN_NEGATIVE"
    PERIOD_MISMATCH = "WARN_PERIOD_MISMATCH"
    STARTUP_PROCESS_NOT_RUN = "WARN_STARTUP_PROCESS_NOT_RUN"


class MeterPublicInformationCode(StrEnum):
    """値の解釈に関する補足情報。"""

    CARRYOVER = "INFO_CARRYOVER"
    REPLACEMENT = "INFO_REPLACEMENT"
    DISABLED_DEFINITION = "INFO_DISABLED_DEFINITION"
    RETROACTIVE_FORMULA = "INFO_RETROACTIVE_FORMULA"
    VERSION_SWITCH = "INFO_VERSION_SWITCH"
    MULTI_LOCATION = "INFO_MULTI_LOCATION"


class MeterPublicReadingStatus(StrEnum):
    """検針時間ごとの予定枠状態。"""

    MEASURED = "measured"
    SKIPPED = "skipped"
    UNREACHABLE = "unreachable"
    METER_FAULT = "meter_fault"
    REPLACED = "replaced"
    UNMEASURED = "unmeasured"
    AUTO_CLOSED = "auto_closed"
    NOT_GENERATED = "not_generated"


class MeterPublicReplacementRole(StrEnum):
    """交換境界に含まれる値の役割。"""

    OLD_METER_FINAL = "replacement_old_final"
    NEW_METER_INITIAL = "replacement_new_initial"


class MeterPublicApiErrorCode(StrEnum):
    """公開読取 API の処理エラー。"""

    DATABASE_NOT_FOUND = "database_not_found"
    UNSUPPORTED_SCHEMA_VERSION = "unsupported_schema_version"
    MIGRATION_REQUIRED = "migration_required"
    DATABASE_UNREADABLE = "database_unreadable"
    INVALID_REQUEST = "invalid_request"
    FUTURE_BUSINESS_DATE = "future_business_date"


class MeterPublicApiError(Exception):
    """公開読取 API が要求を処理できない場合の例外。"""

    def __init__(self, code: MeterPublicApiErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class MeterPublicApiDescription:
    """取得元 DB と公開 API の版情報。"""

    source_series_id: str
    schema_version: int
    api_version: int = METER_PUBLIC_API_VERSION


@dataclass(frozen=True, slots=True)
class MeterPublicDefinition:
    """測定定義のカタログ項目。"""

    measurement_definition_id: str
    display_name: str
    location_id: str
    location_name: str
    unit: str
    category: MeterPublicCategory
    purpose: MeterPublicPurpose
    calculation_method: MeterPublicCalculationMethod
    value_schema: MeterPublicValueSchema
    reading_cycle: MeterPublicReadingCycle
    decimal_places: int | None
    is_active: bool


@dataclass(frozen=True, slots=True)
class MeterPublicFormulaTerm:
    """集計式版に含まれる測定定義。"""

    measurement_definition_id: str
    coefficient: Decimal
    sort_order: int


@dataclass(frozen=True, slots=True)
class MeterPublicFormulaVersion:
    """集計式の有効版。"""

    effective_from_date: date
    is_active: bool
    is_initial: bool
    terms: tuple[MeterPublicFormulaTerm, ...]


@dataclass(frozen=True, slots=True)
class MeterPublicFormula:
    """集計式のカタログ項目と有効版。"""

    formula_id: str
    display_name: str
    unit: str
    category: MeterPublicCategory
    purpose: MeterPublicPurpose
    cycle_group: MeterPublicFormulaCycleGroup
    decimal_places: int | None
    versions: tuple[MeterPublicFormulaVersion, ...]


@dataclass(frozen=True, slots=True)
class MeterPublicCatalog:
    """公開する測定定義と集計式の一覧。"""

    definitions: tuple[MeterPublicDefinition, ...]
    formulas: tuple[MeterPublicFormula, ...]


@dataclass(frozen=True, slots=True)
class MeterPublicReadItem:
    """読取対象と値の種類。"""

    target_type: MeterPublicTargetType
    target_id: str
    value_kind: MeterPublicValueKind
    show_only_on_reading_days: bool = False


@dataclass(frozen=True, slots=True)
class MeterPublicReadRequest:
    """対象業務日の公開読取要求。"""

    business_date: date
    items: tuple[MeterPublicReadItem, ...]


@dataclass(frozen=True, slots=True)
class MeterPublicMissingReason:
    """集計値の不足理由と件数。"""

    code: MeterPublicMissingReasonCode
    count: int


@dataclass(frozen=True, slots=True)
class MeterPublicWarning:
    """公開読取値に付随する警告と件数。"""

    code: MeterPublicWarningCode
    count: int


@dataclass(frozen=True, slots=True)
class MeterPublicInformation:
    """公開読取値に付随する補足情報。"""

    code: MeterPublicInformationCode
    count: int


@dataclass(frozen=True, slots=True)
class MeterPublicReading:
    """当日の検針時間または交換境界の値。"""

    reading_session: str
    scheduled_at: datetime | None
    status: MeterPublicReadingStatus
    value: Decimal | str | None
    planned_reading_id: str | None = None
    meter_id: str | None = None
    replacement_role: MeterPublicReplacementRole | None = None


@dataclass(frozen=True, slots=True)
class MeterPublicUsedFormulaVersion:
    """読取値の算出に使用した集計式版。"""

    formula_id: str
    effective_from_date: date
    measurement_definition_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MeterPublicValue:
    """一つの要求項目に対する提出値と取得根拠。"""

    target_type: MeterPublicTargetType
    target_id: str
    value_kind: MeterPublicValueKind
    status: MeterPublicValueStatus
    value: Decimal | str | None
    unit: str
    decimal_places: int | None
    period_start_date: date
    period_end_date: date
    missing_reasons: tuple[MeterPublicMissingReason, ...] = ()
    warnings: tuple[MeterPublicWarning, ...] = ()
    information: tuple[MeterPublicInformation, ...] = ()
    occurrence_date: date | None = None
    occurrence_at: datetime | None = None
    excluded_day_count: int = 0
    day_readings: tuple[MeterPublicReading, ...] = ()
    used_measurement_definition_ids: tuple[str, ...] = ()
    used_formula_versions: tuple[MeterPublicUsedFormulaVersion, ...] = ()


@dataclass(frozen=True, slots=True)
class MeterPublicReadResponse:
    """公開読取要求への応答。"""

    description: MeterPublicApiDescription
    values: tuple[MeterPublicValue, ...]
    catalog: MeterPublicCatalog
