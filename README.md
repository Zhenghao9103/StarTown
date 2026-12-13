<p align="center">
  <a href="docs/media/startown.mp4"><img src="docs/media/startown.svg" width="100%" alt="StarTown 星轨小镇 · 点击观看 41 秒演示"></a>
</p>

<p align="center">
  <strong>用 Colab 算力，在桌面启动 ComfyUI。</strong>
</p>

<p align="center">
  <a href="docs/media/startown.mp4"><b>▶ 观看演示</b></a> · <a href="#preview">体验</a> · <a href="#start">桌面启动</a> · <a href="#faq">常见问题</a>
</p>

## 一次启动，三种视图

双击 `启动星轨小镇.pyw` 打开 Windows 悬浮窗。在 2D 控制台选好 GPU，切到像素小镇看部署进度，再转动 3D 沙盘找到「打开界面」。切换视图时，任务和日志都会保留，也不会重新申请显卡。

<p align="center">
  <a href="docs/media/startown.mp4"><img src="docs/media/orbit.gif" width="620" alt="拖动旋转 3D 小镇，查看沿轨道排列的部署站点"></a>
</p>

| [![2D 控制台](docs/media/console.jpg)](docs/media/console.jpg) | [![像素小镇](docs/media/pixel.jpg)](docs/media/pixel.jpg) |
| :--- | :--- |
| **2D 控制台** · 并排查看权重进度和日志，适合排查启动问题。 | **像素小镇** · 点击建筑执行操作，沿着站牌看任务走到了哪一步。 |

[**完整演示 · 41 秒**](docs/media/startown.mp4)　演示平台 **Google Colab** · 模型 **MiniMax H3**。视频录自早期版本，展示操作流程。公开版仅提供「官方原版」，以本页截图为准。演示采用模拟进度，片长不代表实际部署耗时。

<a id="preview"></a>

## 先逛小镇

只想试试三种视图？在项目根目录打开终端，用 Python 运行下面的命令，无需登录 Google 账号。

```powershell
python -m http.server 8765 --bind 127.0.0.1 --directory web
```

打开 [本机预览](http://127.0.0.1:8765/?mock=1)，确认页面显示 **Demo**，点击「先L4后A100」，再用右上角的开关切换视图。预览使用模拟状态，不申请 GPU。按 `Ctrl+C` 停止预览。

<a id="start"></a>

## 启动桌面控制台

**已内置 H3 控制器，公开版只提供「官方原版」。** 你可以先打开窗口看界面。要申请 GPU，还需安装 [agy-colab-train](https://gitlab.com/jorgescanlon7/agy-colab-train)，配置自己的 Google 授权并准备三份基础工作流 JSON。

[**查看插件安装、工作流清单与授权步骤 →**](docs/setup.md)

**首次构建**　Windows x64、Python 3.13（含 Tkinter）、.NET Framework 4.x 和 WebView2 Runtime。在项目根目录打开 PowerShell 执行以下命令。构建脚本会从 NuGet 下载固定版本的 WebView2 SDK 并校验 SHA-256。

```powershell
python -m pip install -r requirements.txt
python desktop-preview/build.py --live
pythonw .\启动星轨小镇.pyw
```

**日常使用**　双击 [启动星轨小镇.pyw](启动星轨小镇.pyw) 打开悬浮控制台。首次默认 2D，打开窗口只读取本机状态。把窗口最小化到托盘，就能腾出桌面空间给 ComfyUI。

| 操作 | 在小镇里做什么 |
| :--- | :--- |
| 选择算力 | 选「先L4后A100」自动尝试，也可单独选择 L4 或标准内存 A100。 |
| 等待部署 | 查看资格、申请、环境安装和权重下载进度。等待 GPU 时可点「停止等待」。 |
| 打开界面 | 就绪后点击「打开界面」，进入浏览器里的 ComfyUI。连接中断时可尝试「重连隧道」。 |
| 带走作品 | 完成 Drive 授权后，点击「传成品到Drive」，在日志中确认同步结果。 |
| 结束使用 | 确认作品已保存，点击「释放 GPU」，核对运行时后确认。 |

> [!WARNING]
> **关闭窗口不会释放 GPU。** 真实运行可能消耗 Colab 计算单元。停止等待、关闭页面和释放已分配的 GPU 是不同操作。

<a id="faq"></a>

## 常见问题

<details>
<summary><b>没有 Colab 账号，能体验悬浮窗吗？</b></summary>

可以。在 Windows 上运行下列命令，启动带有模拟数据的独立预览窗口。

```powershell
python desktop-preview/build.py
.\desktop-preview\bin\TownPreview.exe
```

</details>

<details>
<summary><b>双击后提示找不到文件怎么办？</b></summary>

如果缺少 `Town.exe`，请在根目录重新运行 `python desktop-preview/build.py --live`。如果找不到内置控制器，请检查是否完整解压，以及 `H3_CONTROLLER_DIR` 是否还指向旧安装。用 `python desktop_console.py` 可以在终端查看错误。

</details>

<details>
<summary><b>如何只用浏览器，或者在低性能电脑上运行？</b></summary>

完成[首次配置](docs/setup.md)后，双击 [launch-3d.cmd](launch-3d.cmd) 打开浏览器控制台。使用期间保持终端开启。3D 视图需要 WebGL，渲染吃力时可切回 2D 或像素视图。

</details>

---

[开发与测试](docs/development.md)　·　[Three.js 许可](web/vendor/three/LICENSE)　·　[MiniMax Tako 素材许可](web/assets/minimax-tako/LICENSE)
