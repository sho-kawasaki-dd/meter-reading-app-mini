; Required defines: /DAppVersion=<version> /DOutputName=<name> /DBundleDir=<verified bundle>

#ifndef AppVersion
  #error "Define AppVersion."
#endif
#ifndef OutputName
  #error "Define OutputName."
#endif
#ifndef BundleDir
  #error "Define BundleDir."
#endif
#ifdef VerificationOnly
  #ifdef PersonalUse
    #error "VerificationOnly and PersonalUse cannot be specified together."
  #endif
#endif

#define AppName "Building Manager Mini"
#define AppExeName "building-manager-mini.exe"

[Setup]
AppId={{A7B61D3E-914F-4F28-9AC2-6D52B2E437C1}
AppName={#AppName}
AppVersion={#AppVersion}
#ifdef VerificationOnly
AppVerName={#AppName} {#AppVersion} (Verification Build)
#elif defined(PersonalUse)
AppVerName={#AppName} {#AppVersion} (Personal Use - Not for Redistribution)
#endif
VersionInfoVersion={#AppVersion}
SetupIconFile=..\src\building_manager_mini\assets\building-manager-mini.ico
DefaultDirName={localappdata}\Programs\building-manager-mini
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
LicenseFile={#SourcePath}\licenses\GPL-3.0.txt
OutputBaseFilename={#OutputName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#AppExeName}
CloseApplications=no
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Excludes: "\prerequisites\*"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#BundleDir}\prerequisites\vc_redist.x64.exe"; DestDir: "{tmp}"; Flags: dontcopy

[Icons]
Name: "{userprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"; IconFilename: "{app}\{#AppExeName}"
Name: "{userprograms}\{#AppName} License"; Filename: "{app}\licenses\GPL-3.0.txt"
Name: "{userprograms}\{#AppName} Third-Party Notices"; Filename: "{app}\THIRD_PARTY_NOTICES.txt"
Name: "{userprograms}\{#AppName} Corresponding Source"; Filename: "{app}\SOURCE_CODE.txt"

[Code]
const
  MRM_GENERIC_READ_WRITE = $C0000000;
  MRM_OPEN_ALWAYS = 4;
  MRM_FILE_ATTRIBUTE_NORMAL = $80;
  MRM_ERROR_SHARING_VIOLATION = 32;
  MRM_ERROR_LOCK_VIOLATION = 33;
  OldAppId = '{E78AA3AE-60B5-47C4-9EFA-32AE6BDF0C44}';
  OldInstallDirectory = '{localappdata}\Programs\meter-reading-mini';
  VCRedistRegistryKey = 'SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64';

var
  GuardHandle: Integer;

procedure InitializeWizard;
begin
#ifdef PersonalUse
  WizardForm.WelcomeLabel2.Caption := WizardForm.WelcomeLabel2.Caption + #13#10#13#10 +
    'This personal-use build must not be transferred to third parties or attached to a release.';
#endif
end;

function IsVCRedistCurrent: Boolean;
var
  Installed, Major, Minor, Build: Cardinal;
begin
  Result := False;
  if not RegQueryDWordValue(HKLM64, VCRedistRegistryKey, 'Installed', Installed) or
    (Installed <> 1) then
    exit;
  if not RegQueryDWordValue(HKLM64, VCRedistRegistryKey, 'Major', Major) or
    not RegQueryDWordValue(HKLM64, VCRedistRegistryKey, 'Minor', Minor) or
    not RegQueryDWordValue(HKLM64, VCRedistRegistryKey, 'Bld', Build) then
    exit;

  if Major > 14 then
    Result := True
  else if Major = 14 then
    if Minor > 52 then
      Result := True
    else if Minor = 52 then
      Result := Build >= 37025;
end;

function CreateFileW(Name: String; Access, Share: Cardinal; Security: Integer;
  Creation, Flags: Cardinal; Template: Integer): Integer;
  external 'CreateFileW@kernel32.dll stdcall';

function CloseHandle(Handle: Integer): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';

function AcquireGuardAt(DirectoryName, ActionName, BusyMessage: String): Boolean;
var
  GuardPath, MessageText: String;
  ErrorCode: Integer;
begin
  Result := False;
  GuardHandle := -1;
  if not ForceDirectories(DirectoryName) then begin
    MsgBox('Could not create the installation guard directory. Check your permissions.', mbError, MB_OK);
    exit;
  end;
  GuardPath := AddBackslash(DirectoryName) + 'installation.guard';
  GuardHandle := CreateFileW(GuardPath, MRM_GENERIC_READ_WRITE, 0, 0, MRM_OPEN_ALWAYS,
    MRM_FILE_ATTRIBUTE_NORMAL, 0);
  if GuardHandle = -1 then begin
    ErrorCode := DLLGetLastError;
    if (ErrorCode = MRM_ERROR_SHARING_VIOLATION) or
      (ErrorCode = MRM_ERROR_LOCK_VIOLATION) then
      MessageText := BusyMessage + ' ' + ActionName + ' has been cancelled.'
    else
      MessageText := 'Could not acquire the installation guard.' + #13#10 + SysErrorMessage(ErrorCode);
    MsgBox(MessageText, mbError, MB_OK);
    exit;
  end;
  Result := True;
end;

function AcquireGuard(ActionName: String): Boolean;
begin
  Result := AcquireGuardAt(
    ExpandConstant('{localappdata}\building-manager-mini'),
    ActionName,
    'The application or another installer is already running.');
end;

procedure ReleaseGuard;
begin
  if (GuardHandle <> -1) and (GuardHandle <> 0) then begin
    if not CloseHandle(GuardHandle) then
      MsgBox('Could not release the installation guard.' + #13#10 +
        SysErrorMessage(DLLGetLastError), mbError, MB_OK);
    GuardHandle := -1;
  end;
end;

function OldUninstallKey: String;
begin
  Result := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\' +
    OldAppId + '_is1';
end;

function ParseUninstallCommand(CommandLine: String; var FileName, Parameters: String): Boolean;
var
  QuoteEnd, Separator: Integer;
begin
  Result := False;
  FileName := '';
  Parameters := '';
  CommandLine := Trim(CommandLine);
  if CommandLine = '' then
    exit;

  if CommandLine[1] = '"' then begin
    QuoteEnd := Pos('"', Copy(CommandLine, 2, Length(CommandLine)));
    if QuoteEnd = 0 then
      exit;
    FileName := Copy(CommandLine, 2, QuoteEnd - 1);
    Parameters := Trim(Copy(CommandLine, QuoteEnd + 2, Length(CommandLine)));
  end else begin
    Separator := Pos(' ', CommandLine);
    if Separator = 0 then
      FileName := CommandLine
    else begin
      FileName := Copy(CommandLine, 1, Separator - 1);
      Parameters := Trim(Copy(CommandLine, Separator + 1, Length(CommandLine)));
    end;
  end;
  Result := FileName <> '';
end;

function UninstallOldVersion: Boolean;
var
  UninstallCommand, UninstallerPath, UninstallerParameters, OldDirectory: String;
  UninstallExitCode: Integer;
begin
  Result := False;
  if not RegQueryStringValue(HKEY_CURRENT_USER, OldUninstallKey, 'UninstallString',
    UninstallCommand) then begin
    MsgBox('Could not read the uninstall information for the previous Meter Reading Mini installation.' + #13#10 +
      'Uninstall the previous version manually, then run Setup again.', mbError, MB_OK);
    exit;
  end;

  if not ParseUninstallCommand(UninstallCommand, UninstallerPath,
    UninstallerParameters) then begin
    MsgBox('The uninstall information for the previous Meter Reading Mini installation is invalid.' + #13#10 +
      'Uninstall the previous version manually, then run Setup again.', mbError, MB_OK);
    exit;
  end;
  OldDirectory := ExpandConstant(OldInstallDirectory);
  if (CompareText(ExtractFileDir(UninstallerPath), OldDirectory) <> 0) or
    (CompareText(ExtractFileExt(UninstallerPath), '.exe') <> 0) or
    (CompareText(Copy(ExtractFileName(UninstallerPath), 1, 5), 'unins') <> 0) or
    not FileExists(UninstallerPath) then begin
    MsgBox('Could not verify the uninstaller for the previous Meter Reading Mini installation.' + #13#10 +
      'Uninstall the previous version manually, then run Setup again.', mbError, MB_OK);
    exit;
  end;

  if MsgBox('The previous Meter Reading Mini version is installed. Its data will not be deleted. ' +
    'The new application will copy and migrate the old database when Meter Reading is first selected. ' +
    'Setup will uninstall the previous version before continuing.' + #13#10#13#10 +
    'Uninstall the previous version now?',
    mbConfirmation, MB_YESNO) <> IDYES then begin
    MsgBox('Setup was cancelled because the previous version cannot be installed side by side.' + #13#10 +
      'Uninstall the previous version manually, then run Setup again.', mbInformation, MB_OK);
    exit;
  end;

  if not Exec(UninstallerPath, UninstallerParameters, OldDirectory, SW_SHOW,
    ewWaitUntilTerminated, UninstallExitCode) then begin
    MsgBox('Could not start the previous version uninstaller.' + #13#10 +
      'Uninstall the previous version manually, then run Setup again.', mbError, MB_OK);
    exit;
  end;
  if UninstallExitCode <> 0 then begin
    MsgBox('The previous version could not be uninstalled (exit code: ' +
      IntToStr(UninstallExitCode) + ').' + #13#10 +
      'The versions cannot be installed side by side. Uninstall the previous version manually, then run Setup again.',
      mbError, MB_OK);
    exit;
  end;
  if RegKeyExists(HKEY_CURRENT_USER, OldUninstallKey) then begin
    MsgBox('Setup was cancelled because the previous version is still registered.' + #13#10 +
      'Uninstall the previous version manually, then run Setup again.', mbError, MB_OK);
    exit;
  end;
  Result := True;
end;

function InitializeSetup: Boolean;
begin
  Result := False;
  if RegKeyExists(HKEY_CURRENT_USER, OldUninstallKey) then begin
    if not AcquireGuardAt(
      ExpandConstant('{localappdata}\meter-reading-mini'),
      'new application installation',
      'The previous Meter Reading Mini application is running. Close it and try again.') then
      exit;
    ReleaseGuard;
  end;

  if not AcquireGuard('installation or update') then
    exit;
  if RegKeyExists(HKEY_CURRENT_USER, OldUninstallKey) then begin
    if not UninstallOldVersion then begin
      ReleaseGuard;
      exit;
    end;
  end;
  Result := True;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  RedistPath: String;
  ErrorCode: Integer;
begin
  Result := '';
  if CompareText(RemoveBackslashUnlessRoot(ExpandConstant('{app}')),
    RemoveBackslashUnlessRoot(ExpandConstant('{localappdata}\Programs\building-manager-mini'))) <> 0 then
  begin
    Result := 'The installation folder must be the default per-user folder.';
    exit;
  end;

  if IsVCRedistCurrent then
    exit;

  ExtractTemporaryFile('vc_redist.x64.exe');
  RedistPath := ExpandConstant('{tmp}\vc_redist.x64.exe');
  if not ShellExec(
    'runas',
    RedistPath,
    '/install /quiet /norestart',
    '',
    SW_HIDE,
    ewWaitUntilTerminated,
    ErrorCode) then
  begin
    Result := 'Could not start the Microsoft Visual C++ Redistributable installer.' + #13#10 +
      SysErrorMessage(ErrorCode);
    exit;
  end;
  if ErrorCode = 3010 then
  begin
    NeedsRestart := True;
    exit;
  end;
  if (ErrorCode <> 0) and not IsVCRedistCurrent then
    Result := Format(
      'Microsoft Visual C++ Redistributable installation failed (exit code %d).', [ErrorCode]);
end;

procedure DeinitializeSetup;
begin
  ReleaseGuard;
end;

function InitializeUninstall: Boolean;
begin
  Result := AcquireGuard('uninstallation');
end;

procedure DeinitializeUninstall;
begin
  ReleaseGuard;
end;
