from __future__ import annotations

from importlib.metadata import entry_points

from building_manager_mini.core.application_contracts import ApplicationRegistration
from building_manager_mini.launcher import ApplicationLauncher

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


def main() -> int:
    registrations = load_registered_applications()
    if len(registrations) != 1:
        raise RuntimeError("共通ホストが起動できるアプリ登録を一つに特定できません。")
    registration = registrations[0]

    def run_legacy_entrypoint() -> int:
        result = registration.legacy_entrypoint()
        if not isinstance(result, int):
            raise TypeError(
                f"アプリの終了コードが整数ではありません: {registration.application_id}"
            )
        return result

    launcher = ApplicationLauncher()
    launcher.register(registration.application_id, run_legacy_entrypoint)
    return launcher.open(registration.application_id)
