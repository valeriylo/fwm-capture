; Cross-compile with NSIS 3.13; runtime files come from official Windows distributions.
Unicode true
!include "FileFunc.nsh"
!include "LogicLib.nsh"
!include "WinVer.nsh"
!include "x64.nsh"
!ifndef StageDir
  !error "Pass -DStageDir=<absolute staged CSBS directory>"
!endif
!ifndef AppVersion
  !define AppVersion "0.3.21"
!endif
Name "CSBS"
OutFile "${StageDir}/CSBS.exe"
Icon "${StageDir}/CSBS.ico"
RequestExecutionLevel user
SilentInstall silent
AutoCloseWindow true
ShowInstDetails nevershow
VIProductVersion "${AppVersion}.0"
VIAddVersionKey /LANG=1033 "ProductName" "CSBS"
VIAddVersionKey /LANG=1033 "FileDescription" "CSBS Hyperspectral Scan & Build System"
VIAddVersionKey /LANG=1033 "FileVersion" "${AppVersion}"
VIAddVersionKey /LANG=1033 "ProductVersion" "${AppVersion}"
VIAddVersionKey /LANG=1033 "LegalCopyright" ""

Section
  ${IfNot} ${IsNativeAMD64}
  ${OrIfNot} ${AtLeastWin10}
    MessageBox MB_OK|MB_ICONSTOP "CSBS requires Windows 10/11 x64."
    SetErrorLevel 1
    Quit
  ${EndIf}
  IfFileExists "$EXEDIR\runtime\pythonw.exe" +4 0
    MessageBox MB_OK|MB_ICONSTOP "CSBS runtime is missing. Extract the complete application folder or reinstall CSBS."
    SetErrorLevel 1
    Quit
  SetOutPath "$EXEDIR"
  ; The installer checks this handle; never update files while Python is running.
  System::Call 'kernel32::CreateMutexW(p 0, i 0, w "Local\CSBS.Desktop") p.r2'
  ${If} $2 == 0
    MessageBox MB_OK|MB_ICONSTOP "Could not create the CSBS application guard."
    SetErrorLevel 1
    Quit
  ${EndIf}
  ${GetParameters} $0
  ClearErrors
  ExecWait '"$EXEDIR\runtime\pythonw.exe" -B -m desktop.portable_bootstrap $0' $1
  ${If} ${Errors}
    MessageBox MB_OK|MB_ICONSTOP "Could not start the bundled CSBS Python runtime."
    SetErrorLevel 1
  ${Else}
    SetErrorLevel $1
  ${EndIf}
  System::Call 'kernel32::CloseHandle(p r2)'
SectionEnd
