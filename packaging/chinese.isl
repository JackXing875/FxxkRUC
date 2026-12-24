; 安装和卸载时的中文。只有这个安装程序会出现的句子，其余的沿用 Inno Setup 自带的英文。
; 原文结尾没有句号的，译文也不加，程序会自己补上。

[LangOptions]
LanguageName=简体中文
LanguageID=$0804
LanguageCodePage=936

[Messages]

; 标题
SetupAppTitle=安装
SetupWindowTitle=安装 %1
UninstallAppTitle=卸载
UninstallAppFullTitle=卸载 %1
InformationTitle=提示
ConfirmTitle=确认
ErrorTitle=出错了

; 启动
SetupLdrStartupMessage=将安装 %1，要继续吗？
LdrCannotCreateTemp=无法创建临时文件，安装已中止
LdrCannotExecTemp=无法运行临时文件夹里的文件，安装已中止
LastErrorMessage=%1.%n%n错误 %2：%3
SetupFileMissing=缺少文件 %1，请重新下载安装程序。
SetupFileCorrupt=安装程序已损坏，请重新下载。
SetupFileCorruptOrWrongVer=安装程序已损坏，或者不完整，请重新下载。
InvalidParameter=命令行里有不认识的参数：%n%n%1
SetupAlreadyRunning=安装程序已经在运行了。
WindowsVersionNotSupported=这个程序不支持这台电脑上的 Windows 版本。
NotOnThisPlatform=这个程序不能在 %1 上运行。
OnlyOnThisPlatform=这个程序只能在 %1 上运行。
OnlyOnTheseArchitectures=这个程序只能装在下列处理器架构的 Windows 上：%n%n%1
WinVersionTooLowError=这个程序需要 %1 %2 或更新的版本。
SetupAppRunningError=%1 正在运行。%n%n请先关掉它，再点「确定」继续；点「取消」就不装了。
UninstallAppRunningError=%1 正在运行。%n%n请先关掉它，再点「确定」继续；点「取消」就不卸载了。
ErrorCreatingDir=无法创建文件夹「%1」
ErrorTooManyFilesInDir=文件夹「%1」里的文件太多，无法再创建文件

; 退出
ExitSetupTitle=退出安装
ExitSetupMessage=还没有装完，现在退出的话，程序就没有装上。%n%n以后可以重新运行安装程序。%n%n要退出吗？
AboutSetupMenuItem=关于安装程序(&A)...
AboutSetupTitle=关于安装程序
AboutSetupMessage=%1 版本 %2%n%3%n%n%1 主页：%n%4

; 按钮
ButtonBack=< 上一步(&B)
ButtonNext=下一步(&N) >
ButtonInstall=安装(&I)
ButtonOK=确定
ButtonCancel=取消
ButtonYes=是(&Y)
ButtonYesToAll=全是(&A)
ButtonNo=否(&N)
ButtonNoToAll=全否(&O)
ButtonFinish=完成(&F)
ButtonBrowse=浏览(&B)...
ButtonWizardBrowse=浏览(&R)...
ButtonNewFolder=新建文件夹(&M)

; 安装位置
ClickNext=点「下一步」继续，点「取消」退出安装。
BrowseDialogTitle=选择文件夹
BrowseDialogLabel=在下面选一个文件夹，然后点「确定」。
NewFolderName=新建文件夹
WizardSelectDir=安装位置
SelectDirDesc=要把 [name] 装在哪里？
SelectDirLabel3=[name] 会装到下面这个文件夹里。
SelectDirBrowseLabel=点「下一步」继续。想装到别处，就点「浏览」。
DiskSpaceGBLabel=至少需要 [gb] GB 可用空间。
DiskSpaceMBLabel=至少需要 [mb] MB 可用空间。
CannotInstallToNetworkDrive=不能装在网络驱动器上。
CannotInstallToUNCPath=不能装在网络路径上。
InvalidPath=请填写包括盘符的完整路径，例如：%n%nC:\APP
InvalidDrive=所选的驱动器不存在，或者无法访问，请换一个。
DiskSpaceWarningTitle=磁盘空间不足
DiskSpaceWarning=至少需要 %1 KB 可用空间，但所选的驱动器只剩 %2 KB。%n%n还是要继续吗？
DirNameTooLong=文件夹的名称或路径太长。
InvalidDirName=文件夹的名称无效。
BadDirName32=文件夹的名称里不能有这些字符：%n%n%1
DirExistsTitle=文件夹已经存在
DirExists=这个文件夹已经存在：%n%n%1%n%n还是要装到这里吗？
DirDoesntExistTitle=文件夹不存在
DirDoesntExist=这个文件夹不存在：%n%n%1%n%n要创建它吗？

; 选项
WizardSelectTasks=选项
SelectTasksDesc=装好以后，还要做什么？
SelectTasksLabel2=后一项装好以后也能在设置里改。

; 准备
WizardReady=准备安装
ReadyLabel1=将把 [name] 装到这台电脑上。
ReadyLabel2a=点「安装」开始。
ReadyLabel2b=点「安装」开始。
ReadyMemoDir=安装位置：
ReadyMemoTasks=选项：
WizardPreparing=准备安装
PreparingDesc=正在为安装 [name] 做准备。
PreviousInstallNotCompleted=上一次安装或卸载还没有完成，需要先重新启动电脑。%n%n重启之后，请重新运行 [name] 的安装程序。
CannotContinue=无法继续安装，请点「取消」退出。
PrepareToInstallNeedsRestart=需要先重新启动电脑。重启之后，请重新运行 [name] 的安装程序。%n%n现在重启吗？

