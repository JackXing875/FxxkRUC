; Windows 安装程序，由 packaging/build.py 调用，需要 Inno Setup 6.7 或更新的版本。
; 只装给当前用户，不需要管理员权限。

#ifndef Version
  #error 请运行 python packaging/build.py
#endif
#define Name "RUC-Score"
#define Home "https://github.com/JackXing875/FxxkRUC"
#define RunKey "Software\Microsoft\Windows\CurrentVersion\Run"
#define ApprovedKey "Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"

[Setup]
AppId={#Name}
AppName={#Name}
AppVersion={#Version}
AppVerName={#Name}
AppPublisher=JackXing875
AppPublisherURL={#Home}
AppSupportURL={#Home}/issues
AppUpdatesURL={#Home}/releases
VersionInfoVersion={#Version}
VersionInfoDescription={#Name} 安装程序
UninstallDisplayIcon={app}\{#Name}.exe
OutputDir=..\dist
OutputBaseFilename={#Name}-Setup
SetupIconFile=..\src\ruc_score\desktop\app.ico
SetupMutex={#Name}-Setup

PrivilegesRequired=lowest
DefaultDirName={autopf}\{#Name}
MinVersion=10.0.17763
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2/max
SolidCompression=yes
; 正在运行的程序由下面的代码请它退出，比系统的办法可靠
CloseApplications=no
; 不提权安装用不着这层防护，而从这里打开的程序会继承它，读不了经过目录联接的文件夹
RedirectionGuard=no

DisableProgramGroupPage=yes
WizardStyle=modern dynamic
WizardBackColor=#faf9f5
WizardBackColorDynamicDark=#252522
WizardImageFile=wizard\page-*.png
WizardImageFileDynamicDark=wizard\page-*.png
WizardImageBackColor=none
WizardImageBackColorDynamicDark=none
WizardSmallImageFile=wizard\icon-*.png
WizardSmallImageBackColor=none
WizardSmallImageFileDynamicDark=wizard\icon-*.png

[Languages]
Name: zh; MessagesFile: "compiler:Default.isl,chinese.isl"

[Tasks]
; 升级时不再问，也不改动现在的样子
Name: desktopicon; Description: "在桌面上放一个图标"; Check: not Upgrading
Name: autostart; Description: "开机后自动在后台查分"; Check: not Upgrading

[Files]
Source: "..\build\app\{#Name}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs
Source: "..\build\LICENSES.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#Name}"; Filename: "{app}\{#Name}.exe"
Name: "{autodesktop}\{#Name}"; Filename: "{app}\{#Name}.exe"; Tasks: desktopicon

[Registry]
; 和程序里「开机自动启动」写的是同一处，卸载时由下面的代码删掉
Root: HKCU; Subkey: "{#RunKey}"; ValueType: string; ValueName: "{#Name}"; ValueData: """{app}\{#Name}.exe"" app --hidden"; Tasks: autostart
Root: HKCU; Subkey: "{#ApprovedKey}"; ValueType: none; ValueName: "{#Name}"; Flags: deletevalue dontcreatekey; Tasks: autostart

[Run]
Filename: "{app}\{#Name}.exe"; Description: "打开 {#Name}"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
; 更新到一半断了电，会留下来
Type: files; Name: "{app}\{#Name}.exe.old"
Type: filesandordirs; Name: "{app}\_internal.old"

[Code]
var
  Home: String;         { 要更新的程序在哪个文件夹，结尾带斜杠。第一次安装就是空的 }
  Kept, Done: Boolean;  { 旧版本挪到一边了；新版本装好了 }

function Upgrading: Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\{#Name}.exe'));
end;

{ 正在运行的程序，它的文件不能改写 }
function Writable(Path: String): Boolean;
begin
  Result := False;
  try
    TFileStream.Create(Path, fmOpenReadWrite or fmShareDenyNone).Free;
    Result := True;
  except
    Log(GetExceptionMessage);
  end;
end;

{ 请正在运行的程序退出。它用的可能是别的数据目录，所以最后看文件能不能改写 }
function Stopped: Boolean;
var
  Path: String;
  Code, Tries: Integer;
begin
  Path := ExpandConstant('{app}\{#Name}.exe');
  { 能改写就是没在运行，不用去叫它。上次没装完的话，它也打不开 }
  Result := not FileExists(Path) or Writable(Path);
  if Result then
    Exit;
  Exec(Path, 'web --stop', '', SW_HIDE, ewWaitUntilTerminated, Code);
  while not Result and (Tries < 25) do
  begin
    Result := Writable(Path);
    if not Result then
      Sleep(200);
    Tries := Tries + 1;
  end;
end;

{ 给文件夹改名。里面有文件正在用就改不了，例如杀毒软件在扫描，等一会儿再试 }
function Moved(Source, Target: String): Boolean;
var
  Tries: Integer;
begin
  Result := not DirExists(Source);
  while not Result and (Tries < 25) do
  begin
    DelTree(Target, True, True, True);
    Result := RenameFile(Source, Target);
    if not Result then
      Sleep(200);
    Tries := Tries + 1;
  end;
end;

{ 复制过去。杀毒软件可能在扫描，等一会儿再试 }
function Copied(Source, Target: String): Boolean;
var
  Tries: Integer;
begin
  Result := False;
  while not Result and (Tries < 25) do
  begin
    Result := CopyFile(Source, Target, False);
    if not Result then
      Sleep(200);
    Tries := Tries + 1;
  end;
end;

{ 旧版本先挪到一边，装好了再删，中途出了问题还能放回去。
  两样 .old 都在，就是上次装到一半断了电：它们是完整的，现在的多半不是，不能拿现在的去换。
  所以挪的时候程序在前、文件夹在后，删的时候也是程序在前 }
function KeepOld: Boolean;
begin
  Kept := FileExists(Home + '{#Name}.exe.old') and DirExists(Home + '_internal.old');
  if not Kept then
  begin
    DelTree(Home + '_internal.old', True, True, True);
    Kept := not DirExists(Home + '_internal.old')  { 没删干净的话，下次会被当成完整的 }
      and Copied(Home + '{#Name}.exe', Home + '{#Name}.exe.old')
      and Moved(Home + '_internal', Home + '_internal.old');
    if not Kept then
      DeleteFile(Home + '{#Name}.exe.old');
  end;
  Result := Kept;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  if not Upgrading then
    Exit;
  Home := ExpandConstant('{app}\');
  if not Stopped then
    Result := '{#Name} 还在运行。请在任务栏右边的图标上点右键，选「退出」，然后重新运行安装程序。'
  else if not KeepOld then
    Result := '{#Name} 的文件正在被别的程序占用。请过一会儿再试，或者重新启动电脑以后再安装。';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and Kept then
  begin
    Done := True;
    if DeleteFile(Home + '{#Name}.exe.old') then
      DelTree(Home + '_internal.old', True, True, True);
  end;
end;

procedure DeinitializeSetup;
var
  Code: Integer;
begin
  if Kept and not Done
    and Copied(Home + '{#Name}.exe.old', Home + '{#Name}.exe')
    and Moved(Home + '_internal.old', Home + '_internal') then
    DeleteFile(Home + '{#Name}.exe.old');
  { 在程序里点的「更新」。不管装没装上，都要重新打开，不能就这么停了 }
  if (Home <> '') and (ExpandConstant('{param:update|no}') = 'yes') then
    Exec(Home + '{#Name}.exe', '', '', SW_SHOWNORMAL, ewNoWait, Code);
end;

{ 第一次安装在「选项」这一页就能点安装；升级时没有别的页，才需要「准备安装」 }
function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = wpReady) and not Upgrading;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpSelectTasks then
    WizardForm.NextButton.Caption := SetupMessage(msgButtonInstall)
  else if (CurPageID = wpReady) and Upgrading then
  begin
    WizardForm.PageNameLabel.Caption := '更新 {#Name}';
    WizardForm.PageDescriptionLabel.Caption := '将更新到 {#Version}。';
    WizardForm.ReadyLabel.Caption := '成绩记录、登录状态和设置都会保留。';
    WizardForm.NextButton.Caption := '更新(&U)';
  end;
end;

function Data: String;
begin
  Result := GetEnv('RUC_SCORE_HOME');
  if Result = '' then
    Result := ExpandConstant('{%USERPROFILE}\.ruc-score');
end;

{ 查分和选课是不是放在服务器上了。left 是已经搬回来了，只是那边还没有删干净 }
function OnServer: Boolean;
var
  Text: AnsiString;
begin
  Result := LoadStringFromFile(Data + '\server.json', Text) and (Pos('"phase": "left"', Text) = 0);
end;

function InitializeUninstall: Boolean;
begin
  Result := UninstallSilent or not OnServer
    or (MsgBox('查分和选课现在在你的服务器上运行，卸载以后不会停。' #13#10#13#10 '想让它停下来，请选「否」，打开 {#Name}，在「设置」里点「搬回这台电脑」，然后再来卸载。' #13#10#13#10 '现在就卸载，让服务器上的接着运行吗？',
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Command, Warning: String;
begin
  if (CurUninstallStep = usUninstall) and not Stopped then
  begin
    SuppressibleMsgBox('{#Name} 还在运行。请在任务栏右边的图标上点右键，选「退出」，然后再卸载。', mbError, MB_OK, IDOK);
    Abort;
  end
  else if CurUninstallStep = usPostUninstall then
  begin
    { 开机自启可能是在程序里打开的；用 Python 装的另一份登记的，就不动它 }
    if RegQueryStringValue(HKCU, '{#RunKey}', '{#Name}', Command)
      and (Pos(Lowercase(ExpandConstant('{app}\')), Lowercase(Command)) > 0) then
    begin
      RegDeleteValue(HKCU, '{#RunKey}', '{#Name}');
      RegDeleteValue(HKCU, '{#ApprovedKey}', '{#Name}');
    end;
    Warning := '它们在 ' + Data + '，删掉就找不回来了。以后还想用的话，请选「否」。';
    if OnServer then
      Warning := Warning + #13#10#13#10 '登录服务器用的钥匙也在里面。删掉以后，就不能再从这台电脑让服务器上的停下来。';
    if not UninstallSilent and (GetEnv('RUC_SCORE_HOME') = '') and DirExists(Data)
      and (MsgBox('成绩记录、登录状态和设置要一起删掉吗？' #13#10#13#10 + Warning, mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES) then
      DelTree(Data, True, True, True);
  end;
end;
