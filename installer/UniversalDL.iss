; UniversalDL installer (per-user, no administrator required).
; Build the app first with ..\build.ps1, then compile this file with Inno Setup 6.
;
; Upgrades: AppId is the stable identity of the product.  A newer setup with
; the same AppId updates the existing installation in place (same folder,
; shortcuts and a single "Apps & features" entry) instead of installing a
; second copy.

#define AppName "UniversalDL"
#define AppVersion "2.1.5"
#define AppPublisher "UniversalDL"
#define AppExe "UniversalDL.exe"
#define AppId "{{7D8B7A34-6A2E-4F1E-9C43-2B7E3D5A1C90}"

[Setup]
AppId={#AppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
VersionInfoVersion={#AppVersion}
VersionInfoProductVersion={#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} Setup
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableDirPage=auto
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
UsePreviousTasks=yes
UsePreviousGroup=yes
; Always per-user: avoids a second (administrator) copy next to the per-user
; installation when an update is run.
PrivilegesRequired=lowest
OutputDir=..\release
OutputBaseFilename=UniversalDL-{#AppVersion}-setup
SetupIconFile=..\assets\universaldl.ico
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
ArchitecturesAllowed=x64compatible
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
LicenseFile=..\LICENSE.txt
InfoBeforeFile=..\ADULT_CONTENT.txt

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\dist\UniversalDL\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent
