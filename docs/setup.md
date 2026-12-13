# 配置 MiniMax H3 官方原版

[返回 StarTown](../README.md) · [外部插件](https://gitlab.com/jorgescanlon7/agy-colab-train)

## 1. 安装外部工具

Windows x64 下准备 Python 3.13（含 Tkinter）、Git、Node.js、Google Cloud CLI、Windows OpenSSH 客户端、WebView2 Runtime 和 .NET Framework 4.x。确认 PowerShell 能找到 `python`、`node.exe`、`gcloud.cmd`、`ssh.exe` 和 `ssh-keygen.exe`。

StarTown 通过标准输入输出调用插件，不需要安装 Antigravity。下面的版本已经在本地验证过 MCP 握手和工具参数。请在自己的工具目录执行，插件保留在 StarTown 仓库之外。

```powershell
git clone https://gitlab.com/jorgescanlon7/agy-colab-train.git
git -C agy-colab-train checkout --detach f372023daebba75b091ebee6dbe98b9487916022
```

## 2. 准备工作流

从你有权使用、与 MiniMax H3 官方 FL2VA 权重兼容的 ComfyUI 工作流中导出普通画布 JSON。将以下文件放进同一目录，保留文件名。API 请求格式的 JSON 不能替代画布文件。仓库不包含第三方工作流。

| 文件 | 内容 |
| --- | --- |
| `H3_T2V.json` | 文生视频，必需 |
| `H3_I2V.json` | 图生视频，必需 |
| `H3_FLF2V.json` | 首尾帧生视频，必需 |
| `H3_R2V_3_Characters.json` | 可选，已有此工作流时可放入 |

开始前检查提示词和本地路径。控制器会把这些文件传到你的 Colab 运行时。五份模型文件由远端脚本按[固定清单](../controller/scripts/remote_stage_weights.py)获取并校验。

## 3. 指定用户配置

在 PowerShell 中修改下面三个示例值。项目需具备 Colab API 权限。路径请用绝对路径，插件目录下应有 `tools/colab-mcp-server.mjs`。

```powershell
$settings = @{
    COLAB_PROJECT = 'your-google-cloud-project'
    STARTOWN_PLUGIN_DIR = 'D:\Tools\agy-colab-train'
    STARTOWN_WORKFLOWS = 'D:\Workflows\H3'
}
foreach ($entry in $settings.GetEnumerator()) {
    [Environment]::SetEnvironmentVariable($entry.Key, $entry.Value, 'User')
    Set-Item -Path "Env:$($entry.Key)" -Value $entry.Value
}
```

如果工具没有加入 PATH，可用同一方式设置 `GCLOUD_CMD` 和 `STARTOWN_NODE`，分别指向 gcloud.cmd 与 node.exe。

## 4. 授权与检查

准备自己的 Google OAuth 桌面客户端文件。若尚未配置包含 Colab 权限的应用默认凭据，在 PowerShell 执行下列命令。重新登录会更新当前 gcloud 配置的 ADC，请先确认账号。不要把 OAuth 文件或授权目录放进仓库。

```powershell
gcloud.cmd auth application-default login --client-id-file 'D:\Private\client.json' --scopes 'https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/colaboratory'
gcloud.cmd auth application-default set-quota-project $env:COLAB_PROJECT
```

回到 StarTown 根目录。以下命令检查本地配置、工作流和插件协议，不申请 GPU。

```powershell
python -m pip install -r requirements.txt
python -B -c "import sys; sys.path.insert(0,'controller'); import h3_comfyui_ctl as c; c.preflight_local(); c.workflow_payload(); c.check_plugin_protocol(); print('OK')"
```

再按[桌面启动](../README.md#start)构建窗口。要查询真实账号的 GPU 资格，可在窗口点「刷新状态」。通过本机预检不代表云端一定有空闲 GPU。

## 5. 可选的 Drive 上传

只有上传成品才需要单独授权。在同一项目及账号下，从仓库根目录执行以下操作。子进程使用独立的授权目录，不覆盖 Colab 凭据。

```powershell
$drive = python -B -c "import sys; sys.path.insert(0,'controller'); import h3_comfyui_ctl as c; print(c.DRIVE_AUTH_DIR)"
$previous = $env:CLOUDSDK_CONFIG
try {
    $env:CLOUDSDK_CONFIG = $drive
    gcloud.cmd auth application-default login --scopes 'https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/drive.file'
    gcloud.cmd auth application-default set-quota-project $env:COLAB_PROJECT
} finally {
    $env:CLOUDSDK_CONFIG = $previous
}
```

## 旧安装与运行状态

- 如已设置 `H3_CONTROLLER_DIR`，入口仍优先使用指定目录。旧版已有任务时继续用旧入口管理并释放。确认没有活动任务或未决申请后，再移除此变量，重新打开窗口使用内置控制器。
- 内置控制器的锁、活动记录和进度保存在 `%LOCALAPPDATA%\StarTown\profiles` 下，按项目和凭据隔离。升级时保留此目录。任务未结束前不要切换账号、重新授权、切换项目或删除记录，否则新配置可能看不到原会话。
- 关闭窗口不会释放 GPU。用完请确认 Drive 同步或本地保存完成，再释放。
