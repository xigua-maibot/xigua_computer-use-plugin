# Computer Use 能力插件

让 MaiBot 拥有 Computer Use（电脑操控）能力。

## 功能

### 工作空间操作（供 LLM 调用的 Tool）
- `run_command`：在工作空间目录执行 Shell 命令（带超时和危险命令拦截）
- `read_file` / `write_file` / `list_dir`：读取、写入、浏览工作空间内文件（写代码、改文件）

### 鼠标键盘控制（供 LLM 调用的 Tool）
- `mouse_click`：单击/双击/右键，可指定坐标
- `mouse_move` / `mouse_drag`：移动与拖拽
- `mouse_scroll`：滚轮上下滚动
- `keyboard_type`：输入文本（中文通过剪贴板粘贴实现）
- `keyboard_hotkey`：组合键，如 `ctrl+c`、`command+v`、`alt+tab`
- `get_screen_info`：屏幕分辨率与鼠标位置

### 截图
- `take_screenshot`（Tool）：截屏并发送到当前聊天流，可附备注
- `/截图`（Command）：手动快捷截图
- `/cu状态`（Command）：查看插件状态

## 安装

1. 把本目录放入 MaiBot 的 `plugins/` 下（或作为独立仓库克隆进去）
2. 依赖已声明在 `_manifest.json` 的 `dependencies`（`type: "python_package"`），
   Host 的依赖流水线会在启动时自动补装缺失的包；也可手动安装：
   `uv pip install -r plugins/xigua_computer-use-plugin/requirements.txt`
3. 重启 MaiBot

## 权限说明（重要）

- **macOS**：需在「系统设置 → 隐私与安全性」中，为运行 MaiBot 的终端/进程授予
  - 「辅助功能」（Accessibility）→ 鼠标键盘控制
  - 「屏幕录制」（Screen Recording）→ 截图
- **Linux**：需要 X11 图形会话（Wayland 下部分功能不可用）
- **Windows**：一般可直接使用

## 安全机制

- 文件读写默认锁定在配置的工作空间根目录内（`allow_outside` 开启后可越界，谨慎）
- 命令执行有超时限制，且内置危险命令拦截（`sudo`、`rm -rf /`、`shutdown` 等，
  可在配置 `deny_patterns` 中增删）
- 鼠标键盘控制和截图功能可在配置中分别禁用
- pyautogui 的 FAILSAFE 保持开启：把鼠标甩到屏幕左上角可紧急中止自动化操作

## 配置

插件加载后会在 `config.toml` 中生成默认配置，主要项：

| 配置 | 说明 |
|------|------|
| `workspace.root` | 工作空间根目录，默认 `~/computer_use_workspace` |
| `command.timeout` | 命令超时秒数，默认 60 |
| `command.deny_patterns` | 禁止执行的命令片段列表 |
| `input.enabled` | 是否启用鼠标键盘控制 |
| `input.move_duration` | 鼠标移动动画时长 |
| `screenshot.enabled` | 是否启用截图 |
| `screenshot.max_width` | 发送前图片最大宽度（等比缩放） |
