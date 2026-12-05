; ======================================================================
; StudyFlow — Inno Setup installer (Windows, 64-bit)
;
; Built by desktop\build.bat, which passes the version from version.json:
;     iscc.exe /DAppVersion=1.11.94 desktop\studyflow.iss
; The fallback below ("1.11.94") exists only so the script still parses
; standalone; a real build ALWAYS overrides it from version.json.
;
; Install / upgrade / uninstall:
;   * Installs the PyInstaller one-directory bundle (dist\StudyFlow\*)
;     into {autopf}\StudyFlow. Per-user install (PrivilegesRequired=
;     lowest) — no admin rights needed for StudyFlow itself.
;   * Upgrade: same AppId, same folder — Inno replaces the program
;     files in place. User data is NEVER in {app}, so an upgrade
;     cannot touch it (see "User data" below).
;   * Uninstall: removes {app} only. It NEVER deletes
;     %APPDATA%\KonkurApp (state.json, testbook.json, seq.json,
;     credentials, backups, code-backups). There is deliberately NO
;     [UninstallDelete] entry pointing at the data dir.
;
; User data
; ---------
; All user data lives OUTSIDE the install folder, in
; %APPDATA%\KonkurApp (resolved by srv/common.py resolve_data_dir(),
; honoured via KONKUR_DATA_DIR). The installer never writes there,
; never reads there, and never deletes there. If the user uninstalls
; and later reinstalls, their progress, books, exams, tasks and
; backups are still there. (Deleting the data dir is a separate,
; deliberate, manual act — see desktop\README.md "Uninstall".)
;
; WebView2
; --------
; The app window needs the Microsoft Edge WebView2 Evergreen runtime.
; It is a Microsoft system component, NOT bundled (a fixed-version
; runtime would be ~180 MB and would go stale; the Evergreen runtime
; auto-updates with Edge). InitializeSetup() detects it via the
; EdgeUpdate registration key; when it is missing the installer offers
; to open the official Microsoft Evergreen Bootstrapper download page
; (https://go.microsoft.com/fwlink/p/?LinkId=2124703). If the user
; accepts, setup stops so they can install the runtime first and then
; re-run StudyFlow-Setup.exe. If they decline, setup continues with a
; warning — and the launcher itself refuses to show a blank window,
; showing the same download link instead. Windows 11 machines that
; have Microsoft Edge or Office installed normally already have it.
; The offline alternative is the Evergreen Standalone Installer from
; the official WebView2 download page:
; https://developer.microsoft.com/en-us/microsoft-edge/webview2/
; (pick the x64 standalone installer). Do NOT bundle a fixed-version
; runtime unless that page ever stops offering Evergreen.
;
; In-app auto-update is NOT compatible with this build (see
; desktop\README.md "Updates"): desktop updates happen ONLY by
; running a newer StudyFlow-Setup.exe. The installer never runs the
; app's own updater.
; ======================================================================

#ifndef AppVersion
  #error "AppVersion is not defined. Build through desktop\build.bat, which passes /DAppVersion=<version from version.json>."
#endif

#define AppName "StudyFlow"
#define AppPublisher "StudyFlow"
#define AppURL "https://github.com/ParhammPm/studyflow"

[Setup]
AppId={{BA11112B-E2EC-495A-8619-93EDAB0C36EE}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}
AppUpdatesURL={#AppURL}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
; P3 (5 Dec 2026, phase 3, DSK-26): WebView2 does not exist below
; Windows 10, so installing there only ends in a confusing first
; launch. Refuse older Windows here with a clear message instead.
; (ARM64 needs no change: ArchitecturesAllowed=x64compatible already
; matches Arm64 Windows 11 via x64 emulation - the audit's claim
; that it "throws out ARM64 completely" is wrong, see the Inno
; Setup 6.3 "Architecture Identifiers" help topic. A native ARM64
; build would still be a separate decision.)
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; All paths below are anchored to {#SourcePath} (the desktop\ folder
; containing this script), so the result does not depend on the
; current directory ISCC is launched from. build.bat always runs from
; the tree root, but the paths still resolve the same way.
OutputDir={#SourcePath}..\dist
OutputBaseFilename=StudyFlow-Setup-v{#AppVersion}
SetupIconFile={#SourcePath}icon.ico
UninstallDisplayIcon={app}\StudyFlow.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; If the app is running during an upgrade, ask to close it instead of
; failing on locked files. The installer never kills the server
; silently; the user closes StudyFlow first.
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; \
    GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; The whole one-directory bundle. __pycache__ / *.pyc are excluded.
; NOTE: the bundle must contain NO user-data/secret files — build.bat
; runs an explicit guard on dist\ before Inno ever runs, and the CI
; workflow repeats it. Do not add any file from %APPDATA% here.
Source: "{#SourcePath}..\dist\StudyFlow\*"; DestDir: "{app}"; \
    Flags: ignoreversion recursesubdirs createallsubdirs
; (No Excludes needed: the .spec lists files explicitly, so dist\
;  contains no __pycache__ or *.pyc. If that ever changes, add an
;  Excludes entry here AND a guard check in build.bat.)

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\StudyFlow.exe"
Name: "{group}\{cm:UninstallProgram,{#AppName}}"; \
    Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\StudyFlow.exe"; \
    Tasks: desktopicon

[Run]
Filename: "{app}\StudyFlow.exe"; \
    Description: "{cm:LaunchProgram,{#StringChange(AppName, '&', '&&')}}"; \
    Flags: nowait postinstall skipifsilent

[Code]
const
  WebView2DownloadURL =
    'https://go.microsoft.com/fwlink/p/?LinkId=2124703';
  { EdgeUpdate registration for the WebView2 Evergreen runtime. }
  WebView2ClientKey =
    'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';

function IsWebView2Installed(): Boolean;
var
  Version: string;
begin
  Result := False;
  { Per-machine or per-user registration, 64-bit node only.
    P3 (5 Dec 2026, phase 3, DSK-19): the old code also accepted the
    WOW6432Node (32-bit) node - a 32-bit-only runtime made the check
    say "installed", but the 64-bit loader of the app cannot use a
    32-bit runtime, so the install passed and the first launch died
    with M6. The installer runs in 64-bit mode, so both registry
    reads below already use the 64-bit view; no Wow64 node is read.
    The runtime counts as installed only when "pv" (product version)
    is greater than 0.0.0.0 (per Microsoft's docs); a bare 0.0.0.0
    registration does not count. }
  if RegQueryStringValue(HKLM, WebView2ClientKey, 'pv', Version) then
    Result := (Version <> '') and (Version <> '0.0.0.0');
  if (not Result) and
     RegQueryStringValue(HKCU, WebView2ClientKey, 'pv', Version) then
    Result := (Version <> '') and (Version <> '0.0.0.0');
end;

function IsStudyFlowServerRunning(): Boolean;
var
  Req: Variant;
begin
  { P2 (5 Dec 2026, phase 3, DSK-11): the installer used to be blind
    to a running web-mode server (python.exe from the chat zip) or a
    portable exe from another folder - Restart Manager only tracks
    processes holding files under the install folder, so the upgrade succeeded
    and the next launch hit M2 ("port already in use"). Probe the
    port first: if anything answers /api/health on 127.0.0.1:8765,
    warn and let the user close it before upgrading. Best effort -
    any failure (no WinHttp, no listener, non-HTTP service) means
    "proceed": the launcher's own port probe is the backstop, and a
    stalled installer here would be worse than a missed warning. }
  Result := False;
  try
    Req := CreateOleObject('WinHttp.WinHttpRequest.5.1');
    Req.SetTimeouts(2000, 2000, 2000, 2000);
    Req.Open('GET', 'http://127.0.0.1:8765/api/health', False);
    Req.Send;
    Result := (Req.Status = 200);
  except
    Result := False;
  end;
end;

function InitializeSetup(): Boolean;
var
  Answer: Integer;
  ErrorCode: Integer;
  NL: string;
begin
  Result := True;
  NL := Chr(13) + Chr(10);
  { DSK-11: a running copy (web server or portable exe) holds port
    8765 and the upgrade would strand it. Warn first; Yes stops
    setup so the user can close the other copy, No installs anyway
    (the launcher will report the port conflict at first launch). }
  if IsStudyFlowServerRunning() then
  begin
    Answer := MsgBox(
      'A StudyFlow server is already running on this computer (port 8765).' + NL + NL +
      'It may be the web version (start.bat) or a portable copy running from another folder. ' +
      'If you upgrade now, the running copy keeps the port and the new version cannot start until it is closed.' + NL + NL +
      'Click Yes to stop setup now so you can close the running copy first, then run this installer again.' + NL +
      'Click No to install anyway (you will have to close the running copy before launching the new version).',
      mbConfirmation, MB_YESNO);
    if Answer = IDYES then
    begin
      Result := False;
      Exit;
    end;
  end;
  if IsWebView2Installed() then
    Exit;
  { Missing runtime: no silent failure, no blank window later.
    Offer the official Microsoft download first; stopping setup here
    is the clean path (install runtime, re-run this setup). Declining
    still installs StudyFlow, but the launcher will show the same
    download link at first launch instead of a window. }
  { NOTE: never start a line with a hash character here — the Inno
    preprocessor treats a leading hash as a directive and aborts
    with "Unknown preprocessor directive". That is why newlines use
    the NL variable below instead of the hash character escapes. }
  NL := Chr(13) + Chr(10);
  Answer := MsgBox(
    'Microsoft Edge WebView2 Runtime was not found on this computer.' + NL + NL +
    'StudyFlow needs this free Microsoft component to show its window. ' +
    'It is not the Edge browser itself, and it updates itself automatically.' + NL + NL +
    'Click Yes to open the official Microsoft download page now ' +
    '(setup will stop — install WebView2, then run StudyFlow-Setup again).' + NL +
    'Click No to install StudyFlow anyway (it will ask for WebView2 again ' +
    'when you first launch it).',
    mbConfirmation, MB_YESNO);
  if Answer = IDYES then
  begin
    ShellExec('open', WebView2DownloadURL, '', '', SW_SHOW,
      ewNoWait, ErrorCode);
    Result := False;
    Exit;
  end;
  MsgBox(
    'Continuing without WebView2. StudyFlow will show the download link ' +
    'again at first launch — install the runtime from the Microsoft page ' +
    'before using the app.',
    mbInformation, MB_OK);
end;
