; Fixed per-user destination. GenTL driver remains an external vendor prerequisite.
Unicode true
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "WinVer.nsh"
!include "x64.nsh"
!include "WordFunc.nsh"
!ifndef StageDir
  !error "Pass -DStageDir=<absolute staged CSBS directory>"
!endif
!ifndef OutputFile
  !error "Pass -DOutputFile=<installer EXE path>"
!endif
!ifndef UninstallManifest
  !error "Generate and pass -DUninstallManifest=<exact payload uninstall-files.nsh>"
!endif
!ifndef AppVersion
  !define AppVersion "0.3.21"
!endif
!define WebView2Key "Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
!define UninstallKey "Software\Microsoft\Windows\CurrentVersion\Uninstall\CSBS"
Name "CSBS ${AppVersion}"
OutFile "${OutputFile}"
InstallDir "$LOCALAPPDATA\Programs\CSBS"
RequestExecutionLevel user
SetCompressor /SOLID lzma
ShowInstDetails show
ShowUninstDetails show
!define MUI_ICON "${StageDir}/CSBS.ico"
!define MUI_UNICON "${StageDir}/CSBS.ico"
!define MUI_WELCOMEPAGE_TEXT "CSBS installs for the current user.$\r$\n$\r$\nCamera capture requires the official Imaging Source IC4 GenTL driver installed separately. Offline cube processing works without a connected camera.$\r$\n$\r$\nRecordings, calibration profiles and settings are stored in %LOCALAPPDATA%\CSBS and preserved on upgrade/uninstall.$\r$\n$\r$\nClose CSBS before installing an update."
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"
VIProductVersion "${AppVersion}.0"
VIAddVersionKey /LANG=1033 "ProductName" "CSBS"
VIAddVersionKey /LANG=1033 "FileDescription" "CSBS Windows x64 Setup"
VIAddVersionKey /LANG=1033 "FileVersion" "${AppVersion}"
VIAddVersionKey /LANG=1033 "ProductVersion" "${AppVersion}"
VIAddVersionKey /LANG=1033 "LegalCopyright" ""
Var WebView2Present

!macro AppClosed Prefix
Function ${Prefix}EnsureAppClosed
  System::Call 'kernel32::OpenMutexW(i 0x00100000, i 0, w "Local\CSBS.Desktop") p.r0'
  ${If} $0 != 0
    System::Call 'kernel32::CloseHandle(p r0)'
    MessageBox MB_OK|MB_ICONSTOP "CSBS is running. Close it through its own Quit command, then retry. Recordings and builds must finish before updating or uninstalling."
    SetErrorLevel 1
    Abort
  ${EndIf}
FunctionEnd
!macroend
!insertmacro AppClosed ""
!insertmacro AppClosed "un."

Function CheckWebView2
  StrCpy $WebView2Present 0
  SetRegView 64
  ReadRegStr $0 HKCU "${WebView2Key}" "pv"
  ${If} $0 != ""
  ${AndIf} $0 != "0.0.0.0"
    ${VersionCompare} "$0" "86.0.0.0" $1
    ${If} $1 != 2
      StrCpy $WebView2Present 1
    ${EndIf}
  ${EndIf}
  SetRegView 32
  ReadRegStr $0 HKLM "${WebView2Key}" "pv"
  ${If} $0 != ""
  ${AndIf} $0 != "0.0.0.0"
    ${VersionCompare} "$0" "86.0.0.0" $1
    ${If} $1 != 2
      StrCpy $WebView2Present 1
    ${EndIf}
  ${EndIf}
  SetRegView 64
FunctionEnd

Function .onInit
  SetShellVarContext current
  ${IfNot} ${IsNativeAMD64}
  ${OrIfNot} ${AtLeastWin10}
    MessageBox MB_OK|MB_ICONSTOP "CSBS requires Windows 10/11 x64."
    Abort
  ${EndIf}
  Call EnsureAppClosed
  ; This installer is x86; inspect the native x64 system directory explicitly.
  StrCpy $1 0
  ${DisableX64FSRedirection}
  IfFileExists "$WINDIR\System32\mf.dll" +2 0
    StrCpy $1 1
  IfFileExists "$WINDIR\System32\mfplat.dll" +2 0
    StrCpy $1 1
  IfFileExists "$WINDIR\System32\mfreadwrite.dll" +2 0
    StrCpy $1 1
  ${EnableX64FSRedirection}
  ${If} $1 == 1
    MessageBox MB_OK|MB_ICONSTOP "CSBS requires Windows Media Foundation (mf.dll, mfplat.dll, mfreadwrite.dll). On Windows N, install the Microsoft Media Feature Pack from Windows Optional Features, restart Windows, then retry CSBS Setup."
    Abort
  ${EndIf}
  SetRegView 32
  ReadRegDWORD $0 HKLM "SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full" "Release"
  ${If} $0 < 394802
    MessageBox MB_OK|MB_ICONSTOP "Install Microsoft .NET Framework 4.6.2 or newer, then run CSBS Setup again."
    Abort
  ${EndIf}
  Call CheckWebView2
