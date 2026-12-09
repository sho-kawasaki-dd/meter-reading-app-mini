"""試作の生成物と起動引数を、Thunderbird を起動せずに確認する。"""

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from prototypes.bm_phase8 import thunderbird_spike as spike


def test_prepare_refuses_overwrite_and_uses_dummy_accounts(tmp_path: Path) -> None:
    root = tmp_path / "spike"
    spike.prepare(root)
    prefs = (root / "profile-a" / "prefs.js").read_text(encoding="utf-8")
    assert '"mail.accountmanager.accounts", "account1"' in prefs
    assert '"mail.account.account1.identities", "id1,id2"' in prefs
    assert '"mail.identity.id1.useremail", "sender@example.invalid"' in prefs
    assert '"mail.smtpserver.smtp1.hostname", "127.0.0.1"' in prefs
    with pytest.raises(FileExistsError):
        spike.prepare(root)


def test_launch_requires_portable_and_profile_inside_spike(tmp_path: Path) -> None:
    root = tmp_path / "spike"
    spike.prepare(root)
    exe = root / "portable" / "app" / "thunderbird.exe"
    exe.parent.mkdir()
    exe.touch()
    assert spike.validate_root(root, "profile-a", exe) == root / "profile-a"
    other = tmp_path / "thunderbird.exe"
    other.touch()
    with pytest.raises(ValueError):
        spike.validate_root(root, "profile-a", other)
    with pytest.raises(ValueError):
        spike.validate_root(root, "other", exe)


def test_launch_passes_argument_list_and_reports_timeout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "spike"
    spike.prepare(root)
    exe = root / "portable" / "thunderbird.exe"
    exe.touch()
    with (
        patch.object(spike.sys, "platform", "win32"),
        patch.object(spike.subprocess, "Popen") as popen,
    ):
        popen.return_value.wait.side_effect = subprocess.TimeoutExpired("thunderbird", 5)
        spike.launch(root, exe, "profile-a", "body-utf8", True, 5)
    args = popen.call_args.args[0]
    assert args[:4] == [str(exe), "-no-remote", "-profile", str(root / "profile-a")]
    assert args[4] == "-compose"
    assert "to='to1@example.invalid,to2@example.invalid'" in args[5]
    assert "message='file:" in args[5]
    assert "%27" in args[5] and "%23" in args[5]
    assert popen.call_args.kwargs == {"shell": False}
    assert "ランチャーは実行中" in capsys.readouterr().out
