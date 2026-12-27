# 构建和验证 Windows x64 版

使用 Windows 11 x64、标准 CPython 3.15.2 x64（含 LICENSE.txt）、可从 PATH 运行的 FFmpeg、FFprobe 和 Git。构建目录独立于日常开发环境。请在干净的本地 Git 提交中运行。只有源码压缩包时，可解压后在新目录初始化 Git 并提交同一份源码，生成的提交编号会不同。

在项目根目录用 PowerShell 依次执行，任一步失败先检查输出。

```powershell
python -m venv build\packenv
$py = '.\build\packenv\Scripts\python.exe'
& $py -m pip install -r requirements.txt pyinstaller==6.22.3 pyinstaller-hooks-contrib==2026.11
& $py -m unittest discover -q
& $py packaging\release.py
```

生成目录为 `dist/Afterimage-版本-提交前八位/`。同名目录已存在时停止，保留以前的成品。脚本不打标签、不操作远端。源码包取自当前提交的指定目录，Windows 版还附带源码、Skill、使用说明、`prompts` 下的独立提示词示例和组件许可。单独的 Skill 压缩包适合只想复制指引的用户。桌面与命令行共享 `_internal`，移动时请保留整个文件夹。

脚本校验压缩包、内部文档链接和版本，在新的临时目录解压 Windows 包。用隔离的资料库、合成视频和模拟服务，运行桌面、后台队列、命令行和分镜导出，检查跨进度字幕。它不会启动真实模型。可单独复验：

```powershell
& $py packaging\smoke.py 'D:\Test\Afterimage'
Get-FileHash .\Afterimage-1.0.0-windows-x64.zip -Algorithm SHA256
```

第二条命令从下载目录运行，与同版 SHA256SUMS.txt 的对应行核对。摘要用于核对文件完整性，不能替代发布者签名。更多测试和选装 OpenCV 的范围见[验证说明](verification.md)。

## 发布前检查

1. 核对待公开分支的历史、提交者信息和文件清单。不要上传整个工作目录。日常资料库、私人实测、个人配置、虚拟环境及模型均不属于源码。
2. 在另一份解压目录核对首次使用、模型未接入的提示、Agent 指引和含空格的中文路径。最好再用无开发环境的干净 Windows 设备检查。代码签名需由发布者提供可信证书。
3. 检查 [第三方组件](third-party.md)的版本、许可、源码与构建脚本链接。每次更换轮子或运行库后重新核对。保留对应源码的下载渠道。
4. 选择与验证提交一致的标签，如 `v1.0.0`。GitHub Release 附 Windows、对应源码、Skill 和 SHA256SUMS.txt，清楚说明外部依赖、签名情况和已知局限。GitHub 自动生成的 Source code 不含可执行程序。
