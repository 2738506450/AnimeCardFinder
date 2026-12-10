# 动画原画卡提取器 · AnimeCardFinder

用低清参考在本地高清动画正片里找到同一段画面，再从正片导出片段。适合已经备有高清片源、用 Sakugabooru 查镜头和署名的 MAD 作者、混剪作者与拉片创作者。

## 使用方法

1. 选择自己准备的本地正片。填写作品名和原画师名，剧集可在作品名中加上集数。
2. 添加本地参考文件或 Sakugabooru 单帖链接，点击 **匹配全部**。首次扫描会建立索引，同一正片以后可复用。
3. 选中候选，直接拖动 **画面对照** 下方的滑块。参考和正片同步更新，两边各显示时间码。需要时手动调整起止时间。
4. 点击 **导出当前范围**。默认路径为 `D:\原画卡\作品名\原画师\`。如果电脑没有 D 盘，请在窗口里选择导出目录。

输出为高质量 H.264 MP4，保留正片分辨率和帧时间间隔，默认保留第一条音轨。同名输出会加编号。原画署名使用你填写的名称。

## Windows 程序

在 Windows x64 上运行 `AnimeCardFinder-6.exe`。本仓库的构建产物需要另外准备带 `libx264` 的 FFmpeg 7.1 或更新版。把 `ffmpeg.exe` 放在程序旁边，或把它所在的目录加入 `PATH`。也可以用 `IMAGEIO_FFMPEG_EXE` 指定绝对路径。程序启动后的匹配和导出都在本机完成。

## 从源码运行

在仓库根目录打开 PowerShell。使用 Windows x64 的 Python 3.12，并在 Python 安装中勾选 Tcl/Tk。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m anime_card_finder
```

也可以用 `-e '.[local-ffmpeg]'` 安装 imageio-ffmpeg，让源码运行时在找不到外部 FFmpeg 时使用随该依赖安装的 FFmpeg。详细构建命令、测试和 Windows 打包步骤见 [构建说明](docs/BUILD.md)。命令行参数可通过 `python -m anime_card_finder.match --help` 查看。

## 匹配范围与站点访问

- 正片由用户提供，可以是单集或整部电影。每条参考为 0.45 秒至 90 分钟。5 分钟内的拼接参考会尝试逐段定位，更长的参考按连续画面核对。
- 重复镜头会提供候选。暗屏版本有一定容错，明显裁切、重剪或细节缺失仍可能需要手动核对。
- 链接只用于获取用户指定的 Sakugabooru 公开参考。程序优先读取单帖 JSON，相邻站点请求至少间隔 2 秒。同一次运行内会复用已下载的同帖参考，收到限流响应后会等待。超过 2 GB 的在线参考可改为本地文件。

## 反馈与许可

反馈定位问题时，可提供版本、片源的容器和帧率、公开参考帖号，以及预期和实际时码。可以用自行制作的短样片复现。项目使用 AI 辅助开发。

本项目源码采用 [MIT](LICENSE)。FFmpeg、Python、Tcl/Tk、NumPy 和打包工具的许可与来源见 [第三方组件说明](THIRD_PARTY_NOTICES.md)。
