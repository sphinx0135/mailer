; mailer per-user installer. Built by scripts\build_installer.ps1.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{C7F5A8D1-2E4B-4C9A-8F6D-1A2B3C4D5E6F}
AppName=mailer
AppVersion={#AppVersion}
AppPublisher=mailer
DefaultDirName={localappdata}\Programs\mailer
DefaultGroupName=mailer
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist\installer
OutputBaseFilename=mailer-Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ChangesEnvironment=yes
CloseApplications=yes
; Single shared icon asset used by both the installer and the built EXE.
; Replace assets/ICON_PLACEHOLDER.txt by adding a real Windows .ico at assets/mailer.ico.
#ifexist "..\assets\mailer.ico"
SetupIconFile=..\assets\mailer.ico
#endif
UninstallDisplayIcon={app}\mailer.exe
UninstallDisplayName=mailer

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "addtopath"; Description: "Add mailer to PATH (recommended)"; GroupDescription: "Other tasks:";

[Files]
Source: "..\dist\mailer.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\mailer"; Filename: "{app}\mailer.exe"; WorkingDir: "{app}"

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\App Paths\mailer.exe"; ValueType: string; ValueName: ""; ValueData: "{app}\mailer.exe"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};{app}"; Flags: preservestringtype; Tasks: addtopath; Check: NeedsAddPath('{app}')

[Code]
function GetUserPath: string;
begin
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', Result) then
    Result := '';
end;

function PathContains(const Path, Dir: string): Boolean;
var
  Rest, Entry: string;
begin
  Result := False;
  Rest := Path;
  while Rest <> '' do
  begin
    if Pos(';', Rest) > 0 then
    begin
      Entry := Copy(Rest, 1, Pos(';', Rest) - 1);
      Rest := Copy(Rest, Pos(';', Rest) + 1, Length(Rest));
    end
    else
    begin
      Entry := Rest;
      Rest := '';
    end;
    Entry := Trim(Entry);
    if (Entry <> '') and (CompareText(Entry, Dir) = 0) then
    begin
      Result := True;
      Exit;
    end;
  end;
end;

function NeedsAddPath(Param: string): Boolean;
begin
  Result := not PathContains(GetUserPath, ExpandConstant(Param));
end;

procedure RemoveFromUserPath(const Dir: string);
var
  Path, Rest, Entry, NewPath: string;
begin
  Path := GetUserPath;
  Rest := Path;
  NewPath := '';
  while Rest <> '' do
  begin
    if Pos(';', Rest) > 0 then
    begin
      Entry := Copy(Rest, 1, Pos(';', Rest) - 1);
      Rest := Copy(Rest, Pos(';', Rest) + 1, Length(Rest));
    end
    else
    begin
      Entry := Rest;
      Rest := '';
    end;
    if (Trim(Entry) <> '') and (CompareText(Trim(Entry), Dir) <> 0) then
    begin
      if NewPath <> '' then
        NewPath := NewPath + ';';
      NewPath := NewPath + Entry;
    end;
  end;
  if NewPath <> Path then
    RegWriteExpandStringValue(HKCU, 'Environment', 'Path', NewPath);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    RemoveFromUserPath(ExpandConstant('{app}'));
  end;
  if CurUninstallStep = usPostUninstall then
    if UninstallSilent or (MsgBox(
      'Also remove mailer config/state data in %LOCALAPPDATA%\mailer and %APPDATA%\mailer?',
      mbConfirmation,
      MB_YESNO or MB_DEFBUTTON1
    ) = IDYES) then
    begin
      DelTree(ExpandConstant('{localappdata}\mailer'), True, True, True);
      DelTree(ExpandConstant('{userappdata}\mailer'), True, True, True);
    end;
end;
