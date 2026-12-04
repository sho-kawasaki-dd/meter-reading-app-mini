"""検針連動の画面表示に使う履歴参照。"""

from __future__ import annotations

from datetime import date

from meter_reading_mini.app_context import AppContext


def source_definition_at(
    services: AppContext, linked_definition_id: str, business_date: date
) -> str | None:
    return services.measurement_definition_links.get_source_definition_id(
        linked_definition_id, business_date
    )


def linked_definitions_at(
    services: AppContext, source_definition_id: str, business_date: date
) -> tuple[str, ...]:
    return tuple(
        services.measurement_definition_links.list_linked_definition_ids(
            source_definition_id, business_date
        )
    )


def link_group_source_map(
    services: AppContext, definition_ids: set[str], business_date: date
) -> dict[str, str]:
    incoming: dict[str, str] = {}
    for definition_id in definition_ids:
        source_id = source_definition_at(services, definition_id, business_date)
        if source_id is not None:
            incoming[definition_id] = source_id
    return incoming
