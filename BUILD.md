# 构建与测试 / Build and test

读取器另需 .NET 9 SDK。下列测试使用模拟数据。请在独立测试环境中运行，避免把测试日志写入个人配置目录。

Building the bundled reader also requires the .NET 9 SDK. The tests below use simulated inputs. The temporary user data folder keeps test logs separate from personal settings.

源码位于 `source` 分支。请在 Windows x64 下用 PowerShell 从仓库根目录执行。使用 Python 3.10 x64（带 Tkinter），在新建的虚拟环境中安装 PyInstaller 6.22.3。玩家可以直接下载 Releases 中的 ZIP。

Source lives on the `source` branch. From the repository root on Windows x64, run the commands in PowerShell with Python 3.10 x64 including Tkinter. Players can use the ZIP under Releases.

```powershell
py -3.10 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install PyInstaller==6.22.3
& $py tests/regression.py
$env:LOCALAPPDATA = Join-Path $PWD "build\testdata"
& $py tests/test_engine.py
& $py tests/test_controller.py
& $py tests/test_minigame.py
& $py -m PyInstaller --noconfirm --onedir --windowed --name StardewAutoFish --exclude-module cv2 --exclude-module numpy --exclude-module PIL --exclude-module mss --exclude-module pyautogui run.pyw
dotnet publish memtool/sdvmem.csproj -c Release -r win-x64 --self-contained true -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true -p:EnableCompressionInSingleFile=true -p:DebugType=None -p:DebugSymbols=false -o build/reader
New-Item -ItemType Directory -Force dist/StardewAutoFish/reader
Copy-Item build/reader/sdvmem.exe dist/StardewAutoFish/reader/
.\dist\StardewAutoFish\StardewAutoFish.exe --self-check
```

将双语使用说明放入 `dist/StardewAutoFish` 后压缩该文件夹。保留 `_internal` 与 `reader`，排除本地配置和日志。

Include the instructions and zip the full `dist/StardewAutoFish` folder, including `_internal` and `reader`. Exclude personal settings and logs.
