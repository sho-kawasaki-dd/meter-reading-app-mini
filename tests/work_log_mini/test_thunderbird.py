from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from work_log_mini.core.contracts import StaffRecord
from work_log_mini.core.mail_contracts import MailComposeRequest
from work_log_mini.core.mail_service import _verification_error
from work_log_mini.mail_compose import thunderbird
from work_log_mini.mail_compose.thunderbird import ThunderbirdComposer, build_command
from work_log_mini.mail_compose.thunderbird_profile import (
    ProfileError,
    read_identity_addresses,
    resolve_profile,
)
from work_log_mini.ui.thunderbird_settings_dialog import ThunderbirdSettingsDialog

PREFS = """\
user_pref("mail.accountmanager.accounts", "account1,account2");
user_pref("mail.account.account1.identities", "id1,id2");
user_pref("mail.identity.id1.useremail", "Sender@example.invalid");
user_pref("mail.identity.id2.useremail", "second@example.invalid");
user_pref("mail.identity.orphan.useremail", "orphan@example.invalid");
"""


@pytest.fixture
def paths(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    exe = tmp_path / "thunderbird.exe"
    exe.touch()
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "prefs.js").write_text(PREFS, encoding="utf-8")
    attachment = tmp_path / "添付 日本語,'百分率%#.pdf"
    attachment.touch()
    body = tmp_path / "本文.txt"
    body.touch()
    return exe, profile, attachment, body


def request(paths: tuple[Path, Path, Path, Path]) -> MailComposeRequest:
    _, _, attachment, body = paths
    return MailComposeRequest(
        "Sender@example.invalid",
        ("one@example.invalid", "two@example.invalid"),
        ("cc@example.invalid",),
        ("bcc@example.invalid",),
        "【日誌】安全な件名",
        body,
        attachment,
    )


def test_detection_order_and_manual(paths, tmp_path: Path) -> None:
    exe, _, _, _ = paths
    other = tmp_path / "program" / "Mozilla Thunderbird" / "thunderbird.exe"
    other.parent.mkdir(parents=True)
    other.touch()
    detect = thunderbird.detect_executable
    env = {"ProgramFiles": str(other.parents[1])}

    def candidates():
        return [str(tmp_path / "missing"), str(exe)]

    assert detect(None, platform="win32", environment=env, registry_candidates=candidates) == exe
    assert detect(other, platform="win32", environment=env, registry_candidates=candidates) == other
    assert (
        detect(
            tmp_path / "missing.exe",
            platform="win32",
            environment=env,
            registry_candidates=candidates,
        )
        is None
    )
    assert detect(None, platform="linux", environment=env, registry_candidates=candidates) is None
    assert detect(None, platform="win32", environment=env, registry_candidates=lambda: []) == other
    assert detect(None, platform="win32", environment={}, registry_candidates=lambda: []) is None


def test_unsupported_platform_message(monkeypatch) -> None:
    monkeypatch.setattr("work_log_mini.core.mail_service.sys.platform", "linux")
    assert "Windows 以外に対応していません" in _verification_error("executable_missing")


def test_registry_detection_order_without_host_registry(monkeypatch) -> None:
    registry = MagicMock()
    registry.HKEY_CURRENT_USER = 1
    registry.HKEY_LOCAL_MACHINE = 2
    registry.OpenKey.return_value.__enter__.return_value = object()
    registry.QueryValueEx.side_effect = [("user-app", 1), ("machine-app", 1)] + [("mozilla", 1)] * 4
    registry.QueryInfoKey.return_value = (1, 0, 0)
    registry.EnumKey.return_value = "version"
    monkeypatch.setattr(thunderbird, "winreg", registry, raising=False)
    monkeypatch.setattr(thunderbird.sys, "platform", "win32")
    assert list(thunderbird._registry_candidates()) == ["user-app", "machine-app"] + ["mozilla"] * 4
    registry.OpenKey.side_effect = OSError("not found")
    assert list(thunderbird._registry_candidates()) == []


