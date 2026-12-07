; Instalador do ERP para Windows: cria o atalho do sistema na área de trabalho e no menu Iniciar.
; Abre o ERP no Microsoft Edge (ou no Chrome) em modo aplicativo: janela própria, sem barra de endereço,
; com o ícone do ERP. Instala só para o usuário (não pede senha de administrador).
Unicode true
!define NOME "ERP"
!define URL "https://erp-oqmb.onrender.com/"
!define VERSAO "1.0.0"
Name "${NOME}"
OutFile "ERP-instalador.exe"
Icon "erp.ico"
UninstallIcon "erp.ico"
InstallDir "$LOCALAPPDATA\ERP"
RequestExecutionLevel user
SetCompressor /SOLID lzma
VIProductVersion "${VERSAO}.0"
VIAddVersionKey "ProductName" "ERP"
VIAddVersionKey "FileDescription" "Instalador do ERP"
VIAddVersionKey "FileVersion" "${VERSAO}"
VIAddVersionKey "LegalCopyright" "ERP"

!include "MUI2.nsh"
!define MUI_ICON "erp.ico"
!define MUI_UNICON "erp.ico"
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Abrir o ERP agora"
!define MUI_FINISHPAGE_RUN_FUNCTION Abrir
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "PortugueseBR"

Var Navegador
Var Args

Function AcharNavegador
  ReadRegStr $Navegador HKLM "SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe" ""
  StrCmp $Navegador "" 0 achou
  ReadRegStr $Navegador HKCU "SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe" ""
  StrCmp $Navegador "" 0 achou
  IfFileExists "$PROGRAMFILES32\Microsoft\Edge\Application\msedge.exe" 0 +3
    StrCpy $Navegador "$PROGRAMFILES32\Microsoft\Edge\Application\msedge.exe"
    Goto achou
  ReadRegStr $Navegador HKLM "SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe" ""
  StrCmp $Navegador "" 0 achou
  ReadRegStr $Navegador HKCU "SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe" ""
  StrCmp $Navegador "" 0 achou
  MessageBox MB_ICONSTOP "Não achei o Microsoft Edge nem o Google Chrome neste computador. Instale um deles e rode o instalador de novo."
  Abort
achou:
  ; perfil próprio do ERP: o login fica guardado e não se mistura com o navegador do dia a dia
  StrCpy $Args '--app=${URL} --user-data-dir="$INSTDIR\perfil" --no-first-run --no-default-browser-check'
FunctionEnd

Function Abrir
  Exec '"$Navegador" $Args'
FunctionEnd

Section "ERP"
  Call AcharNavegador
  SetOutPath "$INSTDIR"
  File "erp.ico"
  WriteUninstaller "$INSTDIR\desinstalar.exe"
  CreateShortCut "$DESKTOP\ERP.lnk" "$Navegador" "$Args" "$INSTDIR\erp.ico" 0
  CreateDirectory "$SMPROGRAMS\ERP"
  CreateShortCut "$SMPROGRAMS\ERP\ERP.lnk" "$Navegador" "$Args" "$INSTDIR\erp.ico" 0
  CreateShortCut "$SMPROGRAMS\ERP\Desinstalar o ERP.lnk" "$INSTDIR\desinstalar.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ERP" "DisplayName" "ERP"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ERP" "DisplayIcon" "$INSTDIR\erp.ico"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ERP" "DisplayVersion" "${VERSAO}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ERP" "UninstallString" '"$INSTDIR\desinstalar.exe"'
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ERP" "NoModify" 1
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ERP" "NoRepair" 1
SectionEnd

Section "Uninstall"
  Delete "$DESKTOP\ERP.lnk"
  RMDir /r "$SMPROGRAMS\ERP"
  RMDir /r "$INSTDIR"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ERP"
SectionEnd
