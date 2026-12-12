# 第三方组件

[项目 MIT 许可](LICENSE)适用于本项目自身代码与文档。下表说明构建和运行时使用的第三方组件，附带的许可文本保留其原始版权声明。

| 组件 | v12.1 使用方式 | 许可与资料 |
| --- | --- | --- |
| Python 3.12.10 | 源码运行环境。PyInstaller 将 Python 运行时打入 Windows 程序。 | [随 Python 安装附带的许可](licenses/Python-LICENSE.txt) · [Python 官方许可](https://docs.python.org/3.12/license.html) |
| Tcl/Tk 8.6 | GUI 由 Tkinter 调用 Tcl/Tk，Windows 程序包含其运行时。 | [Tk 许可文本](licenses/Tk-license.terms) · [Tcl 许可文本](licenses/Tcl-license.terms) |
| NumPy 2.2.6 | 图像向量、匹配和数值计算。Windows 程序包含 NumPy。 | BSD-3-Clause。Windows wheel 随附的其他组件声明也在[原始许可文件](licenses/NumPy-LICENSE.txt)中。 [NumPy 许可](https://numpy.org/doc/2.2/license.html) |
| PyInstaller 6.16.0 | 构建工具与可执行程序的启动器。 | GPL-2.0 带打包例外，部分文件采用 Apache-2.0。 [原始许可文件](licenses/PyInstaller-COPYING.txt) · [PyInstaller 许可说明](https://pyinstaller.org/en/v6.16.0/license.html) |
| imageio-ffmpeg 0.6.0 | 可选的源码运行依赖，可提供本地 FFmpeg。本仓库的 Windows 构建脚本会排除它。 | [Python 包许可](licenses/imageio-ffmpeg-LICENSE.txt) · [imageio-ffmpeg 0.6.0 源码](https://github.com/imageio/imageio-ffmpeg/tree/v0.6.0) |
| FFmpeg | 用独立进程解码、预览和编码。本仓库的 Windows 构建产物使用外部安装的 FFmpeg。 | 许可取决于所选构建。 [FFmpeg 官方许可说明](https://ffmpeg.org/legal.html) |

## 之前的 v6 便携包

此前打包的 v6 Windows x64 便携程序使用 `imageio-ffmpeg` 0.6.0 的 wheel 所携带的 **Gyan FFmpeg 7.1 Essentials**。它启用了 GPL 组件和 `libx264`，随附 [GPLv3 文本](licenses/FFmpeg-COPYING.GPLv3.txt) 与从该二进制读取的 [构建配置及版本](licenses/ffmpeg-build.txt)。应用通过命令行启动 FFmpeg。[Gyan 发行记录](https://github.com/GyanD/codexffmpeg/releases/tag/7.1) · [发行记录对应的 FFmpeg 源码提交](https://github.com/FFmpeg/FFmpeg/commit/b08d7969c5)

如果另做内置 FFmpeg 的发行包，应以实际使用的二进制为准整理对应源码、第三方库来源、修改及构建配置，并按其许可提供相应材料。PyInstaller 的打包例外适用于它自己的启动器，FFmpeg 等组件各自适用其许可。 [FFmpeg 许可说明](https://ffmpeg.org/legal.html) · [PyInstaller 许可说明](https://pyinstaller.org/en/v6.16.0/license.html)