!ifndef WebView2Installer
  ${If} $WebView2Present == 0
    MessageBox MB_OK|MB_ICONSTOP "Install the official Microsoft Edge WebView2 x64 Evergreen Runtime, then run CSBS Setup again. This installer does not download runtimes."
    Abort
  ${EndIf}
!endif
FunctionEnd

Section "CSBS application (required)"
  SectionIn RO
  ; Do not accept /D pointing at a data directory or an unrelated application.
  StrCpy $INSTDIR "$LOCALAPPDATA\Programs\CSBS"
  Call EnsureAppClosed
!ifdef WebView2Installer
  ${If} $WebView2Present == 0
    InitPluginsDir
    SetOutPath "$PLUGINSDIR"
    File /oname=MicrosoftEdgeWebView2RuntimeInstallerX64.exe "${WebView2Installer}"
    ClearErrors
    ExecWait '"$PLUGINSDIR\MicrosoftEdgeWebView2RuntimeInstallerX64.exe" /silent /install' $1
    ${If} ${Errors}
      MessageBox MB_OK|MB_ICONSTOP "Could not start Microsoft WebView2 offline setup."
      Abort
    ${EndIf}
    ${If} $1 == 3010
      SetRebootFlag true
    ${ElseIf} $1 != 0
      MessageBox MB_OK|MB_ICONSTOP "Microsoft WebView2 setup failed. Install the official x64 Evergreen Runtime and retry CSBS Setup."
      Abort
    ${EndIf}
    Call CheckWebView2
    ${If} $WebView2Present == 0
      MessageBox MB_OK|MB_ICONSTOP "Microsoft WebView2 Runtime is still unavailable. Complete its installation and retry CSBS Setup."
      Abort
    ${EndIf}
  ${EndIf}
!endif
  ; An upgrade first removes exactly the previous installer's tracked payload.
  IfFileExists "$INSTDIR\uninstall.exe" 0 no_previous_install
  ClearErrors
  ExecWait '"$INSTDIR\uninstall.exe" /S _?=$INSTDIR' $1
  ${If} ${Errors}
    MessageBox MB_OK|MB_ICONSTOP "Could not uninstall the previous CSBS version. Close CSBS and retry."
    Abort
  ${EndIf}
  ${If} $1 != 0
    MessageBox MB_OK|MB_ICONSTOP "The previous CSBS version could not be removed. Close CSBS and retry. Saved data is preserved."
    Abort
  ${EndIf}
  Delete "$INSTDIR\uninstall.exe"
no_previous_install:
  SetOutPath "$INSTDIR"
  ClearErrors
  File /r "${StageDir}/*"
  ${If} ${Errors}
    MessageBox MB_OK|MB_ICONSTOP "CSBS files could not be fully extracted. Close CSBS, check free disk space and folder permissions, then retry. Setup will not register an incomplete installation."
    Abort
  ${EndIf}
  WriteUninstaller "$INSTDIR\uninstall.exe"
  CreateDirectory "$SMPROGRAMS\CSBS"
  CreateShortcut "$SMPROGRAMS\CSBS\CSBS.lnk" "$INSTDIR\CSBS.exe"
  WriteRegStr HKCU "${UninstallKey}" "DisplayName" "CSBS"
  WriteRegStr HKCU "${UninstallKey}" "DisplayVersion" "${AppVersion}"
  WriteRegStr HKCU "${UninstallKey}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${UninstallKey}" "QuietUninstallString" '"$INSTDIR\uninstall.exe" /S'
  WriteRegStr HKCU "${UninstallKey}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UninstallKey}" "DisplayIcon" "$INSTDIR\CSBS.exe"
  WriteRegDWORD HKCU "${UninstallKey}" "NoModify" 1
  WriteRegDWORD HKCU "${UninstallKey}" "NoRepair" 1
SectionEnd

Section /o "Desktop shortcut"
  CreateShortcut "$DESKTOP\CSBS.lnk" "$INSTDIR\CSBS.exe"
SectionEnd

Function un.onInit
  SetShellVarContext current
  SetRegView 64
  ${If} $INSTDIR != "$LOCALAPPDATA\Programs\CSBS"
    MessageBox MB_OK|MB_ICONSTOP "CSBS uninstaller must remain in its original installation directory."
    SetErrorLevel 1
    Abort
  ${EndIf}
  Call un.EnsureAppClosed
FunctionEnd

Section "Uninstall"
  !include "${UninstallManifest}"
  Delete "$SMPROGRAMS\CSBS\CSBS.lnk"
  RMDir "$SMPROGRAMS\CSBS"
  Delete "$DESKTOP\CSBS.lnk"
  DeleteRegKey HKCU "${UninstallKey}"
  ; Under /S _?= an upgrade removes this file after the old uninstaller exits.
  Delete "$INSTDIR\uninstall.exe"
  ; Empty directories only: unknown files and %LOCALAPPDATA%\CSBS are preserved.
  RMDir "$INSTDIR"
  SetErrorLevel 0
  Goto uninstall_finished
uninstall_failed:
  MessageBox MB_OK|MB_ICONSTOP "A CSBS file is in use. Close CSBS and run the uninstaller again. Saved data is preserved."
  SetErrorLevel 1
uninstall_finished:
SectionEnd
