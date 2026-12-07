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
Name "PersonaRadar 独立版"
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
VIAddVersionKey "FileDescription" "PersonaRadar Windows 独立安装程序"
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

!macro CheckClosed
  check_window:
  StrCpy $1 0
  ${Do}
    System::Call 'kernel32::OpenMutexW(i 0x100000,i 0,w "cn.personaradar.standalone-sim")p.r0'
    ${If} $0 == 0
      ${ExitDo}
    ${EndIf}
    System::Call 'kernel32::CloseHandle(p r0)'
    IntOp $1 $1 + 1
    ${If} $1 > 50
      IfSilent busy
      MessageBox MB_RETRYCANCEL "请从系统托盘退出 PersonaRadar 独立版，再点击重试。" IDRETRY check_window
      busy:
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
  IfFileExists "$INSTDIR\app\*.*" 0 staging
  IfFileExists "$INSTDIR\app\standalone-v1.tag" staging conflict
  staging:
  IfFileExists "$INSTDIR\app.previous\*.*" 0 +3
  IfFileExists "$INSTDIR\app.previous\standalone-v1.tag" 0 conflict
  RMDir /r "$INSTDIR\app.previous"
  IfFileExists "$INSTDIR\app.new\*.*" 0 +3
  IfFileExists "$INSTDIR\app.new\standalone-v1.tag" 0 conflict
  RMDir /r "$INSTDIR\app.new"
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
  nsExec::ExecToLog '"$SYSDIR\tar.exe" -xf "$PLUGINSDIR\runtime.zip" -C "$INSTDIR\app.new"'
  Pop $0
  ${EnableX64FSRedirection}
  StrCmp $0 "0" +2
  Goto failed
  SetOutPath "$INSTDIR\app.new"
  File /oname=PersonaRadar.exe "${DESKTOP_EXE}"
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
    ${If} $1 > 20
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
    ${If} $1 > 20
      Goto rollback
    ${EndIf}
    Sleep 500
  ${Loop}
  IfFileExists "$INSTDIR\app.previous\standalone-v1.tag" 0 +2
  RMDir /r "$INSTDIR\app.previous"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$DESKTOP\PersonaRadar 独立版.lnk" "$INSTDIR\app\PersonaRadar.exe"
  CreateShortcut "$SMPROGRAMS\PersonaRadar 独立版.lnk" "$INSTDIR\app\PersonaRadar.exe"
  !insertmacro TagNotificationShortcut "$SMPROGRAMS\PersonaRadar 独立版.lnk"
  WriteRegStr HKCU "${REGKEY}" "DisplayName" "PersonaRadar 独立版"
  WriteRegStr HKCU "${REGKEY}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "${REGKEY}" "DisplayIcon" "$INSTDIR\app\PersonaRadar.exe"
  WriteRegStr HKCU "${REGKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${REGKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${REGKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${REGKEY}" "NoRepair" 1
  Goto done
  rollback:
  IfFileExists "$INSTDIR\app.previous\standalone-v1.tag" 0 failed
  Rename "$INSTDIR\app.previous" "$INSTDIR\app"
  failed:
  IfFileExists "$INSTDIR\app.new\standalone-v1.tag" 0 +2
  RMDir /r "$INSTDIR\app.new"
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
  IfFileExists "$INSTDIR\app\standalone-v1.tag" 0 +2
  RMDir /r "$INSTDIR\app"
  IfFileExists "$INSTDIR\app.previous\standalone-v1.tag" 0 +2
  RMDir /r "$INSTDIR\app.previous"
  IfFileExists "$INSTDIR\app.new\standalone-v1.tag" 0 +2
  RMDir /r "$INSTDIR\app.new"
  Delete "$DESKTOP\PersonaRadar 独立版.lnk"
  Delete "$SMPROGRAMS\PersonaRadar 独立版.lnk"
  DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "PersonaRadar"
  DeleteRegKey HKCU "${REGKEY}"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd
