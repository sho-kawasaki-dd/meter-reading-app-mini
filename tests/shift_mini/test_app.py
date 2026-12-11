from shift_mini.app import register_application


def test_shift_application_registration_is_loadable() -> None:
    registration = register_application()

    assert registration.application_id == "shift"
    assert registration.display_name == "シフト管理"
    assert registration.legacy_restore_database is None
    assert registration.database_migrations == {}