def test_profile_defaults_and_manual(tmp_path: Path) -> None:
    root = tmp_path / "Thunderbird"
    first = root / "Profiles" / "first"
    second = root / "Profiles" / "second"
    first.mkdir(parents=True)
    second.mkdir()
    (root / "profiles.ini").write_text(
        "[Profile0]\nIsRelative=1\nPath=Profiles/first\nDefault=1\n", encoding="utf-8"
    )
    assert resolve_profile(tmp_path) == first
    assert resolve_profile(None, second) == second
    (root / "profiles.ini").write_text("[InstallA]\nDefault=Profiles/second\n", encoding="utf-8")
    assert resolve_profile(tmp_path) == second
    (root / "installs.ini").write_text("[HASH]\nDefault=Profiles/second\n", encoding="utf-8")
    assert resolve_profile(tmp_path) == second
    (root / "installs.ini").write_text(
        "[InstallA]\nDefault=Profiles/second\n[InstallB]\nDefault=Profiles/first\n",
        encoding="utf-8",
    )
    with pytest.raises(ProfileError):
        resolve_profile(tmp_path)
    with pytest.raises(ProfileError):
        resolve_profile(None)
    with pytest.raises(ProfileError):
        resolve_profile(None, Path("relative"))
    (root / "installs.ini").write_text("invalid", encoding="utf-8")
    with pytest.raises(ProfileError):
        resolve_profile(tmp_path)


def test_profile_missing_bad_defaults_and_absolute(tmp_path: Path) -> None:
    root = tmp_path / "Thunderbird"
    root.mkdir()
    ini = root / "profiles.ini"
    with pytest.raises(ProfileError):
        resolve_profile(tmp_path)
    for data in (
        "[Profile0]\nDefault=1\n",
        "[Profile0]\nDefault=1\nIsRelative=1\nPath=/absolute\n",
        "[Profile0]\nDefault=1\nIsRelative=0\nPath=relative\n",
        "[Profile0]\nDefault=1\nIsRelative=1\nPath=missing\n",
        "[Profile0]\nDefault=0\nIsRelative=1\nPath=missing\n",
    ):
        ini.write_text(data, encoding="utf-8")
        with pytest.raises(ProfileError):
            resolve_profile(tmp_path)
    profile = tmp_path / "absolute"
    profile.mkdir()
    ini.write_text(f"[Profile0]\nDefault=1\nIsRelative=0\nPath={profile}\n", encoding="utf-8")
    assert resolve_profile(tmp_path) == profile


def test_prefs_reads_only_listed_accounts(paths) -> None:
    _, profile, _, _ = paths
    with (profile / "prefs.js").open("a", encoding="utf-8") as file:
        file.write('// user_pref("mail.accountmanager.accounts", "ignored");\n')
    assert read_identity_addresses(profile) == ("Sender@example.invalid", "second@example.invalid")


@pytest.mark.parametrize(
    "prefs",
    [
        "",
        'user_pref("mail.accountmanager.accounts", "account1"); // comment',
        'user_pref("mail.accountmanager.accounts", "account" + "1");',
        r'user_pref("mail.accountmanager.accounts", "\x61");',
        'user_pref("mail.accountmanager.accounts", "account1");\n'
        'user_pref("mail.accountmanager.accounts", "account2");',
        'user_pref("mail.accountmanager.accounts", 42);',
        'user_pref("mail.accountmanager.accounts", "account1,");',
        'user_pref("mail.accountmanager.accounts", "account1");\n'
        'user_pref("mail.account.account1.identities", "id1");',
        PREFS.replace("Sender@example.invalid", "invalid address"),
    ],
)
def test_prefs_rejects_malformed_input(paths, prefs: str) -> None:
    _, profile, _, _ = paths
    (profile / "prefs.js").write_text(prefs, encoding="utf-8")
    with pytest.raises(ProfileError):
        read_identity_addresses(profile)


