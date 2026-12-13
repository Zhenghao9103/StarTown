# StarTown 开发与测试

[返回首页](../README.md)

| 路径 | 职责 |
| --- | --- |
| `启动星轨小镇.pyw` | Windows 无终端入口 |
| `desktop_console.py` | 悬浮控制台与运行时操作 |
| `desktop-preview/` | C# 窗口、托盘、WebView2 和构建脚本 |
| `startup_console.py`、`console_launcher.py` | 回环服务、启动选择和操作结果 |
| `controller/` | 官方 H3 控制器、部署脚本、隧道和本地缓存 |
| `web/` | 2D、像素、3D 视图与本地资源 |
| `tests/` | 控制器替身、回环测试与浏览器验收 |

## 本地回归

使用 Windows x64 和 Python 3.13。从仓库根目录安装 `requirements.txt` 中的依赖。验收内置版本时请在测试终端中取消旧的 `H3_CONTROLLER_DIR` 覆盖。测试会导入控制器的状态和参数定义，使用临时目录与模拟云端响应。运行时可能短暂弹出测试窗口。

```powershell
python -m pip install -r requirements.txt pytest
python -B -m pytest tests -q
```

浏览器验收另需 Microsoft Edge 和 Playwright。

```powershell
python -m pip install playwright
python -B -m pytest tests/browser_acceptance.py tests/desktop_acceptance.py -q
```

## 依赖与素材

正式窗口和预览窗口共用源码。构建脚本从 NuGet 获取 WebView2 SDK 1.0.4370.26，并把 SDK 的许可与声明复制到对应输出目录。提交源码时不包含这些构建产物。

3D 视图使用 [Three.js r170](../web/vendor/three/LICENSE)。角色精灵表由 [MiniMax](../web/assets/minimax-tako/LICENSE) 提供。各自许可适用于对应文件。演示视频及页面预览见 [media](media/)。
