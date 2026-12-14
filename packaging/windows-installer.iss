; Compile with Inno Setup 6.3+; optional WebView2 is an official offline x64 installer.
#ifndef AppVersion
  #define AppVersion "0.3.21"
#endif
#ifndef BuildDir
  #define BuildDir "..\dist\windows\CSBS"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist\windows"
#endif
#ifndef IconFile
  #define IconFile "..\build\windows\CSBS.ico"
#endif

[Setup]
AppId={{368D64F9-0EDB-4D98-91F3-8D2A2CCB8179}
AppName=CSBS
AppVersion={#AppVersion}
AppVerName=CSBS {#AppVersion}
DefaultDirName={localappdata}\Programs\CSBS
DefaultGroupName=CSBS
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
MinVersion=10.0
OutputDir={#OutputDir}
OutputBaseFilename=CSBS-{#AppVersion}-Windows-x64-Setup
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\CSBS.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; Closing CSBS must finish recordings/builds through its own Quit handler.
CloseApplications=no
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Files]
Source: "{#BuildDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
#ifdef WebView2Installer
Source: "{#WebView2Installer}"; DestDir: "{tmp}"; DestName: "MicrosoftEdgeWebView2RuntimeInstallerX64.exe"; Flags: dontcopy
#endif

[Icons]
Name: "{userprograms}\CSBS\CSBS"; Filename: "{app}\CSBS.exe"
Name: "{userdesktop}\CSBS"; Filename: "{app}\CSBS.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\CSBS.exe"; Description: "Launch CSBS"; Flags: nowait postinstall skipifsilent

[Code]
const
  WebView2Key = 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';

function WebView2VersionSupported(Version: String): Boolean;
var
  Dot: Integer;
begin
  Dot := Pos('.', Version);
  if Dot > 0 then Version := Copy(Version, 1, Dot - 1);
  Result := StrToIntDef(Version, 0) >= 86;
end;

function WebView2Installed: Boolean;
var
  Version: String;
begin
  Result := (RegQueryStringValue(HKCU, WebView2Key, 'pv', Version) and
    WebView2VersionSupported(Version)) or
    (RegQueryStringValue(HKLM32, WebView2Key, 'pv', Version) and
    WebView2VersionSupported(Version));
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Release: Cardinal;
  InstallerExitCode: Integer;
begin
  Result := '';
  if not RegQueryDWordValue(HKLM32, 'SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full',
    'Release', Release) or (Release < 394802) then
  begin
    Result := 'CSBS requires Microsoft .NET Framework 4.6.2 or newer. Install it, then run this installer again.';
    Exit;
  end;
  if WebView2Installed then Exit;
#ifdef WebView2Installer
  ExtractTemporaryFile('MicrosoftEdgeWebView2RuntimeInstallerX64.exe');
  if not Exec(ExpandConstant('{tmp}\MicrosoftEdgeWebView2RuntimeInstallerX64.exe'),
    '/silent /install', '', SW_HIDE, ewWaitUntilTerminated, InstallerExitCode) then
  begin
    Result := 'Could not start the bundled Microsoft WebView2 offline installer.';
    Exit;
  end;
  if InstallerExitCode = 3010 then NeedsRestart := True;
  if ((InstallerExitCode <> 0) and (InstallerExitCode <> 3010)) or not WebView2Installed then
    Result := 'Microsoft WebView2 Runtime installation did not complete. Install the official x64 Evergreen Runtime, then run CSBS Setup again.';
#else
  Result := 'CSBS requires Microsoft Edge WebView2 Runtime. Install the official x64 Evergreen Runtime, then run this installer again. This installer does not download runtimes.';
#endif
end;

procedure InitializeWizard;
var
  Page: TWizardPage;
  Info: TNewStaticText;
begin
  Page := CreateCustomPage(wpWelcome, 'Camera driver and saved data', 'Prerequisites for camera capture');
  Info := TNewStaticText.Create(Page);
  Info.Parent := Page.Surface;
  Info.SetBounds(0, 0, Page.SurfaceWidth, ScaleY(100));
  Info.AutoSize := False;
  Info.WordWrap := True;
  Info.Caption := 'Camera capture requires the official Imaging Source IC4 GenTL driver, installed separately with its vendor installer. Offline cube processing does not require a connected camera.' + #13#10 + #13#10 +
    'Recordings, calibration profiles and settings are stored in %LOCALAPPDATA%\CSBS. Upgrades and uninstallation preserve this folder. Close CSBS before updating or uninstalling.';
end;
; Deliberately no UninstallDelete entry: user data is outside {app} and is never removed.
