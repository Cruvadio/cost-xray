; Built by windows/build.ps1 from the two-entry-point PyInstaller bundle.
#define CliHash GetSHA256OfFile(AddBackslash(SourceDir) + "cx.exe")
#define GuiHash GetSHA256OfFile(AddBackslash(SourceDir) + "CostXray.exe")

[Setup]
AppId={{A983DD1A-7680-453B-A369-473780CAF0A4}
AppName=Cost Xray
AppVersion={#AppVersion}
AppSupportURL=https://github.com/Cruvadio/cost-xray
VersionInfoVersion={#AppVersion}
MinVersion=10.0.22000
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\Cost Xray
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
UninstallDisplayIcon={app}\CostXray.exe
UninstallLogMode=append
CloseApplications=no
RestartApplications=no
SetupIconFile={#AppIcon}
OutputDir={#OutputDir}
OutputBaseFilename=CostXray-{#AppVersion}-windows-x64-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[CustomMessages]
english.StartShortcut=Add a shortcut to the Start menu
russian.StartShortcut=Добавить ярлык в меню «Пуск»
english.ForeignDir=Choose an empty folder for a new installation. To update Cost Xray, use its original folder with the original executables.
russian.ForeignDir=Для новой установки выберите пустую папку. Для обновления используйте папку прежней установки с исходными исполняемыми файлами.
english.Busy=Exit Cost Xray from the tray, finish CLI sessions and stop the report worker with cx stop. Then try again.
russian.Busy=Выйдите из Cost Xray через меню в трее, завершите сеансы CLI и остановите обработчик командой cx stop. Затем повторите попытку.
english.CleanupFailed=Cost Xray could not prepare for removal. Exit the tray app and finish CLI sessions. Verify the installed files and try again.
russian.CleanupFailed=Не удалось подготовить Cost Xray к удалению. Выйдите из приложения через трей и завершите сеансы CLI. Проверьте файлы установки и повторите попытку.

[Tasks]
Name: "startmenuicon"; Description: "{cm:StartShortcut}"
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\CostXray.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\cx.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\Cost Xray"; Filename: "{app}\CostXray.exe"; WorkingDir: "{app}"; Tasks: startmenuicon; Check: ShortcutFree('{userprograms}')
Name: "{userdesktop}\Cost Xray"; Filename: "{app}\CostXray.exe"; WorkingDir: "{app}"; Tasks: desktopicon; Check: ShortcutFree('{userdesktop}')

[Run]
Filename: "{app}\CostXray.exe"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,Cost Xray}"; Flags: nowait postinstall skipifsilent unchecked

[Code]
function ShortcutFree(const Folder: String): Boolean;
begin
  Result := not FileOrDirExists(ExpandConstant(Folder) + '\Cost Xray.lnk');
end;

function EmptyFolder(const Folder: String): Boolean;
var
  Entry: TFindRec;
begin
  Result := not FileOrDirExists(Folder);
  if Result then Exit;
  if not FindFirst(AddBackslash(Folder) + '*', Entry) then Exit;
  try
    repeat
      if (Entry.Name <> '.') and (Entry.Name <> '..') then Exit;
    until not FindNext(Entry);
    Result := True;
  finally
    FindClose(Entry);
  end;
end;

function Matches(const Filename, Digest: String): Boolean;
begin
  Result := False;
  if not FileExists(Filename) then Exit;
  try
    Result := CompareText(GetSHA256OfFile(Filename), Digest) = 0;
  except
    Log(GetExceptionMessage);
  end;
end;

function Busy(const Filename: String): Boolean;
var
  Stream: TFileStream;
begin
  // Open the existing file without truncation. Never terminate its process.
  Result := True;
  try
    Stream := TFileStream.Create(Filename, fmOpenWrite or fmShareExclusive);
    Stream.Free;
    Result := False;
  except
    Log(GetExceptionMessage);
  end;
end;

function ExecutablesBusy: Boolean;
begin
  Result := Busy(ExpandConstant('{app}\cx.exe')) or
            Busy(ExpandConstant('{app}\CostXray.exe'));
end;

procedure RegisterPreviousData(PreviousDataKey: Integer);
begin
  SetPreviousData(PreviousDataKey, 'CostXrayFolder', ExpandConstant('{app}'));
  SetPreviousData(PreviousDataKey, 'CliHash', '{#CliHash}');
  SetPreviousData(PreviousDataKey, 'GuiHash', '{#GuiHash}');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Folder, Previous: String;
begin
  Folder := ExpandConstant('{app}');
  Previous := GetPreviousData('CostXrayFolder', '');
  Result := CustomMessage('ForeignDir');
  if Previous = '' then begin
    if EmptyFolder(Folder) then Result := '';
    Exit;
  end;
  if CompareText(Previous, Folder) <> 0 then Exit;
  if ExecutablesBusy then begin
    Result := CustomMessage('Busy');
    Exit;
  end;
  if Matches(Folder + '\cx.exe', GetPreviousData('CliHash', '')) and
     Matches(Folder + '\CostXray.exe', GetPreviousData('GuiHash', '')) then
    Result := '';
end;

procedure StopRemoval(const MessageText: String);
begin
  Log(MessageText);
  if not UninstallSilent then MsgBox(MessageText, mbError, MB_OK);
  Abort;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Cli: String;
  Code, Attempt: Integer;
begin
  // Run only after confirmation and before Inno removes any tracked files.
  if CurUninstallStep <> usUninstall then Exit;
  Cli := ExpandConstant('{app}\cx.exe');
  if not Matches(Cli, '{#CliHash}') or
     not Matches(ExpandConstant('{app}\CostXray.exe'), '{#GuiHash}') then
    StopRemoval(CustomMessage('CleanupFailed'));
  if not Exec(Cli, '--cx-uninstall', ExpandConstant('{app}'), SW_HIDE,
              ewWaitUntilTerminated, Code) or (Code <> 0) then begin
    Log('cx --cx-uninstall failed (' + IntToStr(Code) + ')');
    StopRemoval(CustomMessage('CleanupFailed'));
  end;
  for Attempt := 1 to 25 do begin
    if not ExecutablesBusy then Exit;
    Sleep(100);
  end;
  if ExecutablesBusy then StopRemoval(CustomMessage('Busy'));
end;
