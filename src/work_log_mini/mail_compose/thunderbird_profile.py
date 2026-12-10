from __future__ import annotations

import configparser
import json
import re
from pathlib import Path

from work_log_mini.core.mail_validation import validate_address

_MAX_PREFS_BYTES = 16 * 1024 * 1024
_PREF = re.compile(r'^\s*user_pref\("([^"\\]+)",\s*(.*?)\);\s*$')
_KEY = re.compile(
    r"^(?:mail\.accountmanager\.accounts|mail\.account\.[^.]+\.identities|"
    r"mail\.identity\.[^.]+\.useremail)$"
)
_ID = re.compile(r"^[A-Za-z0-9_-]+$")


class ProfileError(ValueError):
    pass


def _read_ini(path: Path) -> configparser.ConfigParser:
    config = configparser.ConfigParser(interpolation=None, strict=True)
    try:
        with path.open(encoding="utf-8-sig") as source:
            config.read_file(source)
    except (OSError, UnicodeError, configparser.Error) as error:
        raise ProfileError("Thunderbird のプロファイル設定を読み取れません。") from error
    return config


def resolve_profile(appdata: Path | None, manual: Path | None = None) -> Path:
    if manual is not None:
        if not manual.is_absolute() or not manual.is_dir():
            raise ProfileError("指定したプロファイルを確認できません。")
        return manual
    if appdata is None:
        raise ProfileError("Thunderbird のプロファイルを特定できません。")
    root = appdata / "Thunderbird"
    profiles = _read_ini(root / "profiles.ini")
    candidates: set[Path] = set()
    installs_path = root / "installs.ini"
    configurations = [(profiles, True)]
    if installs_path.exists():
        configurations.append((_read_ini(installs_path), False))
    for config, embedded in configurations:
        for section in config.sections():
            if (not embedded or section.startswith("Install")) and config.has_option(
                section, "Default"
            ):
                value = config.get(section, "Default").strip()
                if not value:
                    raise ProfileError("既定プロファイルの指定が不正です。")
                path = Path(value)
                candidates.add(path if path.is_absolute() else root / path)
    if not candidates:
        for section in profiles.sections():
            if not section.startswith("Profile"):
                continue
            if profiles.get(section, "Default", fallback="0") != "1":
                continue
            value = profiles.get(section, "Path", fallback="").strip()
            relative = profiles.get(section, "IsRelative", fallback="")
            if not value or relative not in {"0", "1"}:
                raise ProfileError("既定プロファイルの指定が不正です。")
            path = Path(value)
            if (relative == "1") == path.is_absolute():
                raise ProfileError("既定プロファイルのパスが不正です。")
            candidates.add(root / path if relative == "1" else path)
    try:
        resolved = {path.resolve() for path in candidates}
    except (OSError, RuntimeError) as error:
        raise ProfileError("既定プロファイルのパスを確認できません。") from error
    if len(resolved) != 1:
        raise ProfileError("既定プロファイルを一意に特定できません。")
    profile = next(iter(resolved))
    if not profile.is_dir():
        raise ProfileError("既定プロファイルが存在しません。")
    return profile


def _ids(value: str) -> tuple[str, ...]:
    if not value:
        return ()
    result = tuple(part.strip() for part in value.split(","))
    if any(not _ID.fullmatch(part) for part in result):
        raise ProfileError("Thunderbird の ID 一覧が不正です。")
    return result


def read_identity_addresses(profile: Path) -> tuple[str, ...]:
    try:
        with (profile / "prefs.js").open("rb") as source:
            raw = source.read(_MAX_PREFS_BYTES + 1)
        if len(raw) > _MAX_PREFS_BYTES:
            raise ProfileError("Thunderbird の設定ファイルが大きすぎます。")
        text = raw.decode("utf-8-sig")
    except (OSError, UnicodeError) as error:
        raise ProfileError("Thunderbird の設定ファイルを読み取れません。") from error
    values: dict[str, str] = {}
    for line in text.splitlines():
        if line.lstrip().startswith(("//", "/*", "*")):
            continue
        match = _PREF.fullmatch(line)
        if not match:
            if "mail.accountmanager.accounts" in line or (
                "user_pref" in line
                and ("mail.account." in line or "mail.identity." in line)
                and (".identities" in line or ".useremail" in line)
            ):
                raise ProfileError("Thunderbird の設定を解析できません。")
            continue
        key, encoded = match.groups()
        if not _KEY.fullmatch(key):
            continue
        try:
            value = json.loads(encoded)
        except (ValueError, RecursionError) as error:
            raise ProfileError("Thunderbird の設定を解析できません。") from error
        if not isinstance(value, str) or key in values:
            raise ProfileError("Thunderbird の設定が不正です。")
        values[key] = value
    if "mail.accountmanager.accounts" not in values:
        raise ProfileError("Thunderbird のアカウント一覧がありません。")
    addresses: list[str] = []
    for account in _ids(values["mail.accountmanager.accounts"]):
        for identity in _ids(values.get(f"mail.account.{account}.identities", "")):
            address = values.get(f"mail.identity.{identity}.useremail")
            if address is None:
                raise ProfileError("Thunderbird の ID にアドレスがありません。")
            try:
                validate_address(address)
            except ValueError as error:
                raise ProfileError("Thunderbird の ID アドレスが不正です。") from error
            addresses.append(address)
    return tuple(addresses)
