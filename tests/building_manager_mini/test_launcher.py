from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace

import pytest

from building_manager_mini import entrypoint
from building_manager_mini.core.application_contracts import ApplicationRegistration
from building_manager_mini.launcher import ApplicationLauncher


def _registration(
    application_id: str,
    legacy_entrypoint: Callable[[], int],
) -> ApplicationRegistration:
    return ApplicationRegistration(
        application_id=application_id,
        display_name=application_id,
        recovery_databases=lambda _root: {},
        screen_opener=lambda runtime: runtime.open_screen(),
        leave_confirmation=lambda runtime, page: runtime.can_leave(page),
        shutdown=lambda runtime: runtime.shutdown(),
        legacy_entrypoint=legacy_entrypoint,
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
        load=lambda: lambda: _registration("meter-reading", lambda: 23),
    )
    monkeypatch.setattr(entrypoint, "entry_points", lambda **kwargs: [entry])

    assert entrypoint.main() == 23


def test_module_entry_point_rejects_missing_or_ambiguous_applications(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(entrypoint, "entry_points", lambda **kwargs: [])
    with pytest.raises(RuntimeError, match="登録がありません"):
        entrypoint.main()

    entries = [
        SimpleNamespace(name="first", load=lambda: lambda: _registration("first", lambda: 0)),
        SimpleNamespace(name="second", load=lambda: lambda: _registration("second", lambda: 0)),
    ]
    monkeypatch.setattr(entrypoint, "entry_points", lambda **kwargs: entries)
    with pytest.raises(RuntimeError, match="一つに特定"):
        entrypoint.main()


def test_module_entry_point_rejects_invalid_registration(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = SimpleNamespace(name="invalid", load=lambda: lambda: object())
    monkeypatch.setattr(entrypoint, "entry_points", lambda **kwargs: [entry])

    with pytest.raises(TypeError, match="登録の型"):
        entrypoint.load_registered_applications()


def test_registration_load_does_not_invoke_database_registrar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    registration = _registration("example", lambda: 0)
    registration = ApplicationRegistration(
        application_id=registration.application_id,
        display_name=registration.display_name,
        recovery_databases=lambda _root: events.append("database-registrar") or {},
        screen_opener=registration.screen_opener,
        leave_confirmation=registration.leave_confirmation,
        shutdown=registration.shutdown,
        legacy_entrypoint=registration.legacy_entrypoint,
    )
    entry = SimpleNamespace(name="example", load=lambda: lambda: registration)
    monkeypatch.setattr(entrypoint, "entry_points", lambda **kwargs: [entry])

    assert entrypoint.load_registered_applications() == (registration,)
    assert events == []