def test_prefs_size_encoding_and_missing(paths, monkeypatch) -> None:
    _, profile, _, _ = paths
    prefs = profile / "prefs.js"
    monkeypatch.setattr("work_log_mini.mail_compose.thunderbird_profile._MAX_PREFS_BYTES", 10)
    with pytest.raises(ProfileError):
        read_identity_addresses(profile)
    prefs.write_bytes(b"\xff")
    with pytest.raises(ProfileError):
        read_identity_addresses(profile)
    prefs.unlink()
    with pytest.raises(ProfileError):
        read_identity_addresses(profile)


def test_build_command_and_encoding(paths) -> None:
    exe, profile, _, body = paths
    args = build_command(exe, profile, request(paths))
    assert args[:4] == [str(exe), "-profile", str(profile), "-compose"]
    compose = args[4]
    assert "to='one@example.invalid,two@example.invalid'" in compose
    assert f"message='{body}'" in compose
    for value in ("%20", "%2C", "%27", "%25", "%23"):
        assert value in compose
    assert "format=" not in compose
    assert "message=" not in build_command(exe, profile, replace(request(paths), body_path=None))[4]


@pytest.mark.parametrize("subject", ["bad'", 'bad"', "bad,", "bad;", "bad\\", "bad\n", "a" * 251])
def test_invalid_subject_rejected(paths, subject: str) -> None:
    exe, profile, _, _ = paths
    with pytest.raises(ValueError):
        build_command(exe, profile, replace(request(paths), subject=subject))


def test_invalid_command_inputs(paths, tmp_path: Path) -> None:
    exe, profile, _, body = paths
    req = request(paths)
    for invalid in (
        replace(req, to=()),
        replace(req, to=("bad,cc@example.invalid",)),
        replace(req, sender_address="missing"),
        replace(req, attachment_path=tmp_path / "missing.pdf"),
        replace(req, body_path=tmp_path / "missing.txt"),
    ):
        with pytest.raises(ValueError):
            build_command(exe, profile, invalid)
    bad_body = body.parent / "bad'body.txt"
    bad_body.touch()
    with pytest.raises(ValueError):
        build_command(exe, profile, replace(req, body_path=bad_body))
    with pytest.raises(ValueError):
        build_command(tmp_path / "missing.exe", profile, req)
    with pytest.raises(ValueError):
        build_command(exe, tmp_path / "missing", req)


def test_command_length_boundary(paths) -> None:
    exe, profile, _, _ = paths
    req = request(paths)
    address = "x" * 60 + "@example.invalid"
    long_req = req
    length = 0
    for count in range(300, 390):
        long_req = replace(req, to=(address,) * count, subject="")
        args = build_command(exe, profile, long_req)
        length = len(subprocess.list2cmdline(args).encode("utf-16-le")) // 2
        if 0 < 29999 - length <= 250:
            break
    assert 0 < 29999 - length <= 250
    below = replace(long_req, subject="x" * (29999 - length))
    args = build_command(exe, profile, below)
    assert len(subprocess.list2cmdline(args).encode("utf-16-le")) // 2 == 29999
    with pytest.raises(ValueError):
        build_command(exe, profile, replace(below, subject=below.subject + "x"))
    with pytest.raises(ValueError):
        build_command(exe, profile, replace(below, subject=below.subject[:-1] + "😀"))


def test_verify_recheck_and_popen(paths) -> None:
    exe, profile, _, _ = paths
    calls = []

    class Process:
        def poll(self):
            return None

    def popen(args, *, shell):
        calls.append((args, shell))
        return Process()

    composer = ThunderbirdComposer(
        executable=exe,
        profile=profile,
        platform="win32",
        environment={},
        popen=popen,
        process_check=lambda: False,
    )
    assert (
        composer.verify_sender("sender@EXAMPLE.invalid").identity_address
        == "Sender@example.invalid"
    )
    assert composer.verify_sender("orphan@example.invalid").failure == "identity_mismatch"
    start = composer.request_compose(request(paths))
    assert start.process is not None
    assert calls[0][0][:3] == [str(exe), "-profile", str(profile)]
    assert calls[0][1] is False
    assert (
        composer.request_compose(
            replace(request(paths), sender_address="sender@example.invalid")
        ).failure
        == "identity_mismatch"
    )
    (profile / "prefs.js").write_text(
        PREFS.replace("Sender@example.invalid", "other@example.invalid")
    )
    assert composer.request_compose(request(paths)).failure == "identity_mismatch"
    assert len(calls) == 1
    (profile / "prefs.js").unlink()
    assert composer.verify_sender("sender@example.invalid").failure == "profile_unavailable"
    assert composer.request_compose(request(paths)).failure == "profile_unavailable"
    exe.unlink()
    assert composer.verify_sender("sender@example.invalid").failure == "executable_missing"
    assert composer.request_compose(request(paths)).failure == "executable_missing"