; 安装
WizardInstalling=正在安装
InstallingLabel=正在安装 [name]，请稍等。
StatusCreateDirs=正在创建文件夹...
StatusExtractFiles=正在复制文件...
StatusCreateIcons=正在创建快捷方式...
StatusCreateRegistryEntries=正在写入注册表...
StatusSavingUninstall=正在保存卸载时要用的信息...
StatusRunProgram=就快好了...
StatusRollback=正在撤销...

; 完成
FinishedHeadingLabel=[name] 装好了
FinishedLabelNoIcons=以后可以从开始菜单打开它。
FinishedLabel=以后可以从开始菜单打开它。
ClickFinish=点「完成」退出安装程序。
FinishedRestartLabel=还需要重新启动电脑，[name] 才算装好。现在重启吗？
FinishedRestartMessage=还需要重新启动电脑，[name] 才算装好。%n%n现在重启吗？
YesRadio=现在重启(&Y)
NoRadio=以后再重启(&N)
RunEntryExec=打开 %1
RunEntryShellExec=查看 %1

; 安装时出错
SetupAborted=没有装完。%n%n解决问题以后，请重新运行安装程序。
AbortRetryIgnoreSelectAction=要怎么做？
AbortRetryIgnoreRetry=重试(&T)
AbortRetryIgnoreIgnore=忽略这个错误，继续(&I)
AbortRetryIgnoreCancel=取消安装
RetryCancelSelectAction=要怎么做？
RetryCancelRetry=重试(&T)
RetryCancelCancel=取消
ErrorInternal2=内部错误：%1
ErrorFunctionFailedNoCode=%1 失败
ErrorFunctionFailed=%1 失败，代码 %2
ErrorFunctionFailedWithMessage=%1 失败，代码 %2.%n%3
ErrorExecutingProgram=无法运行：%n%1
ErrorRegOpenKey=无法打开注册表项：%n%1\%2
ErrorRegCreateKey=无法创建注册表项：%n%1\%2
ErrorRegWriteKey=无法写入注册表项：%n%1\%2
FileAbortRetryIgnoreSkipNotRecommended=跳过这个文件（不推荐）(&S)
FileAbortRetryIgnoreIgnoreNotRecommended=忽略这个错误，继续（不推荐）(&I)
SourceIsCorrupted=安装程序里的文件已损坏
SourceDoesntExist=安装程序里没有文件「%1」
ExistingFileReadOnly2=原有的文件是只读的，无法替换。
ExistingFileReadOnlyRetry=去掉只读，再试一次(&R)
ExistingFileReadOnlyKeepExisting=保留原有的文件(&K)
ErrorReadingExistingDest=读取原有的文件时出错：
FileExistsSelectAction=要怎么做？
FileExists2=文件已经存在。
FileExistsOverwriteExisting=替换原有的文件(&O)
FileExistsKeepExisting=保留原有的文件(&K)
FileExistsOverwriteOrKeepAll=后面的都这样处理(&D)
ExistingFileNewerSelectAction=要怎么做？
ExistingFileNewer2=原有的文件比要装的更新。
ExistingFileNewerOverwriteExisting=替换原有的文件(&O)
ExistingFileNewerKeepExisting=保留原有的文件（推荐）(&K)
ExistingFileNewerOverwriteOrKeepAll=后面的都这样处理(&D)
ErrorChangingAttr=修改原有文件的属性时出错：
ErrorCreatingTemp=在安装位置创建文件时出错：
ErrorReadingSource=读取安装程序里的文件时出错：
ErrorCopying=复制文件时出错：
ErrorReplacingExistingFile=替换原有的文件时出错：
ErrorRenamingTemp=在安装位置给文件改名时出错：
ErrorRestartingComputer=没能重新启动电脑，请自己重启。

; 卸载
UninstallNotFound=文件「%1」不存在，无法卸载。
UninstallOpenError=文件「%1」打不开，无法卸载
UninstallUnsupportedVer=不认识卸载记录「%1」的格式，无法卸载
UninstallUnknownEntry=卸载记录里有不认识的内容（%1）
UninstallDataCorrupted=文件「%1」已损坏，无法卸载
ConfirmUninstall=要卸载 %1 吗？
UninstallOnlyOnWin64=只能在 64 位的 Windows 上卸载。
OnlyAdminCanUninstall=需要管理员权限才能卸载。
UninstallStatusLabel=正在卸载 %1，请稍等。
UninstalledAll=%1 已经卸载。
UninstalledMost=%1 已经卸载，但有些文件没能删掉，可以自己删除。
UninstalledAndNeedsRestart=还需要重新启动电脑，%1 才算卸载完。%n%n现在重启吗？
WizardUninstalling=正在卸载
StatusUninstalling=正在卸载 %1...
ShutdownBlockReasonInstallingApp=正在安装 %1。
ShutdownBlockReasonUninstallingApp=正在卸载 %1。
