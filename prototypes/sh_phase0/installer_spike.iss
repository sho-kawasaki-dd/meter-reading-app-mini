; SH-Phase 0 の A/B/C 比較用。必須定義: /DVariant=A /DBundleDir=... /DOutputDir=...

#ifndef Variant
  #error "Variant を指定してください。"
#endif
#ifndef BundleDir
  #error "BundleDir を指定してください。"
#endif
#ifndef OutputDir
  #error "OutputDir を指定してください。"
#endif

[Setup]
AppId={{0A81A84D-2F40-4E4A-91A7-184F0B22E337}
AppName=SH-Phase 0 PyInstaller 試作 {#Variant}
AppVersion=0.1
DefaultDirName={localappdata}\Programs\sh-phase0-{#Variant}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutputDir}
OutputBaseFilename=sh-phase0-{#Variant}-setup
Compression=lzma2
SolidCompression=yes

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
