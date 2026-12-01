from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QWidget

from building_manager_mini.core.application_contracts import (
    ApplicationRegistration,
    RegisteredDatabase,
)
from building_manager_mini.paths import AppPaths, StartupPaths
from building_manager_mini.ui.application_host import ApplicationHostWindow
from building_manager_mini.ui.application_selection import ApplicationChoice
from building_manager_mini.ui.host_runner import HostDependencies, run_host


class _Lock:
    def __init__(self, events: list[str], name: str) -> None:
        self.events = events
        self.name = name

    def try_acquire(self, timeout_ms: int = 100) -> bool:
        self.events.append(f"{self.name}.acquire")
        return True

    def release(self) -> None:
        self.events.append(f"{self.name}.release")


def _registration(
    events: list[str],
    page: QWidget,
) -> ApplicationRegistration:
    class Runtime:
        def open_screen(self) -> QWidget:
            events.append("screen.open")
            return page

        def can_leave(self, page: object) -> bool:
            del page
            events.append("screen.leave")
            return True

        def shutdown(self, *, allow_restart: bool = True) -> None:
            events.append(f"runtime.shutdown:{allow_restart}")
            page.close()

    return ApplicationRegistration(
        application_id="example",
        display_name="例示",
        recovery_databases=lambda root: {
            "example": RegisteredDatabase(root / "example.db", lambda _path: None)
        },
        backup_databases=lambda _root: {},
        create_runtime=lambda _paths, _legacy_path, *, open_common_settings: (
            events.append("runtime.create") or Runtime()
        ),
        initialize_application=lambda _paths, _application: events.append("application.initialize"),
        screen_opener=lambda runtime: runtime.open_screen(),
        leave_confirmation=lambda runtime, current_page: runtime.can_leave(current_page),
        shutdown=lambda runtime, *, allow_restart=True: runtime.shutdown(
            allow_restart=allow_restart
        ),
        restore_failure_reporter=lambda error: pytest.fail(str(error)),
        restart_failure_reporter=lambda error, backup_path: pytest.fail(f"{error}: {backup_path}"),
        restart_target=True,
        has_business_date_dependencies=lambda _paths: False,
        reload_common_settings=lambda _runtime: None,
        prepare_common_settings=lambda _paths, _legacy: None,
    )


def test_host_runs_registered_callbacks_and_persists_selection(
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []
    lock = _Lock(events, "lock")
    guard = _Lock(events, "guard")
    page = QWidget()
    registration = _registration(events, page)
    hosts: list[ApplicationHostWindow] = []

    def create_host(
        applications: Sequence[ApplicationChoice],
        *,
        opener: Callable[[str], QWidget],
        on_selected: Callable[[str], None],
        on_error: Callable[[Exception], None],
        can_leave: Callable[[str, QWidget], bool],
        last_application: str | None = None,
    ) -> ApplicationHostWindow:
        host = ApplicationHostWindow(
            applications,
            opener=opener,
            on_selected=on_selected,
            on_error=on_error,
            can_leave=can_leave,
            last_application=last_application,
        )
        hosts.append(host)
        return host

    def recovery(
        pending_path: Path,
        safety_root: Path,
        databases: Mapping[str, RegisteredDatabase],
        *,
        validate_set: Callable[[], None],
    ) -> bool:
        del pending_path, safety_root
        events.append("recovery")
        assert set(databases) == {"common", "example"}
        validate_set()
        return False

    def run_loop(application: QApplication) -> int:
        events.append("event-loop")
        assert hosts
        host = hosts[-1]
        assert host.current_page is page
        return 0

    result = run_host(
        (registration,),
        paths,
        dependencies=HostDependencies(
            path_resolver=lambda _environment: StartupPaths(paths, None),
            lock_factory=lambda _path: lock,
            installation_guard_factory=lambda: guard,
            directory_ensurer=lambda paths: events.append("directories"),
            logging_configurator=lambda **_kwargs: events.append("logging"),
            recovery_handler=recovery,
            application_factory=lambda: qapp,
            application_selector=lambda applications, *, last_application=None: (
                events.append("select")
                or (applications[0][0] if last_application is None else last_application)
            ),
            event_loop_runner=run_loop,
            application_window_factory=create_host,
        ),
    )

    assert result == 0
    assert paths.ui_settings_path.is_file()
    assert events == [
        "lock.acquire",
        "guard.acquire",
        "directories",
        "logging",
        "recovery",
        "application.initialize",
        "select",
        "runtime.create",
        "screen.open",
        "event-loop",
        "runtime.shutdown:False",
        "lock.release",
        "guard.release",
    ]


def test_unknown_selected_application_fails_and_releases_both_locks(
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []
    errors: list[str] = []
    registration = _registration(events, QWidget())
    dependencies = HostDependencies(
        path_resolver=lambda _environment: StartupPaths(paths, None),
        lock_factory=lambda _path: _Lock(events, "lock"),
        installation_guard_factory=lambda: _Lock(events, "guard"),
        directory_ensurer=lambda paths: events.append("directories"),
        logging_configurator=lambda **_kwargs: events.append("logging"),
        application_factory=lambda: qapp,
        application_selector=lambda applications, *, last_application=None: "not-registered",
        startup_error_reporter=lambda message, **_kwargs: errors.append(message),
    )

    assert run_host((registration,), paths, dependencies=dependencies) == 1
    assert events == [
        "lock.acquire",
        "guard.acquire",
        "directories",
        "logging",
        "application.initialize",
        "lock.release",
        "guard.release",
    ]
    assert errors and "not-registered" in errors[0]
