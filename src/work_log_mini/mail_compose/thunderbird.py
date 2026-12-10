from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from ctypes import wintypes
from pathlib import Path

from work_log_mini.core.mail_contracts import (
    MailComposeRequest,
    MailComposerVerification,
    MailComposeStartResult,
    MailLaunchProcess,
)
from work_log_mini.core.mail_validation import validate_address
from work_log_mini.mail_compose.thunderbird_profile import (
    ProfileError,
    read_identity_addresses,
    resolve_profile,
)

if sys.platform == "win32":
    import winreg

_INVALID_HANDLE = ctypes.c_void_p(-1).value
_ERROR_NO_MORE_FILES = 18


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def _thunderbird_running() -> bool:
    kernel = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)  # noqa: B009
    snapshot = kernel.CreateToolhelp32Snapshot
    snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    snapshot.restype = wintypes.HANDLE
    first = kernel.Process32FirstW
    first.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
    first.restype = wintypes.BOOL
    next_process = kernel.Process32NextW
    next_process.argtypes = first.argtypes
    next_process.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    handle = snapshot(0x00000002, 0)
    if handle is None or handle == _INVALID_HANDLE:
        raise getattr(ctypes, "WinError")(getattr(ctypes, "get_last_error")())  # noqa: B009
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        has_process = first(handle, ctypes.byref(entry))
        found = False
        while has_process:
            if entry.szExeFile.casefold() in {"thunderbird.exe", "thunderbirdportable.exe"}:
                found = True
                break
            has_process = next_process(handle, ctypes.byref(entry))
        if not found and getattr(ctypes, "get_last_error")() != _ERROR_NO_MORE_FILES:  # noqa: B009
            raise getattr(ctypes, "WinError")(getattr(ctypes, "get_last_error")())  # noqa: B009
        return found
    finally:
        if not close(handle):
            raise getattr(ctypes, "WinError")(getattr(ctypes, "get_last_error")())  # noqa: B009


def _registry_candidates() -> Iterable[str]:
    if sys.platform != "win32":
        return
    app_key = r"Software\Microsoft\Windows\CurrentVersion\App Paths\thunderbird.exe"
    mozilla_keys = (
        r"Software\Mozilla\Mozilla Thunderbird",
        r"Software\WOW6432Node\Mozilla\Mozilla Thunderbird",
    )
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, app_key) as key:
                value, _ = winreg.QueryValueEx(key, "")
                if isinstance(value, str):
                    yield value
        except OSError:
            continue
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for name in mozilla_keys:
            try:
                with winreg.OpenKey(hive, name) as key:
                    count = winreg.QueryInfoKey(key)[0]
                    versions = [winreg.EnumKey(key, index) for index in range(count)]
                for version in versions:
                    try:
                        with winreg.OpenKey(hive, f"{name}\\{version}\\Main") as key:
                            value, _ = winreg.QueryValueEx(key, "PathToExe")
                        if isinstance(value, str):
                            yield value
                    except OSError:
                        continue
            except OSError:
                continue


def _valid_executable(path: Path) -> bool:
    return path.is_absolute() and path.name.lower() == "thunderbird.exe" and path.is_file()


def detect_executable(
    manual: Path | None,
    *,
    platform: str,
    environment: Mapping[str, str],
    registry_candidates: Callable[[], Iterable[str]],
) -> Path | None:
    if platform != "win32":
        return None
    if manual is not None:
        return manual if _valid_executable(manual) else None
    for value in registry_candidates():
        path = Path(value)
        if _valid_executable(path):
            return path
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = environment.get(variable)
        if root:
            path = Path(root) / "Mozilla Thunderbird" / "thunderbird.exe"
            if _valid_executable(path):
                return path
    return None


def _unsafe(value: str, forbidden: str) -> bool:
    return any(
        char in forbidden or char in "\u2028\u2029" or unicodedata.category(char) == "Cc"
        for char in value
    )