def test_launch_failure_classification(paths) -> None:
    exe, profile, _, _ = paths

    def fail(*args, **kwargs):
        raise OSError("起動失敗")

    composer = ThunderbirdComposer(
        executable=exe,
        profile=profile,
        platform="win32",
        environment={},
        popen=fail,
        process_check=lambda: False,
    )
    assert (
        composer.request_compose(replace(request(paths), subject="bad;")).failure
        == "invalid_arguments"
    )
    assert composer.request_compose(request(paths)).failure == "process_error"


def test_automatic_profile_is_revalidated_and_used(paths, tmp_path: Path) -> None:
    exe, profile, _, _ = paths
    root = tmp_path / "Thunderbird"
    root.mkdir()
    (root / "profiles.ini").write_text(
        f"[Profile0]\nDefault=1\nIsRelative=0\nPath={profile}\n", encoding="utf-8"
    )
    arguments = []

    class Process:
        def poll(self):
            return None

    def popen(args, *, shell):
        assert shell is False
        arguments.append(args)
        return Process()

    composer = ThunderbirdComposer(
        platform="win32",
        environment={"APPDATA": str(tmp_path)},
        registry_candidates=lambda: [str(exe)],
        popen=popen,
        process_check=lambda: False,
    )
    assert (
        composer.verify_sender("sender@example.invalid").identity_address
        == "Sender@example.invalid"
    )
    assert composer.request_compose(request(paths)).process is not None
    assert arguments[0][2] == str(profile)


def test_changed_automatic_profile_is_verified_before_launch(paths, tmp_path: Path) -> None:
    exe, profile, _, _ = paths
    other = tmp_path / "other"
    other.mkdir()
    (other / "prefs.js").write_text(
        PREFS.replace("Sender@example.invalid", "other@example.invalid"), encoding="utf-8"
    )
    root = tmp_path / "Thunderbird"
    root.mkdir()
    ini = root / "profiles.ini"

    def select(path: Path) -> None:
        ini.write_text(f"[Profile0]\nDefault=1\nIsRelative=0\nPath={path}\n", encoding="utf-8")

    calls = []

    class Process:
        def poll(self):
            return None

    def popen(args, *, shell):
        calls.append((args, shell))
        return Process()

    select(profile)
    composer = ThunderbirdComposer(
        platform="win32",
        environment={"APPDATA": str(tmp_path)},
        registry_candidates=lambda: [str(exe)],
        popen=popen,
        process_check=lambda: False,
    )
    assert composer.verify_sender("sender@example.invalid").identity_address == (
        "Sender@example.invalid"
    )
    select(other)
    assert composer.request_compose(request(paths)).failure == "identity_mismatch"
    assert not calls
    (other / "prefs.js").write_text(PREFS, encoding="utf-8")
    assert composer.request_compose(request(paths)).process is not None
    assert calls[0][0][:3] == [str(exe), "-profile", str(other)]
    assert calls[0][1] is False


