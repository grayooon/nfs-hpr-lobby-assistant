# NFS Hot Pursuit Remastered 自动匹配助手

[English](README.md) · [V3.0 发布页](https://github.com/grayooon/nfs-hpr-lobby-assistant/releases/tag/V3.0)

这是《极品飞车：热力追踪 重制版》的 Windows 辅助脚本。它通过 OBS 虚拟摄像机和 OpenCV 识别大厅画面，辅助匹配和菜单选车。V3.0 也包含自动油门，不控制转向、不修改游戏内存。请在允许使用自动化的场景下使用。

## 安装并运行 V3.0

需要 Windows、Python 3.10 或更新版本，以及 OBS Studio。

1. 下载并解压 [V3.0 源码 ZIP](https://github.com/grayooon/nfs-hpr-lobby-assistant/archive/refs/tags/V3.0.zip)，获取其中的 `assets/` 文件夹。
2. 单独下载 [`v3.0.py` 发布附件](https://github.com/grayooon/nfs-hpr-lobby-assistant/releases/download/V3.0/v3.0.py)，放在 `assets/` **旁边**，不要放进文件夹里。源码 ZIP 不含 `v3.0.py`，里面自带的脚本是旧版。

   ```text
   nfs-hpr-lobby-assistant-3.0/
   ├── v3.0.py
   └── assets/
       ├── main_page.png
       ├── select_car.png
       └── …（共 16 张 PNG 模板）
   ```

3. 在该目录打开 PowerShell 或命令提示符，安装 OpenCV：

   ```powershell
   python -m pip install opencv-python
   ```

   OpenCV 是 V3.0 唯一直接使用的第三方 Python 依赖。`requirements.txt` 留给旧版脚本；V3.0 不需要 `pydirectinput` 或 `keyboard`。

4. 在 OBS 添加游戏采集源，开启**虚拟摄像机**，然后在同一终端运行：

   ```powershell
   python v3.0.py
   ```

   控制台应显示 `NFS 自动参赛脚本 v3.0`，并报告已加载 16/16 个模板。进入游戏主菜单后，按 `7` 开始。

## 快捷键

| 按键 | 作用 |
| --- | --- |
| `7` | 开始大厅识别和菜单操作 |
| `9` 或 `5` | 进入睡眠模式，启用自动油门 |
| `0` | 暂停自动操作，脚本仍在运行 |
| 终端内按 `Ctrl+C` | 退出脚本 |

脚本启动时处于暂停状态。自动选车期间可用左右方向键接管，再手动确认。正常确认准备后，脚本会等待 40 秒再进入自动油门模式。如果切换到其他应用前要确保脚本不再发送按键，请先退出脚本。

## 配置与排查

- **调整选车：** 编辑 `v3.0.py` 开头的 `CAR_CLICKS`。`POLICE` 是警车，`RACER` 是赛车；数字表示对应车类确认前按右方向键的次数，`0` 代表选第一辆。
- **版本不对或模板缺失：** 查看启动日志是否显示 V3.0，并确认原始 `assets/` 文件夹与脚本在同一级。不要改模板文件名。
- **摄像头已打开但识别不到菜单：** 检查 OBS 虚拟摄像机实际输出的画面是不是游戏场景。如果脚本选错摄像头，检查 `CAMERA_ID`（默认 `0`）。脚本请求 1920 × 1080 的摄像头画面，但这不代表所有 OBS 布局或游戏画面都能匹配模板。

## 开源协议

[MIT](LICENSE)
