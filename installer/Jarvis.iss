; Inno Setup script for Jarvis (x64). Built by BUILD_JARVIS.ps1
#define MyAppName "Jarvis"
#define MyAppVersion "1.4"
#define MyAppPublisher "Project Jarvis contributors"
#define MyAppExeName "Jarvis.exe"

[Setup]
AppId={{3B0C51D7-92E4-4A68-8C1F-7D25A9E6B014}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\Jarvis
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
AllowNoIcons=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\installer-output
OutputBaseFilename=Jarvis-Setup-{#MyAppVersion}-x64
SetupIconFile=..\assets\jarvis.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\Jarvis\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\THIRD_PARTY_NOTICE.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\JARVIS_GUIDE.txt"; DestDir: "{app}"; Flags: ignoreversion


[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Jarvis guide"; Filename: "{app}\JARVIS_GUIDE.txt"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[Code]
procedure StopJarvis();
var
  rc: Integer;
begin
  { Close a running Jarvis and the helper programs it started, so files can be replaced. }
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM {#MyAppExeName}', '', SW_HIDE, ewWaitUntilTerminated, rc);
  Sleep(1500);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopJarvis();
  Result := '';
end;

function InitializeUninstall(): Boolean;
begin
  StopJarvis();
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  d: String;
begin
  { Privacy: offer to remove the user's own data (keys, customer register, logs, screen recordings). No is the default. }
  if (CurUninstallStep = usPostUninstall) and (not UninstallSilent) then
  begin
    d := ExpandConstant('{localappdata}\Jarvis\data');
    if DirExists(d) then
      if MsgBox('Delete your Jarvis data from this computer too?' + #13#10 + #13#10 +
                'This removes your saved AI keys, settings, logs and screen recordings. It cannot be undone.' + #13#10 +
                'Files in Documents\Jarvis are kept.' + #13#10 + #13#10 + 'Press No if you will install Jarvis again.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(d, True, True, True);
  end;
end;
