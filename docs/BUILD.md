# 构建和验证

以下命令在仓库根目录的 PowerShell 中运行。测试环境为 Windows x64、Python 3.12.10 和 FFmpeg 7.1 Essentials。应用使用 Tkinter，安装 Python 时需包含 Tcl/Tk。构建使用 PyInstaller 6.16.0。

## 创建环境并运行

```powershell
py -3.12 -m venv .venv
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $python -m pip install -e '.[build,local-ffmpeg]'
& $python -m tkinter
```

Tkinter 测试会打开示例窗口，关闭后继续。放置带 `libx264` 的 FFmpeg 7.1 或更新版，并设置以下路径。系统 `PATH` 能找到 FFmpeg 时可直接运行。

```powershell
$env:IMAGEIO_FFMPEG_EXE = 'C:\Tools\ffmpeg\bin\ffmpeg.exe'
& $env:IMAGEIO_FFMPEG_EXE -version
& $python -m anime_card_finder
```

本地开发也可用 `& $python -m pip install -e '.[build,local-ffmpeg]'` 安装有 FFmpeg 的可选 wheel。其二进制来源及许可见 [第三方组件说明](../THIRD_PARTY_NOTICES.md)。

## 测试

```powershell
& $python -m unittest discover -s tests -v
```

测试使用程序生成的短视频，以及模拟的站点响应。视频测试需要 FFmpeg 和 `libx264`。还可分别运行 python tests/check_gui.py 与 python tests/check_v8_gui.py 进行隐藏窗口测试。

## Windows 打包

```powershell
.\scripts\build.ps1 -Python $python
```

生成目录为 dist/AnimeCardFinder-12.1。Windows 发行包不包含 FFmpeg，运行时请自行提供支持 libx264 的 FFmpeg 7.1 或更新版本。