def build_command(executable: Path, profile: Path, request: MailComposeRequest) -> list[str]:
    if not _valid_executable(executable) or not profile.is_absolute() or not profile.is_dir():
        raise ValueError("Thunderbird の起動先が不正です。")
    if _unsafe(str(executable), "") or _unsafe(str(profile), ""):
        raise ValueError("Thunderbird の起動先が不正です。")
    if not request.to:
        raise ValueError("To 宛先がありません。")
    for address in (request.sender_address, *request.to, *request.cc, *request.bcc):
        validate_address(address)
        if _unsafe(address, "'\",;\\"):
            raise ValueError("メールアドレスが不正です。")
    if len(request.subject) > 250 or _unsafe(request.subject, "'\",;\\"):
        raise ValueError("件名が不正です。")
    if not request.attachment_path.is_absolute() or not request.attachment_path.is_file():
        raise ValueError("添付ファイルが不正です。")
    uri = request.attachment_path.as_uri()
    if _unsafe(uri, "'\",;\\"):
        raise ValueError("添付ファイルの URL が不正です。")
    fields = [
        ("to", ",".join(request.to)),
        ("cc", ",".join(request.cc)),
        ("bcc", ",".join(request.bcc)),
        ("from", request.sender_address),
        ("subject", request.subject),
        ("attachment", uri),
    ]
    if request.body_path is not None:
        body = str(request.body_path)
        if (
            not request.body_path.is_absolute()
            or not request.body_path.is_file()
            or _unsafe(body, "'\";")
        ):
            raise ValueError("本文ファイルのパスが不正です。")
        fields.append(("message", body))
    compose = ",".join(f"{key}='{value}'" for key, value in fields)
    args = [str(executable), "-profile", str(profile), "-compose", compose]
    if len(subprocess.list2cmdline(args).encode("utf-16-le")) // 2 >= 30000:
        raise ValueError("Thunderbird の起動引数が長すぎます。")
    return args


class ThunderbirdComposer:
    def __init__(
        self,
        *,
        executable: Path | None = None,
        profile: Path | None = None,
        platform: str = sys.platform,
        environment: Mapping[str, str] | None = None,
        registry_candidates: Callable[[], Iterable[str]] = _registry_candidates,
        popen: Callable[..., MailLaunchProcess] = subprocess.Popen,
        process_check: Callable[[], bool] = _thunderbird_running,
    ) -> None:
        self._executable = executable
        self._profile = profile
        self._platform = platform
        self._environment = os.environ if environment is None else environment
        self._registry_candidates = registry_candidates
        self._popen = popen
        self._process_check = process_check

    def configured(self, executable: Path | None, profile: Path | None) -> ThunderbirdComposer:
        return ThunderbirdComposer(
            executable=executable,
            profile=profile,
            platform=self._platform,
            environment=self._environment,
            registry_candidates=self._registry_candidates,
            popen=self._popen,
            process_check=self._process_check,
        )

    def set_configuration(self, executable: Path | None, profile: Path | None) -> None:
        self._executable = executable
        self._profile = profile

    def executable_path(self) -> Path | None:
        return self._executable_path()

    def is_supported(self) -> bool:
        return self._platform == "win32"

    def profile_path(self) -> Path:
        return self._profile_path()

    def identity_addresses(self) -> tuple[str, ...]:
        return read_identity_addresses(self._profile_path())

    def _executable_path(self) -> Path | None:
        return detect_executable(
            self._executable,
            platform=self._platform,
            environment=self._environment,
            registry_candidates=self._registry_candidates,
        )

    def _profile_path(self) -> Path:
        appdata = self._environment.get("APPDATA")
        return resolve_profile(Path(appdata) if appdata else None, self._profile)

    def verify_sender(self, sender_address: str) -> MailComposerVerification:
        if self._executable_path() is None:
            return MailComposerVerification(None, "executable_missing")
        try:
            addresses = read_identity_addresses(self._profile_path())
        except ProfileError:
            return MailComposerVerification(None, "profile_unavailable")
        for address in addresses:
            if address.casefold() == sender_address.casefold():
                return MailComposerVerification(address)
        return MailComposerVerification(None, "identity_mismatch")

    def request_compose(self, request: MailComposeRequest) -> MailComposeStartResult:
        executable = self._executable_path()
        if executable is None:
            return MailComposeStartResult(None, "executable_missing")
        try:
            profile = self._profile_path()
            addresses = read_identity_addresses(profile)
        except ProfileError:
            return MailComposeStartResult(None, "profile_unavailable")
        identity = next(
            (
                address
                for address in addresses
                if address.casefold() == request.sender_address.casefold()
            ),
            None,
        )
        if identity is None or identity != request.sender_address:
            return MailComposeStartResult(None, "identity_mismatch")
        try:
            args = build_command(executable, profile, request)
        except (ValueError, UnicodeError):
            return MailComposeStartResult(None, "invalid_arguments")
        try:
            if self._process_check():
                return MailComposeStartResult(None, "thunderbird_running")
        except OSError:
            return MailComposeStartResult(None, "process_check_failed")
        try:
            process = self._popen(args, shell=False)
        except (OSError, ValueError):
            return MailComposeStartResult(None, "process_error")
        return MailComposeStartResult(process)
