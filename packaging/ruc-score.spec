# 把桌面版打包成一个文件夹，由 packaging/build.py 调用。
# ruff: noqa: F821  Analysis、PYZ 这些名字由 PyInstaller 提供

import importlib.util
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

SOURCE = Path(SPECPATH).parent / "src"
sys.path.insert(0, str(SOURCE))

from ruc_score import __version__  # noqa: E402

numbers = (*map(int, __version__.split(".")), 0)
about = {
    "FileDescription": "RUC-Score",  # 通知和任务管理器里显示的名字
    "FileVersion": __version__,
    "ProductName": "RUC-Score",
    "ProductVersion": __version__,
    "CompanyName": "JackXing875",
    "LegalCopyright": "MIT License",
    "OriginalFilename": "RUC-Score.exe",
}
version = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[
        StringFileInfo([StringTable("080404B0", [StringStruct(*item) for item in about.items()])]),
        VarFileInfo([VarStruct("Translation", [0x0804, 1200])]),
    ],
)

# WebView2 的组件借用 pywebview 里带的，pywebview 本身用不上
lib = Path(importlib.util.find_spec("webview").origin).parent / "lib"
loader = Path("runtimes/win-x64/native/WebView2Loader.dll")
components = [
    (str(lib / "Microsoft.Web.WebView2.Core.dll"), "webview2"),
    (str(lib / "Microsoft.Web.WebView2.WinForms.dll"), "webview2"),
    (str(lib / loader), str("webview2" / loader.parent)),
]

analysis = Analysis(
    [str(Path(SPECPATH) / "launch.py")],
    pathex=[str(SOURCE)],
    # 源码也带上：放到服务器上运行时，装过去的就是它
    datas=[*collect_data_files("ruc_score", include_py_files=True), *components],
    # asyncssh 的加密算法是运行时才加载的，PyInstaller 看不出来
    hiddenimports=[*collect_submodules("ruc_score"), *collect_submodules("asyncssh")],
    excludes=["doctest", "pdb", "pydoc", "setuptools", "tkinter", "unittest", "webview"],
)
executable = EXE(
    PYZ(analysis.pure),
    analysis.scripts,
    exclude_binaries=True,
    name="RUC-Score",
    icon=str(SOURCE / "ruc_score/desktop/app.ico"),
    version=version,
    console=False,
    upx=False,
)
COLLECT(executable, analysis.binaries, analysis.datas, name="RUC-Score", upx=False)
