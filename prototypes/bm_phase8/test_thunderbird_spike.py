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


@pytest.mark.parametrize(
    ("case", "use_url", "use_text_format"),
    [
        ("body-simple-url", True, False),
        ("body-simple-path", False, False),
        ("body-simple-url-text", True, True),
        ("body-simple-path-text", False, True),
    ],
)
def test_body_simple_cases_use_same_file_with_selected_options(
    tmp_path: Path, case: str, use_url: bool, use_text_format: bool
) -> None:
    root = tmp_path / "spike"
    spike.prepare(root)
    body = root / "body-simple.txt"
    assert body.read_text(encoding="utf-8") == "日本語本文\n2行目です。\n"
    argument = spike.compose_argument(root, case)
    expected = body.as_uri() if use_url else str(body)
    assert f"message='{expected}'" in argument
    assert ("format='2'" in argument) is use_text_format


@pytest.mark.parametrize("case", ["body-special-path", "body-special-path-text"])
def test_body_special_path_cases_use_same_file(tmp_path: Path, case: str) -> None:
    root = tmp_path / "spike"
    spike.prepare(root)
    body = root / "空白 日本語,'百分率%#" / "body-utf8.txt"
    argument = spike.compose_argument(root, case)
    assert f"message='{body}'" in argument
    assert ("format='2'" in argument) is case.endswith("-text")


def test_subject_250_mixed_case_includes_replaced_characters(tmp_path: Path) -> None:
    root = tmp_path / "spike"
    spike.prepare(root)
    argument = spike.compose_argument(root, "subject-250-mixed")
    subject = argument.split("subject='", 1)[1].split("',attachment=", 1)[0]
    assert len(subject) == 250
    assert subject.startswith("【業務日誌】日本語 ’ ” ，")


def test_pdf_attachment_requires_fixture_and_uses_file_url(tmp_path: Path) -> None:
    root = tmp_path / "spike"
    spike.prepare(root)
    with pytest.raises(FileNotFoundError, match="PDF"):
        spike.compose_argument(root, "attachment-pdf")
    pdf = root / "空白 日本語,'百分率%#" / "添付 日本語,'百分率%#.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    argument = spike.compose_argument(root, "attachment-pdf")
    assert f"attachment='{pdf.as_uri()}'" in argument
    assert "%27" in argument and "%23" in argument


@pytest.mark.parametrize("target", [29999, 30000, 32767, 32768])
def test_long_recipient_arguments_reach_target_with_dummy_addresses(
    tmp_path: Path, target: int
) -> None:
    root = tmp_path / "試作 空白"
    spike.prepare(root)
    args = [
        str(root / "portable" / "thunderbird.exe"),
        "-profile",
        str(root / "profile-a"),
        "-compose",
        spike.compose_argument(root, "baseline"),
    ]
    result, count = spike.with_long_recipients(args, target)
    addresses = result[-1].split("to='", 1)[1].split("'", 1)[0].split(",")
    assert spike.command_line_length(result) == target
    assert count == len(addresses) > 1000
    assert len(set(addresses)) == count
    assert all(address.endswith("@example.invalid") for address in addresses)
    assert args[-1] != result[-1]


def test_long_recipient_arguments_reject_unreachable_target(tmp_path: Path) -> None:
    root = tmp_path / "spike"
    spike.prepare(root)
    with pytest.raises(ValueError, match="短すぎます"):
        spike.with_long_recipients([spike.compose_argument(root, "baseline")], 1)
