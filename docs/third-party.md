# Windows 版的第三方组件

Afterimage 原创代码、说明和 Skill 按 [GPL-3.0-only](../LICENSE) 提供，版权归 Afterimage 贡献者所有，不提供任何担保。Windows 压缩包根目录附同一提交的源码压缩包，包括[构建脚本](../packaging/windows.py)与测试。运行库保留原有版权及各自的许可。以下链接供核对、下载和重新构建对应版本。

## 运行环境与图形界面

- [CPython 3.15.2](https://www.python.org/ftp/python/3.15.2/Python-3.15.2.tar.xz) 使用 PSF 许可。随附条款见 Windows 包的 `licenses/Python.txt`，依赖版本参见 [CPython 构建清单](https://github.com/python/cpython/blob/v3.15.2/PCbuild/get_externals.bat)。
- PySide6 Essentials、Shiboken6 和 Qt 6.12.1，版权归 The Qt Company 及贡献者所有。使用开源版本，动态加载。可替换兼容的动态库，可为调试修改过的库进行逆向工程。许可正文见 [LGPLv3](../packaging/licenses/LGPL-3.0.txt) 和 [GPLv3](../LICENSE)。见 [PySide / Shiboken 源码](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/pyside-setup-everywhere-src-6.12.1.tar.xz)、[Qt 模块源码](https://download.qt.io/archive/qt/6.12/6.12.1/submodules/)（qtbase、qtsvg、qtimageformats、qttranslations）及 Windows 包 `licenses` 中的 SPDX 清单。
- [PyInstaller 6.22.3](https://github.com/pyinstaller/pyinstaller/tree/v6.22.3) 使用未修改的启动器，参见[启动器例外与许可](../packaging/licenses/PyInstaller.txt)。微软运行时适用[微软再发行条款](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files)。

## 媒体与数值计算

- [PyAV 19.1.0](https://github.com/PyAV-Org/PyAV/tree/v19.1.0) 使用 BSD 三条款，见 `licenses/av`。媒体库来自[该版本指定的构建](https://github.com/PyAV-Org/PyAV/blob/v19.1.0/scripts/ffmpeg-latest.json)。FFmpeg 版权归 FFmpeg 开发者所有。对应 [FFmpeg 9.1 源码](https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz)、[pyav-ffmpeg 9.1-2 构建脚本及补丁](https://github.com/PyAV-Org/pyav-ffmpeg/tree/9.1-2)、[各编解码依赖源码地址和校验值](https://github.com/PyAV-Org/pyav-ffmpeg/blob/9.1-2/scripts/pkg.py)。包含 x264、x265 等动态库，分别适用各自的 GPL、LGPL 或其他上游条款。单独的 ffmpeg、ffprobe 命令行程序由用户安装。
- [NumPy 2.5.5](https://github.com/numpy/numpy/tree/v2.5.5) 使用 BSD 三条款。OpenBLAS 等依赖的许可和归属见 `licenses/numpy`。
- [Pillow 13.0.0](https://github.com/python-pillow/Pillow/tree/13.0.0) 使用 MIT-CMU，图像编解码库的条款见 `licenses/Pillow/LICENSE`。

[附带许可文本](../packaging/licenses/)由 GNU、Apache、SPDX 和 PyInstaller 提供。第三方源码托管在上游，重新分发二进制时须保持相应源码可获取，并按所用版本核对自带依赖与归属。软件包不附带影片或模型权重。[可选角色模型](characters.md)须按各自条款另行获取，尤其注意研究用途限制。
