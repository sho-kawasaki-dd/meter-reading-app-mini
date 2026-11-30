from __future__ import annotations

from collections.abc import Sequence
from importlib.metadata import entry_points

from building_manager_mini.core.application_contracts import ApplicationRegistration
from building_manager_mini.ui.host_runner import HostDependencies, run_host

_APPLICATION_ENTRY_POINT_GROUP = "building_manager_mini.application"


def load_registered_applications() -> tuple[ApplicationRegistration, ...]:
    registrations: list[ApplicationRegistration] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    for application_entry in entry_points(group=_APPLICATION_ENTRY_POINT_GROUP):
        registration_factory = application_entry.load()
        if not callable(registration_factory):
            raise TypeError(f"アプリ登録関数が呼び出し可能ではありません: {application_entry.name}")
        registration = registration_factory()
        if not isinstance(registration, ApplicationRegistration):
            raise TypeError(f"アプリ登録の型が不正です: {application_entry.name}")
        if not registration.application_id or not registration.display_name:
            raise ValueError(f"アプリ登録の識別子または表示名が空です: {application_entry.name}")
        if registration.application_id in seen_ids:
            raise ValueError(f"アプリ識別子が重複しています: {registration.application_id}")
        if registration.display_name in seen_names:
            raise ValueError(f"アプリ表示名が重複しています: {registration.display_name}")
        seen_ids.add(registration.application_id)
        seen_names.add(registration.display_name)
        registrations.append(registration)
    if not registrations:
        raise RuntimeError("起動するアプリの登録がありません。")
    return tuple(registrations)


def main(
    registrations: Sequence[ApplicationRegistration] | None = None,
    *,
    dependencies: HostDependencies | None = None,
) -> int:
    return run_host(
        tuple(registrations) if registrations is not None else load_registered_applications(),
        dependencies=dependencies,
    )
