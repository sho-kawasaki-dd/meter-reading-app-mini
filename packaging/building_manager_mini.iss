; 必須定義: /DAppVersion=<版数> /DOutputName=<名前> /DBundleDir=<検証済み配置>

#ifndef AppVersion
  #error "AppVersion を指定してください。"
#endif
#ifndef OutputName
  #error "OutputName を指定してください。"
#endif
#ifndef BundleDir
  #error "BundleDir を指定してください。"
#endif
#ifdef VerificationOnly
  #ifdef PersonalUse
    #error "検証用と自己利用版は同時に指定できません。"
  #endif
#endif

#define AppName "建物管理 mini"
#define AppExeName "building-manager-mini.exe"

[Setup]
AppId={{A7B61D3E-914F-4F28-9AC2-6D52B2E437C1}
AppName={#AppName}
AppVersion={#AppVersion}
#ifdef VerificationOnly
AppVerName={#AppName} {#AppVersion}（検証用）
#elif defined(PersonalUse)
AppVerName={#AppName} {#AppVersion}（自己利用版・第三者への譲渡禁止）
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
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Excludes: "\prerequisites\*"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#BundleDir}\prerequisites\vc_redist.x64.exe"; DestDir: "{tmp}"; Flags: dontcopy

[Icons]
Name: "{userprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"; IconFilename: "{app}\{#AppExeName}"
Name: "{userprograms}\{#AppName} のライセンス"; Filename: "{app}\licenses\GPL-3.0.txt"
Name: "{userprograms}\{#AppName} の第三者通知"; Filename: "{app}\THIRD_PARTY_NOTICES.txt"
Name: "{userprograms}\{#AppName} の対応ソース"; Filename: "{app}\SOURCE_CODE.txt"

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
    '自己利用版です。第三者へ渡さないでください。Release への添付も禁止です。';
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
    MsgBox('更新・削除ガードの保存先を作成できません。アクセス権を確認してください。', mbError, MB_OK);
    exit;
  end;
  GuardPath := AddBackslash(DirectoryName) + 'installation.guard';
  GuardHandle := CreateFileW(GuardPath, MRM_GENERIC_READ_WRITE, 0, 0, MRM_OPEN_ALWAYS,
    MRM_FILE_ATTRIBUTE_NORMAL, 0);
  if GuardHandle = -1 then begin
    ErrorCode := DLLGetLastError;
    if (ErrorCode = MRM_ERROR_SHARING_VIOLATION) or
      (ErrorCode = MRM_ERROR_LOCK_VIOLATION) then
      MessageText := BusyMessage + ' ' + ActionName + 'を中止します。'
    else
      MessageText := '更新・削除ガードを確保できません。' + #13#10 + SysErrorMessage(ErrorCode);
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
    'アプリケーションまたは別のインストーラーが実行中です。');
end;

procedure ReleaseGuard;
begin
  if (GuardHandle <> -1) and (GuardHandle <> 0) then begin
    if not CloseHandle(GuardHandle) then
      MsgBox('更新・削除ガードを解放できません。' + #13#10 +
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
    MsgBox('旧「検針管理 mini」のアンインストール情報を読み取れません。' + #13#10 +
      '旧版を手動でアンインストールしてから、もう一度実行してください。', mbError, MB_OK);
    exit;
  end;

  if not ParseUninstallCommand(UninstallCommand, UninstallerPath,
    UninstallerParameters) then begin
    MsgBox('旧「検針管理 mini」のアンインストール情報が不正です。' + #13#10 +
      '旧版を手動でアンインストールしてから、もう一度実行してください。', mbError, MB_OK);
    exit;
  end;
  OldDirectory := ExpandConstant(OldInstallDirectory);
  if (CompareText(ExtractFileDir(UninstallerPath), OldDirectory) <> 0) or
    (CompareText(ExtractFileExt(UninstallerPath), '.exe') <> 0) or
    (CompareText(Copy(ExtractFileName(UninstallerPath), 1, 5), 'unins') <> 0) or
    not FileExists(UninstallerPath) then begin
    MsgBox('旧「検針管理 mini」のアンインストーラーを確認できません。' + #13#10 +
      '旧版を手動でアンインストールしてから、もう一度実行してください。', mbError, MB_OK);
    exit;
  end;

  if MsgBox('旧「検針管理 mini」が導入されています。データは削除されず、新しいアプリが' +
    '初回の検針選択時に旧 DB を複写して引き継ぎます。旧版をアンインストールしてから続けます。' + #13#10#13#10 +
    '旧版をアンインストールしますか？',
    mbConfirmation, MB_YESNO) <> IDYES then begin
    MsgBox('旧版との並存はできないため、新規インストールを中止しました。' + #13#10 +
      '旧版を手動でアンインストールしてから、もう一度実行してください。', mbInformation, MB_OK);
    exit;
  end;

  if not Exec(UninstallerPath, UninstallerParameters, OldDirectory, SW_SHOW,
    ewWaitUntilTerminated, UninstallExitCode) then begin
    MsgBox('旧版のアンインストーラーを起動できません。' + #13#10 +
      '旧版を手動でアンインストールしてから、もう一度実行してください。', mbError, MB_OK);
    exit;
  end;
  if UninstallExitCode <> 0 then begin
    MsgBox('旧版のアンインストールが完了しませんでした (終了コード: ' +
      IntToStr(UninstallExitCode) + ')。' + #13#10 +
      '旧版との並存はできません。旧版を手動でアンインストールしてから、もう一度実行してください。',
      mbError, MB_OK);
    exit;
  end;
  if RegKeyExists(HKEY_CURRENT_USER, OldUninstallKey) then begin
    MsgBox('旧版の登録が残っているため、新規インストールを中止しました。' + #13#10 +
      '旧版を手動でアンインストールしてから、もう一度実行してください。', mbError, MB_OK);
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
      '新アプリのインストール',
      '旧「検針管理 mini」が実行中です。終了してから再実行してください。') then
      exit;
    ReleaseGuard;
  end;

  if not AcquireGuard('インストールまたは更新') then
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
    Result := 'インストール先はユーザー専用の既定フォルダーである必要があります。';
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
    Result := 'Microsoft Visual C++ Redistributable を起動できません。' + #13#10 +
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
      'Microsoft Visual C++ Redistributable の導入に失敗しました (終了コード %d)。', [ErrorCode]);
end;

procedure DeinitializeSetup;
begin
  ReleaseGuard;
end;

function InitializeUninstall: Boolean;
begin
  Result := AcquireGuard('アンインストール');
end;

procedure DeinitializeUninstall;
begin
  ReleaseGuard;
end;