@pytest.mark.parametrize(
    ("check", "failure"),
    [
        (lambda: True, "thunderbird_running"),
        (MagicMock(side_effect=OSError("snapshot error")), "process_check_failed"),
    ],
)
def test_existing_process_or_check_failure_prevents_launch(paths, check, failure) -> None:
    exe, profile, _, _ = paths
    popen = MagicMock()
    composer = ThunderbirdComposer(
        executable=exe,
        profile=profile,
        platform="win32",
        popen=popen,
        process_check=check,
    )
    assert composer.configured(exe, profile).request_compose(request(paths)).failure == failure
    popen.assert_not_called()


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["other.exe", "THUNDERBIRD.EXE"], True),
        (["ThunderbirdPortable.exe"], True),
        (["other.exe"], False),
        ([], False),
    ],
)
def test_process_snapshot_detects_thunderbird(monkeypatch, names, expected) -> None:
    kernel = MagicMock()
    kernel.CreateToolhelp32Snapshot.return_value = 123
    remaining = iter(names)

    def next_process(_handle, pointer):
        name = next(remaining, None)
        if name is None:
            return 0
        pointer._obj.szExeFile = name
        return 1

    kernel.Process32FirstW.side_effect = next_process
    kernel.Process32NextW.side_effect = next_process
    monkeypatch.setattr(thunderbird.ctypes, "WinDLL", lambda *a, **k: kernel, raising=False)
    monkeypatch.setattr(thunderbird.ctypes, "get_last_error", lambda: 18, raising=False)
    assert thunderbird._thunderbird_running() is expected
    kernel.CloseHandle.assert_called_once_with(123)


@pytest.mark.parametrize("stage", ["snapshot", "enumeration", "next", "close"])
def test_process_snapshot_errors_are_not_treated_as_not_running(monkeypatch, stage) -> None:
    kernel = MagicMock()
    kernel.CreateToolhelp32Snapshot.return_value = (
        thunderbird._INVALID_HANDLE if stage == "snapshot" else 123
    )
    kernel.Process32FirstW.return_value = stage == "next"
    kernel.Process32NextW.return_value = 0
    kernel.CloseHandle.return_value = stage != "close"
    monkeypatch.setattr(thunderbird.ctypes, "WinDLL", lambda *a, **k: kernel, raising=False)
    monkeypatch.setattr(
        thunderbird.ctypes, "get_last_error", lambda: 5 if stage != "close" else 18, raising=False
    )
    monkeypatch.setattr(
        thunderbird.ctypes, "WinError", lambda code: OSError(code, "test"), raising=False
    )
    with pytest.raises(OSError):
        thunderbird._thunderbird_running()
    if stage != "snapshot":
        kernel.CloseHandle.assert_called_once_with(123)


def test_settings_display_verify_and_save_manual_or_automatic(paths, qtbot, monkeypatch) -> None:
    exe, profile, _, _ = paths
    composer = ThunderbirdComposer(
        platform="win32", environment={}, registry_candidates=lambda: [str(exe)]
    )
    saved = []
    staff = [StaffRecord("staff", "担当", True, "sender@example.invalid")]
    dialog = ThunderbirdSettingsDialog(
        composer, str(exe), str(profile), staff, "staff", lambda a, b: saved.append((a, b))
    )
    qtbot.addWidget(dialog)
    assert dialog.identities.count() == 2
    assert "一致する ID があります" in dialog.sender_status.text()
    dialog.save_button.click()
    assert saved == [(exe, profile)]

    dialog = ThunderbirdSettingsDialog(
        composer, str(exe), str(profile), staff, "staff", lambda a, b: saved.append((a, b))
    )
    qtbot.addWidget(dialog)
    dialog.profile.clear()
    assert dialog.identities.count() == 0
    dialog._refresh()
    assert "一致する ID を確認できません" in dialog.sender_status.text()
    dialog.executable.clear()
    dialog.save_button.click()
    assert saved[-1] == (None, None)

    unsupported = ThunderbirdComposer(platform="linux", environment={})
    dialog = ThunderbirdSettingsDialog(
        unsupported, None, None, staff, "staff", lambda a, b: saved.append((a, b))
    )
    qtbot.addWidget(dialog)
    assert "Windows 以外に対応していません" in dialog.executable_status.text()
