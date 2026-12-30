Unicode True
RequestExecutionLevel user
ManifestDPIAware true
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "x64.nsh"
!include "FileFunc.nsh"
!include "WordFunc.nsh"
!include "Win\COM.nsh"
!include "Win\Propkey.nsh"
Name "PersonaRadar"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\PersonaRadar Studio"
ShowInstDetails show
SetCompressor zlib
!define APPID "cn.personaradar.standalone"
!define REGKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPID}"
InstallDirRegKey HKCU "${REGKEY}" "InstallLocation"
!define WVKEY "Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\app\PersonaRadar.exe"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!define MUI_UNCONFIRMPAGE_TEXT_TOP "卸载将移除工作台程序和快捷方式。个人资料保留在工作区。系统 Ollama 的模型由 Ollama 管理，工作台内置模型保留在工作区。"
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey "ProductName" "PersonaRadar"
VIAddVersionKey "FileDescription" "PersonaRadar Windows 安装程序"
VIAddVersionKey "FileVersion" "${APP_VERSION}"
VIAddVersionKey "LegalCopyright" "PersonaRadar contributors"

; Windows requires an AppUserModelID on the Start menu shortcut for native toasts.
; Adapted from the MIT/Apache-2.0 Tauri NSIS shortcut helper.
!macro TagNotificationShortcut link
  !insertmacro ComHlpr_CreateInProcInstance ${CLSID_ShellLink} ${IID_IShellLink} r0 ""
  ${If} $0 P<> 0
    ${IUnknown::QueryInterface} $0 '("${IID_IPersistFile}",.r1)'
    ${If} $1 P<> 0
      ${IPersistFile::Load} $1 '("${link}", ${STGM_READWRITE})'
      ${IUnknown::QueryInterface} $0 '("${IID_IPropertyStore}",.r2)'
      ${If} $2 P<> 0
        System::Call 'Oleaut32::SysAllocString(w "${APPID}") p.r3'
        System::Call '*${SYSSTRUCT_PROPERTYKEY}(${PKEY_AppUserModel_ID})p.r4'
        System::Call '*${SYSSTRUCT_PROPVARIANT}(${VT_BSTR},,&i${NSIS_PTR_SIZE} $3)p.r5'
        ${IPropertyStore::SetValue} $2 '($4,$5)'
        ${IPropertyStore::Commit} $2 ""
        ${IPersistFile::Save} $1 '("${link}",1)'
        ${IUnknown::Release} $2 ""
        System::Free $5
        System::Free $4
        System::Call 'Oleaut32::SysFreeString(p r3)'
      ${EndIf}
      ${IUnknown::Release} $1 ""
    ${EndIf}
    ${IUnknown::Release} $0 ""
  ${EndIf}
!macroend

!macro RestoreStandaloneTag dir
  ${If} ${FileExists} "${dir}\*.*"
    ClearErrors
    FileOpen $9 "${dir}\standalone-v1.tag" w
    ${IfNot} ${Errors}
      FileWrite $9 "${APPID}"
      FileClose $9
    ${EndIf}
  ${EndIf}
!macroend

!macro RemoveDirRetry dir
  StrCpy $1 0
  ${Do}
    RMDir /r "${dir}"
    ${IfNot} ${FileExists} "${dir}\*.*"
      ${ExitDo}
    ${EndIf}
    IntOp $1 $1 + 1
    ${If} $1 > 20
      !insertmacro RestoreStandaloneTag "${dir}"
      Goto failed
    ${EndIf}
    Sleep 500
  ${Loop}
!macroend

!macro UnRemoveDirRetry dir
  ${If} ${FileExists} "${dir}\standalone-v1.tag"
    StrCpy $1 0
    ${Do}
      RMDir /r "${dir}"
      ${IfNot} ${FileExists} "${dir}\*.*"
        ${ExitDo}
      ${EndIf}
      IntOp $1 $1 + 1
      ${If} $1 > 20
        !insertmacro RestoreStandaloneTag "${dir}"
        ${ExitDo}
      ${EndIf}
      Sleep 500
    ${Loop}
  ${EndIf}
!macroend

!macro CheckClosed
  check_window:
  StrCpy $1 0
  ${Do}
    System::Call 'kernel32::OpenMutexW(i 0x100000,i 0,w "cn.personaradar.standalone-sim")p.r0 ?e'
    Pop $2
    ${If} $0 == 0
    ${AndIf} $2 != 5
      ${ExitDo}
    ${EndIf}
    ${If} $0 != 0
      System::Call 'kernel32::CloseHandle(p r0)'
    ${EndIf}
    IntOp $1 $1 + 1
    ${If} $1 > 50
      IfSilent busy
      MessageBox MB_RETRYCANCEL "请从系统托盘退出 PersonaRadar，再点击重试。" IDRETRY check_window
      busy:
      SetErrorLevel 32
      Abort
    ${EndIf}
    Sleep 300
  ${Loop}
  ; The supervisor keeps PostgreSQL, Redis and Python files under app\runtime open for
  ; up to about a minute after the window closes. Wait for it before touching app\.
  StrCpy $1 0
  ${Do}
    System::Call 'kernel32::OpenMutexW(i 0x100000,i 0,w "cn.personaradar.standalone-supervisor")p.r0 ?e'
    Pop $2
    ${If} $0 == 0
    ${AndIf} $2 != 5
      ${ExitDo}
    ${EndIf}
    ${If} $0 != 0
      System::Call 'kernel32::CloseHandle(p r0)'
    ${EndIf}
    IntOp $1 $1 + 1
    ${If} $1 > 400
      IfSilent busy_service
      MessageBox MB_RETRYCANCEL "本地数据库和后台服务仍在退出，请稍候再点击重试。" IDRETRY check_window
      busy_service:
      SetErrorLevel 32
      Abort
    ${EndIf}
    Sleep 300
  ${Loop}
