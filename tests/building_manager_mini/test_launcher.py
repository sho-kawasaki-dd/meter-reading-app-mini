from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from types import SimpleNamespace

import pytest

from building_manager_mini import entrypoint
from building_manager_mini.core.application_contracts import ApplicationRegistration
from building_manager_mini.launcher import ApplicationLauncher


def _registration(
    application_id: str,
    display_name: str | None = None,
    diagnostic_handler: Callable[[Sequence[str]], int | None] | None = None,
) -> ApplicationRegistration:
    class Runtime:
        def open_screen(self) -> object:
            return None

        def can_leave(self, page: object) -> bool:
            del page
            return True

        def shutdown(self) -> None:
            return

    runtime = Runtime()
    return ApplicationRegistration(
        application_id=application_id,
        display_name=application_id if display_name is None else display_name,
        recovery_databases=lambda _root: {},
        backup_databases=lambda _root: {},
        create_runtime=lambda *_args, **_kwargs: runtime,
        initialize_application=lambda _paths, _application: None,
        screen_opener=lambda runtime: runtime.open_screen(),
        leave_confirmation=lambda runtime, page: runtime.can_leave(page),
        shutdown=lambda runtime: runtime.shutdown(),
        has_business_date_dependencies=lambda _paths: False,
        reload_common_settings=lambda _runtime: None,
        prepare_common_settings=lambda _paths, _legacy: None,
        skip_automatic_backup=lambda _paths, _snapshots: False,
        diagnostic_handler=diagnostic_handler,
    )


def test_open_invokes_registered_application_and_returns_result() -> None:
    events: list[str] = []
    launcher = ApplicationLauncher()
    launcher.register("example", lambda: events.append("opened") or 23)

    assert launcher.open("example") == 23
    assert events == ["opened"]


def test_register_rejects_empty_and_duplicate_application_ids() -> None:
    launcher = ApplicationLauncher()
    launcher.register("example", lambda: 0)

    with pytest.raises(ValueError, match="空"):
        launcher.register("", lambda: 0)
    with pytest.raises(ValueError, match="既に登録"):
        launcher.register("example", lambda: 0)


def test_open_rejects_unregistered_application() -> None:
    with pytest.raises(LookupError, match="未登録"):
        ApplicationLauncher().open("missing")


def test_module_entry_point_loads_registered_application(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = SimpleNamespace(
        name="meter-reading",
        load=lambda: lambda: _registration("meter-reading"),
    )
    monkeypatch.setattr(entrypoint, "entry_points", lambda **kwargs: [entry])
    seen: list[ApplicationRegistration] = []
    monkeypatch.setattr(
        entrypoint, "run_host", lambda registrations, **kwargs: seen.extend(registrations) or 23
    )

    assert entrypoint.main() == 23
    assert [registration.application_id for registration in seen] == ["meter-reading"]


def test_diagnostic_handler_runs_before_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    registration = _registration(
        "work-log",
        diagnostic_handler=lambda arguments: events.append("diagnostic") or 0,
    )
    monkeypatch.setattr(entrypoint.sys, "argv", ["building_manager_mini", "--diagnose-pdf"])
    monkeypatch.setattr(
        entrypoint,
        "run_host",
        lambda *_args, **_kwargs: pytest.fail("診断時に通常起動してはいけません"),
    )

    assert entrypoint.main([registration]) == 0
    assert events == ["diagnostic"]


def test_module_entry_point_rejects_missing_or_ambiguous_applications(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(entrypoint, "entry_points", lambda **kwargs: [])
    with pytest.raises(RuntimeError, match="登録がありません"):
        entrypoint.main()

    entries = [
        SimpleNamespace(name="first", load=lambda: lambda: _registration("first")),
        SimpleNamespace(name="second", load=lambda: lambda: _registration("second")),
    ]
    monkeypatch.setattr(entrypoint, "entry_points", lambda **kwargs: entries)
    seen: list[ApplicationRegistration] = []
    monkeypatch.setattr(
        entrypoint, "run_host", lambda registrations, **kwargs: seen.extend(registrations) or 0
    )
    assert entrypoint.main() == 0
    assert [registration.application_id for registration in seen] == ["first", "second"]


def test_module_entry_point_rejects_invalid_registration(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = SimpleNamespace(name="invalid", load=lambda: lambda: object())
    monkeypatch.setattr(entrypoint, "entry_points", lambda **kwargs: [entry])

    with pytest.raises(TypeError, match="登録の型"):
        entrypoint.load_registered_applications()


@pytest.mark.parametrize(
    ("application_data", "message"),
    [
        ([("same-id", "first"), ("same-id", "second")], "アプリ識別子が重複"),
        ([("first", "same-name"), ("second", "same-name")], "アプリ表示名が重複"),
    ],
)
def test_module_entry_point_rejects_duplicate_identity(
    monkeypatch: pytest.MonkeyPatch,
    application_data: list[tuple[str, str]],
    message: str,
) -> None:
    registrations = [
        _registration(application_id, display_name)
        for application_id, display_name in application_data
    ]
    entries = [
        SimpleNamespace(name=f"entry-{index}", load=lambda value=value: lambda: value)
        for index, value in enumerate(registrations)
    ]
    monkeypatch.setattr(entrypoint, "entry_points", lambda **kwargs: entries)

    with pytest.raises(ValueError, match=message):
        entrypoint.load_registered_applications()


def test_registration_load_does_not_invoke_database_registrar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    registration = _registration("example")
    registration = ApplicationRegistration(
        application_id=registration.application_id,
        display_name=registration.display_name,
        recovery_databases=lambda _root: events.append("database-registrar") or {},
        backup_databases=lambda _root: events.append("backup-registrar") or {},
        create_runtime=registration.create_runtime,
        initialize_application=registration.initialize_application,
        screen_opener=registration.screen_opener,
        leave_confirmation=registration.leave_confirmation,
        shutdown=registration.shutdown,
        has_business_date_dependencies=registration.has_business_date_dependencies,
        reload_common_settings=registration.reload_common_settings,
        prepare_common_settings=registration.prepare_common_settings,
        skip_automatic_backup=registration.skip_automatic_backup,
    )
    entry = SimpleNamespace(name="example", load=lambda: lambda: registration)
    monkeypatch.setattr(entrypoint, "entry_points", lambda **kwargs: [entry])

    assert entrypoint.load_registered_applications() == (registration,)
    assert events == []


@pytest.mark.parametrize(
    "field",
    [
        "backup_databases",
        "has_business_date_dependencies",
        "reload_common_settings",
        "prepare_common_settings",
    ],
)
def test_registration_rejects_invalid_settings_callbacks(field: str) -> None:
    with pytest.raises(TypeError, match="呼び出し可能"):
        replace(_registration("example"), **{field: None})
