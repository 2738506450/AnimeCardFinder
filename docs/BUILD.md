# 构建和验证

以下命令在仓库根目录的 PowerShell 中运行。测试环境为 Windows x64、Python 3.12.10 和 FFmpeg 7.1 Essentials。应用使用 Tkinter，安装 Python 时需包含 Tcl/Tk。构建使用 PyInstaller 6.16.0。

## 创建环境并运行

```powershell
py -3.12 -m venv .venv
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $python -m pip install -e '.[build]'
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

测试使用程序生成的短视频，以及模拟的站点响应。视频测试需要 FFmpeg 和 `libx264`。GitHub 工作流会执行同一组测试并构建 Windows 程序。

## Windows 打包

```powershell
.\scripts\build.ps1 -Python $python
```

生成目录为 `dist\AnimeCardFinder-6\`。里面有 `AnimeCardFinder-6.exe`、使用说明、项目许可和第三方许可文本。构建脚本排除 `imageio-ffmpeg`。运行构建产物时，程序按以下顺序寻找 FFmpeg。

1. `IMAGEIO_FFMPEG_EXE` 指定的绝对路径。
2. 与 `AnimeCardFinder-6.exe` 同目录的 `ffmpeg.exe`。
3. `PATH` 中的 `ffmpeg`。

从构建输出启动程序，使用自制或本地合法持有的短样片跑通匹配、同步预览和导出。如要分发 Windows 应用，保留构建目录中的说明和许可文件。若另选把第三方 FFmpeg 也放进发行包，按你选用的具体构建核对对应源码、构建配置和许可。 [FFmpeg 许可说明](https://ffmpeg.org/legal.html)