!macroend
Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_OK "此版本需要 64 位 Windows。" /SD IDOK
    Abort
  ${EndIf}
  SetRegView 64
  ReadRegStr $0 HKCU "${REGKEY}" "DisplayVersion"
  ${If} $0 != ""
    ${VersionCompare} "$0" "${APP_VERSION}" $1
    ${If} $1 == 1
      MessageBox MB_ICONSTOP "已安装较新的 PersonaRadar。请使用同版本或更新的安装包。" /SD IDOK
      SetErrorLevel 6
      Abort
    ${EndIf}
  ${EndIf}
  !insertmacro CheckClosed
FunctionEnd
Function un.onInit
  !insertmacro CheckClosed
FunctionEnd

Section "工作台"
  SetShellVarContext current
  SetRegView 32
  ReadRegStr $0 HKLM "${WVKEY}" "pv"
  ReadRegStr $1 HKCU "${WVKEY}" "pv"
  ${If} $0 == "0.0.0.0"
    StrCpy $0 ""
  ${EndIf}
  ${If} $1 == "0.0.0.0"
    StrCpy $1 ""
  ${EndIf}
  ${If} $0 == ""
  ${AndIf} $1 == ""
    InitPluginsDir
    SetOutPath "$PLUGINSDIR"
    File /oname=webview2.exe "${WEBVIEW}"
    ExecWait '"$PLUGINSDIR\webview2.exe" /silent /install' $2
    ${If} $2 != 0
      MessageBox MB_ICONSTOP "WebView2 安装未成功，请联网后重试。" /SD IDOK
      SetErrorLevel 3
      Abort
    ${EndIf}
  ${EndIf}
  SetRegView 64
  CreateDirectory "$INSTDIR"
  ; Recover from an interrupted upgrade that left only app.previous behind.
  IfFileExists "$INSTDIR\app\*.*" check_app 0
  IfFileExists "$INSTDIR\app.previous\standalone-v1.tag" 0 check_app
  Rename "$INSTDIR\app.previous" "$INSTDIR\app"
  check_app:
  IfFileExists "$INSTDIR\app\*.*" 0 staging
  IfFileExists "$INSTDIR\app\standalone-v1.tag" staging conflict
  staging:
  ${If} ${FileExists} "$INSTDIR\app.previous\*.*"
    ${IfNot} ${FileExists} "$INSTDIR\app.previous\standalone-v1.tag"
      Goto conflict
    ${EndIf}
    !insertmacro RemoveDirRetry "$INSTDIR\app.previous"
  ${EndIf}
  ${If} ${FileExists} "$INSTDIR\app.new\*.*"
    ${IfNot} ${FileExists} "$INSTDIR\app.new\standalone-v1.tag"
      Goto conflict
    ${EndIf}
    !insertmacro RemoveDirRetry "$INSTDIR\app.new"
  ${EndIf}
  CreateDirectory "$INSTDIR\app.new"
  FileOpen $9 "$INSTDIR\app.new\standalone-v1.tag" w
  FileWrite $9 "${APPID}"
  FileClose $9
  InitPluginsDir
  SetOutPath "$PLUGINSDIR"
  SetCompress off
  File /oname=runtime.zip "${PAYLOAD}"
  SetCompress auto
  DetailPrint "正在安装本地数据库、任务服务与 MiniCPM 运行环境…"
  ${DisableX64FSRedirection}
  System::Call 'Kernel32::SetEnvironmentVariableW(w "PR_ZIP", w "$PLUGINSDIR\runtime.zip")'
  System::Call 'Kernel32::SetEnvironmentVariableW(w "PR_DEST", w "$INSTDIR\app.new")'
  nsExec::ExecToLog `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "$$ErrorActionPreference = 'Stop'; Add-Type -AssemblyName System.IO.Compression.FileSystem; [System.IO.Compression.ZipFile]::ExtractToDirectory($$env:PR_ZIP, $$env:PR_DEST)"`
  Pop $0
  System::Call 'Kernel32::SetEnvironmentVariableW(w "PR_ZIP", p 0)'
  System::Call 'Kernel32::SetEnvironmentVariableW(w "PR_DEST", p 0)'
  ${EnableX64FSRedirection}
  StrCmp $0 "0" +2
  Goto failed
  SetOutPath "$INSTDIR\app.new"
  File /oname=PersonaRadar.exe "${DESKTOP_EXE}"
  !ifdef WEBVIEW2_LOADER
    File /oname=WebView2Loader.dll "${WEBVIEW2_LOADER}"
  !endif
  SetOutPath "$INSTDIR"
  IfFileExists "$INSTDIR\app.new\runtime\supervisor.py" +2 failed
  Goto failed
  IfFileExists "$INSTDIR\app\standalone-v1.tag" 0 promote
  StrCpy $1 0
  ${Do}
    ClearErrors
    Rename "$INSTDIR\app" "$INSTDIR\app.previous"
    ${IfNot} ${Errors}
      ${ExitDo}
    ${EndIf}
    IntOp $1 $1 + 1
    ${If} $1 > 120
      Goto failed
    ${EndIf}
    Sleep 500
  ${Loop}
  promote:
  StrCpy $1 0
  ${Do}
    ClearErrors
    Rename "$INSTDIR\app.new" "$INSTDIR\app"
    ${IfNot} ${Errors}
      ${ExitDo}
    ${EndIf}
    IntOp $1 $1 + 1
    ${If} $1 > 120
      Goto rollback
    ${EndIf}
    Sleep 500
  ${Loop}
  ; Keep the previous version in app.previous. The recovery guide opens it with a restored
  ; pre-upgrade backup, and the next upgrade replaces it.
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  Delete "$DESKTOP\PersonaRadar 独立版.lnk"
  Delete "$SMPROGRAMS\PersonaRadar 独立版.lnk"
  CreateShortcut "$DESKTOP\PersonaRadar.lnk" "$INSTDIR\app\PersonaRadar.exe"
  CreateShortcut "$SMPROGRAMS\PersonaRadar.lnk" "$INSTDIR\app\PersonaRadar.exe"
  !insertmacro TagNotificationShortcut "$SMPROGRAMS\PersonaRadar.lnk"
  WriteRegStr HKCU "${REGKEY}" "DisplayName" "PersonaRadar"
  WriteRegStr HKCU "${REGKEY}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "${REGKEY}" "DisplayIcon" "$INSTDIR\app\PersonaRadar.exe"
  WriteRegStr HKCU "${REGKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${REGKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${REGKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${REGKEY}" "NoRepair" 1
  Goto done
  rollback:
  IfFileExists "$INSTDIR\app.previous\standalone-v1.tag" 0 failed
  ; An antivirus scan or a late file handle can block the first attempt. Retry like the
  ; forward renames so a failed upgrade does not leave the user without an app folder.
  StrCpy $1 0
  ${Do}
    ClearErrors
    Rename "$INSTDIR\app.previous" "$INSTDIR\app"
    ${IfNot} ${Errors}
      ${ExitDo}
    ${EndIf}
    IntOp $1 $1 + 1
    ${If} $1 > 120
      ${ExitDo}
    ${EndIf}
    Sleep 500
  ${Loop}
  failed:
  ; Keep the staged copy while neither app folder is in place, so the next run can promote it.
  IfFileExists "$INSTDIR\app\standalone-v1.tag" drop_staged 0
  IfFileExists "$INSTDIR\app.previous\standalone-v1.tag" keep_staged drop_staged
  drop_staged:
  ${If} ${FileExists} "$INSTDIR\app.new\standalone-v1.tag"
    RMDir /r "$INSTDIR\app.new"
    !insertmacro RestoreStandaloneTag "$INSTDIR\app.new"
  ${EndIf}
  keep_staged:
  MessageBox MB_ICONSTOP "安装未完成。请确认磁盘空间充足、工作台已退出，然后重试。" /SD IDOK
  SetErrorLevel 4
  Abort
  conflict:
  MessageBox MB_ICONSTOP "目标目录包含其他文件，安装已停止。请保留原文件后选择专用安装目录。" /SD IDOK
  SetErrorLevel 5
  Abort
  done:
SectionEnd
Section "Uninstall"
  SetShellVarContext current
  SetRegView 64
  ReadRegStr $0 HKCU "${REGKEY}" "InstallLocation"
  StrCmp $0 "$INSTDIR" +2
  Abort
  !insertmacro UnRemoveDirRetry "$INSTDIR\app"
  !insertmacro UnRemoveDirRetry "$INSTDIR\app.previous"
  !insertmacro UnRemoveDirRetry "$INSTDIR\app.new"
  ${If} ${FileExists} "$INSTDIR\app\*.*"
    MessageBox MB_ICONSTOP "部分程序文件仍被占用，卸载未完成。请关闭 PersonaRadar 后重试卸载。" /SD IDOK
    SetErrorLevel 32
    Abort
  ${EndIf}
  Delete "$DESKTOP\PersonaRadar.lnk"
  Delete "$SMPROGRAMS\PersonaRadar.lnk"
  Delete "$DESKTOP\PersonaRadar 独立版.lnk"
  Delete "$SMPROGRAMS\PersonaRadar 独立版.lnk"
  DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "PersonaRadar"
  DeleteRegKey HKCU "${REGKEY}"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd
