"""Computer Use 能力插件

让 MaiBot 拥有 Computer Use 能力：
1. 在工作空间内执行 Shell 命令、读写/浏览文件；
2. 控制本机鼠标（点击、移动、拖拽、滚轮）与键盘（输入文本、组合键）；
3. 随时截取屏幕并发送到当前聊天流。

鼠标/键盘/截图依赖 pyautogui（见 requirements.txt）：
- macOS 需要在「系统设置 -> 隐私与安全性」中为终端/Bot 进程
  授予「辅助功能」与「屏幕录制」权限。
"""

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import asyncio
import base64
import subprocess
import time

from maibot_sdk import Command, Field, MaiBotPlugin, PluginConfigBase, Tool
from maibot_sdk.types import ToolParameterInfo, ToolParamType


class PluginSectionConfig(PluginConfigBase):
    """插件基础配置。"""

    __ui_label__ = "基础"
    __ui_icon__ = "settings"
    __ui_order__ = 0

    enabled: bool = Field(default=True, description="是否启用插件")
    config_version: str = Field(default="1.0.0", description="配置版本")


class WorkspaceConfig(PluginConfigBase):
    """工作空间配置。"""

    __ui_label__ = "工作空间"
    __ui_icon__ = "folder"
    __ui_order__ = 1

    root: str = Field(
        default="~/computer_use_workspace",
        description="文件读写与命令执行的根目录",
        json_schema_extra={"label": "工作空间根目录", "placeholder": "~/computer_use_workspace"},
    )
    allow_outside: bool = Field(
        default=False,
        description="是否允许读写工作空间以外的文件（有风险，谨慎开启）",
    )


class CommandConfig(PluginConfigBase):
    """命令执行配置。"""

    __ui_label__ = "命令执行"
    __ui_icon__ = "terminal"
    __ui_order__ = 2

    timeout: int = Field(default=60, description="命令超时时间（秒）", ge=1, le=600)
    max_output_chars: int = Field(default=4000, description="返回给 LLM 的最大输出字符数", ge=200, le=20000)
    deny_patterns: List[str] = Field(
        default_factory=lambda: [
            "sudo",
            "rm -rf /",
            "shutdown",
            "reboot",
            "mkfs",
            "dd if=",
            ":(){",
        ],
        description="禁止执行的命令片段（始终生效）",
    )


class InputControlConfig(PluginConfigBase):
    """鼠标键盘控制配置。"""

    __ui_label__ = "鼠标键盘"
    __ui_icon__ = "mouse-pointer"
    __ui_order__ = 3

    enabled: bool = Field(default=True, description="是否启用鼠标键盘控制")
    move_duration: float = Field(default=0.25, description="鼠标移动动画时长（秒）", ge=0.0, le=3.0)
    type_interval: float = Field(default=0.02, description="逐字输入间隔（秒）", ge=0.0, le=1.0)


class ScreenshotConfig(PluginConfigBase):
    """截图配置。"""

    __ui_label__ = "截图"
    __ui_icon__ = "camera"
    __ui_order__ = 4

    enabled: bool = Field(default=True, description="是否启用截图功能")
    max_width: int = Field(default=1280, description="发送前图片最大宽度（像素，等比缩放）", ge=320, le=3840)
    quality: int = Field(default=85, description="JPEG 压缩质量", ge=30, le=100)


class ComputerUsePluginConfig(PluginConfigBase):
    """Computer Use 插件总配置。"""

    plugin: PluginSectionConfig = Field(default_factory=PluginSectionConfig)
    workspace: WorkspaceConfig = Field(default_factory=WorkspaceConfig)
    command: CommandConfig = Field(default_factory=CommandConfig)
    input: InputControlConfig = Field(default_factory=InputControlConfig)
    screenshot: ScreenshotConfig = Field(default_factory=ScreenshotConfig)


class ComputerUsePlugin(MaiBotPlugin):
    """Computer Use 能力插件"""

    config_model = ComputerUsePluginConfig

    def __init__(self) -> None:
        super().__init__()
        self._pyautogui_checked: bool = False

    async def on_load(self) -> None:
        """插件加载时确保工作空间目录存在。"""
        self._ensure_workspace()
        self.ctx.logger.info("Computer Use 插件已加载，工作空间: %s", self._workspace_root())

    async def on_unload(self) -> None:
        """处理插件卸载。"""

    async def on_config_update(self, scope: str, config_data: dict[str, object], version: str) -> None:
        """处理配置热重载。"""
        del scope, config_data, version
        self._ensure_workspace()

    # ===== 内部工具函数 =====

    def _workspace_root(self) -> Path:
        """返回解析后的工作空间绝对路径。"""
        return Path(self.config.workspace.root).expanduser().resolve()

    def _ensure_workspace(self) -> None:
        """确保工作空间目录存在。"""
        try:
            self._workspace_root().mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.ctx.logger.error("创建工作空间目录失败: %s", exc)

    def _resolve_path(self, path_str: str) -> Tuple[Optional[Path], str]:
        """把用户传入的路径解析到工作空间内。

        Args:
            path_str: 相对工作空间的路径或绝对路径。

        Returns:
            (解析后的路径, 错误信息)。成功时错误信息为空字符串。
        """
        raw = (path_str or "").strip()
        if not raw:
            raw = "."
        root = self._workspace_root()
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = root / path
        try:
            resolved = path.resolve()
        except OSError as exc:
            return None, f"路径解析失败: {exc}"

        if not self.config.workspace.allow_outside:
            # 允许路径本身等于根目录，或者位于根目录之下
            if resolved != root and root not in resolved.parents:
                return None, f"拒绝访问：路径 {resolved} 不在工作空间 {root} 内（可在配置中开启 allow_outside）"
        return resolved, ""

    def _check_dangerous(self, command: str) -> str:
        """检查命令是否命中禁止片段。

        Args:
            command: 待执行的命令字符串。

        Returns:
            错误信息，安全时为空字符串。
        """
        for pattern in self.config.command.deny_patterns:
            if pattern and pattern.lower() in command.lower():
                return f"命令被拒绝：命中禁止片段「{pattern}」"
        return ""

    def _get_pyautogui(self):
        """延迟导入 pyautogui，未安装时抛出带指引的异常。"""
        try:
            import pyautogui  # noqa: PLC0415
        except Exception as exc:  # pragma: no cover - 取决于运行环境
            raise RuntimeError(
                "pyautogui 不可用。请安装插件 requirements.txt 中的依赖，"
                "且 macOS 需在「系统设置 -> 隐私与安全性」中为主进程授予"
                "「辅助功能」和「屏幕录制」权限。"
            ) from exc
        pyautogui.FAILSAFE = True  # 把鼠标甩到屏幕左上角可紧急中止
        pyautogui.PAUSE = 0.05
        return pyautogui

    def _check_input_enabled(self) -> str:
        """检查鼠标键盘控制是否启用。"""
        if not self.config.input.enabled:
            return "鼠标键盘控制已在配置中禁用"
        return ""

    def _check_screenshot_enabled(self) -> str:
        """检查截图功能是否启用。"""
        if not self.config.screenshot.enabled:
            return "截图功能已在配置中禁用"
        return ""

    def _run_shell_sync(self, command: str, cwd: Path, timeout: int) -> Tuple[int, str]:
        """同步执行 shell 命令并收集输出（供 asyncio.to_thread 调用）。"""
        try:
            proc = subprocess.run(
                command,
                shell=True,
                cwd=str(cwd),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
        except subprocess.TimeoutExpired:
            return -1, f"命令执行超时（>{timeout}s）"

    def _capture_screen_sync(self, save_path: Path) -> Tuple[int, int]:
        """同步截屏并保存、缩放、压缩（供 asyncio.to_thread 调用）。"""
        pag = self._get_pyautogui()
        shot = pag.screenshot()
        screen_w, screen_h = shot.size

        max_width = self.config.screenshot.max_width
        if screen_w > max_width:
            new_h = int(screen_h * max_width / screen_w)
            shot = shot.resize((max_width, new_h))

        shot.convert("RGB").save(
            str(save_path), format="JPEG", quality=self.config.screenshot.quality
        )
        return screen_w, screen_h

    def _type_text_sync(self, text: str, interval: float) -> str:
        """同步输入文本。非 ASCII 文本走剪贴板粘贴（pyautogui 不支持 CJK 直接输入）。"""
        pag = self._get_pyautogui()
        if all(ord(ch) < 128 for ch in text):
            pag.typewrite(text, interval=interval)
            return f"已直接键入 {len(text)} 个 ASCII 字符"

        # 非 ASCII（中文等）：写入剪贴板后粘贴
        system = __import__("platform").system()  # noqa: PLC0415
        if system == "Darwin":
            proc = subprocess.run(["pbcopy"], input=text, text=True, capture_output=True, check=False)
            if proc.returncode != 0:
                return "写入剪贴板失败，无法输入非 ASCII 文本"
            time.sleep(0.1)
            pag.hotkey("command", "v")
            return f"已通过剪贴板粘贴 {len(text)} 个字符（含非 ASCII）"
        return "当前平台暂不支持输入非 ASCII 文本，请只发送 ASCII 内容"

    # ===== Tool：命令执行与文件操作 =====

    @Tool(
        "run_command",
        description="在电脑工作空间执行 Shell 命令。用户要求『执行命令』『运行代码』『帮我装/查/处理』『操作电脑』时使用本工具",
        parameters=[
            ToolParameterInfo(name="command", param_type=ToolParamType.STRING, description="要执行的 Shell 命令", required=True),
            ToolParameterInfo(name="timeout", param_type=ToolParamType.INTEGER, description="超时秒数，默认使用配置值", required=False),
        ],
        visibility="visible",
    )
    async def tool_run_command(self, command: str = "", timeout: Optional[int] = None, **kwargs):
        """执行 Shell 命令"""
        del kwargs
        if not self.config.plugin.enabled:
            return {"name": "run_command", "content": "插件已禁用"}
        command = command.strip()
        if not command:
            return {"name": "run_command", "content": "命令不能为空"}

        danger = self._check_dangerous(command)
        if danger:
            return {"name": "run_command", "content": danger}

        run_timeout = timeout if isinstance(timeout, int) and timeout > 0 else self.config.command.timeout
        cwd = self._workspace_root()
        self.ctx.logger.info("执行命令: %s (cwd=%s, timeout=%ss)", command, cwd, run_timeout)

        returncode, output = await asyncio.to_thread(self._run_shell_sync, command, cwd, run_timeout)
        max_chars = self.config.command.max_output_chars
        if len(output) > max_chars:
            output = output[:max_chars] + f"\n...（输出过长，已截断，共 {len(output)} 字符）"
        header = f"$ {command}\n[退出码 {returncode}]"
        return {"name": "run_command", "content": f"{header}\n{output.strip() or '(无输出)'}"}

    @Tool(
        "read_file",
        description="读取电脑工作空间内文件的内容。用户想查看某个文件或代码时使用",
        parameters=[
            ToolParameterInfo(name="path", param_type=ToolParamType.STRING, description="文件路径（相对工作空间或绝对路径）", required=True),
        ],
        visibility="visible",
    )
    async def tool_read_file(self, path: str = "", **kwargs):
        """读取文件"""
        del kwargs
        resolved, err = self._resolve_path(path)
        if err:
            return {"name": "read_file", "content": err}
        if not resolved.is_file():
            return {"name": "read_file", "content": f"文件不存在或不是普通文件: {resolved}"}
        try:
            text = resolved.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return {"name": "read_file", "content": f"读取失败: {exc}"}
        max_chars = self.config.command.max_output_chars
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n...（内容过长已截断，共 {len(text)} 字符）"
        return {"name": "read_file", "content": f"--- {resolved} ---\n{text}"}

    @Tool(
        "write_file",
        description="把文本写入电脑工作空间内的文件（可用来写代码、新建或修改文件）。用户要求写代码、改文件、创建文件时使用",
        parameters=[
            ToolParameterInfo(name="path", param_type=ToolParamType.STRING, description="目标文件路径（相对工作空间或绝对路径）", required=True),
            ToolParameterInfo(name="content", param_type=ToolParamType.STRING, description="要写入的文本内容", required=True),
            ToolParameterInfo(name="append", param_type=ToolParamType.BOOLEAN, description="是否追加而非覆盖，默认覆盖", required=False),
        ],
        visibility="visible",
    )
    async def tool_write_file(self, path: str = "", content: str = "", append: bool = False, **kwargs):
        """写入文件"""
        del kwargs
        resolved, err = self._resolve_path(path)
        if err:
            return {"name": "write_file", "content": err}
        try:
            resolved.parent.mkdir(parents=True, exist_ok=True)
            mode = "a" if append else "w"
            with open(resolved, mode, encoding="utf-8") as f:
                f.write(content)
        except OSError as exc:
            return {"name": "write_file", "content": f"写入失败: {exc}"}
        action = "追加" if append else "写入"
        return {"name": "write_file", "content": f"已{action} {len(content)} 字符到 {resolved}"}

    @Tool(
        "list_dir",
        description="列出电脑工作空间内某个目录的文件和子目录。用户想看有哪些文件时使用",
        parameters=[
            ToolParameterInfo(name="path", param_type=ToolParamType.STRING, description="目录路径，默认工作空间根目录", required=False),
        ],
        visibility="visible",
    )
    async def tool_list_dir(self, path: str = "", **kwargs):
        """列出目录内容"""
        del kwargs
        resolved, err = self._resolve_path(path)
        if err:
            return {"name": "list_dir", "content": err}
        if not resolved.is_dir():
            return {"name": "list_dir", "content": f"目录不存在: {resolved}"}
        try:
            entries = sorted(resolved.iterdir(), key=lambda p: (p.is_file(), p.name))
        except OSError as exc:
            return {"name": "list_dir", "content": f"读取目录失败: {exc}"}
        lines = [f"{'[dir] ' if p.is_dir() else ''}{p.name}" for p in entries[:200]]
        if len(entries) > 200:
            lines.append(f"...（共 {len(entries)} 项，仅显示前 200 项）")
        body = "\n".join(lines) if lines else "(空目录)"
        return {"name": "list_dir", "content": f"{resolved}\n{body}"}

    # ===== Tool：鼠标控制 =====

    @Tool(
        "mouse_click",
        description="控制电脑鼠标点击：单击/双击/右键，可指定屏幕坐标。用户要求『点击』『打开』屏幕上的东西时使用",
        parameters=[
            ToolParameterInfo(name="x", param_type=ToolParamType.INTEGER, description="目标 X 坐标（像素），不填为当前位置", required=False),
            ToolParameterInfo(name="y", param_type=ToolParamType.INTEGER, description="目标 Y 坐标（像素），不填为当前位置", required=False),
            ToolParameterInfo(name="button", param_type=ToolParamType.STRING, description="鼠标键：left/right/middle，默认 left", required=False),
            ToolParameterInfo(name="clicks", param_type=ToolParamType.INTEGER, description="点击次数：1 单击、2 双击，默认 1", required=False),
        ],
        visibility="visible",
    )
    async def tool_mouse_click(self, x: Optional[int] = None, y: Optional[int] = None, button: str = "left", clicks: int = 1, **kwargs):
        """鼠标点击"""
        del kwargs
        if err := self._check_input_enabled():
            return {"name": "mouse_click", "content": err}
        if button not in ("left", "right", "middle"):
            return {"name": "mouse_click", "content": f"不支持的鼠标键: {button}"}
        if clicks not in (1, 2, 3):
            return {"name": "mouse_click", "content": f"不支持的点击次数: {clicks}"}
        try:
            pag = await asyncio.to_thread(self._get_pyautogui)
            if x is not None and y is not None:
                await asyncio.to_thread(pag.moveTo, int(x), int(y), self.config.input.move_duration)
            await asyncio.to_thread(pag.click, button=button, clicks=clicks)
        except Exception as exc:
            return {"name": "mouse_click", "content": f"鼠标点击失败: {exc}"}
        pos_desc = f"({x}, {y})" if x is not None and y is not None else "当前位置"
        return {"name": "mouse_click", "content": f"已在 {pos_desc} 用 {button} 键点击 {clicks} 次"}

    @Tool(
        "mouse_move",
        description="把电脑鼠标移动到屏幕指定坐标。需要定位后点击或给用户演示位置时使用",
        parameters=[
            ToolParameterInfo(name="x", param_type=ToolParamType.INTEGER, description="目标 X 坐标（像素）", required=True),
            ToolParameterInfo(name="y", param_type=ToolParamType.INTEGER, description="目标 Y 坐标（像素）", required=True),
        ],
        visibility="visible",
    )
    async def tool_mouse_move(self, x: int = 0, y: int = 0, **kwargs):
        """鼠标移动"""
        del kwargs
        if err := self._check_input_enabled():
            return {"name": "mouse_move", "content": err}
        try:
            pag = await asyncio.to_thread(self._get_pyautogui)
            await asyncio.to_thread(pag.moveTo, int(x), int(y), self.config.input.move_duration)
            pos = await asyncio.to_thread(pag.position)
        except Exception as exc:
            return {"name": "mouse_move", "content": f"鼠标移动失败: {exc}"}
        return {"name": "mouse_move", "content": f"鼠标已移动到 {pos}"}

    @Tool(
        "mouse_scroll",
        description="滚动电脑鼠标滚轮（向上/向下翻页）。用户要求『往下翻』『滚动页面』时使用",
        parameters=[
            ToolParameterInfo(name="direction", param_type=ToolParamType.STRING, description="滚动方向：up/down，默认 down", required=False),
            ToolParameterInfo(name="amount", param_type=ToolParamType.INTEGER, description="滚动格数，默认 3", required=False),
        ],
        visibility="visible",
    )
    async def tool_mouse_scroll(self, direction: str = "down", amount: int = 3, **kwargs):
        """滚轮滚动"""
        del kwargs
        if err := self._check_input_enabled():
            return {"name": "mouse_scroll", "content": err}
        if direction not in ("up", "down"):
            return {"name": "mouse_scroll", "content": f"不支持的方向: {direction}（只支持 up/down）"}
        if amount <= 0:
            return {"name": "mouse_scroll", "content": "滚动格数必须为正整数"}
        clicks = amount if direction == "up" else -amount
        try:
            pag = await asyncio.to_thread(self._get_pyautogui)
            await asyncio.to_thread(pag.scroll, clicks)
        except Exception as exc:
            return {"name": "mouse_scroll", "content": f"滚动失败: {exc}"}
        return {"name": "mouse_scroll", "content": f"已向{('上' if direction == 'up' else '下')}滚动 {amount} 格"}

    @Tool(
        "mouse_drag",
        description="按住电脑鼠标左键从当前位置拖拽到指定坐标（拖动文件、滑动选择等）。用户要求『拖动』『拖拽』时使用",
        parameters=[
            ToolParameterInfo(name="x", param_type=ToolParamType.INTEGER, description="拖拽目标 X 坐标（像素）", required=True),
            ToolParameterInfo(name="y", param_type=ToolParamType.INTEGER, description="拖拽目标 Y 坐标（像素）", required=True),
        ],
        visibility="visible",
    )
    async def tool_mouse_drag(self, x: int = 0, y: int = 0, **kwargs):
        """鼠标拖拽"""
        del kwargs
        if err := self._check_input_enabled():
            return {"name": "mouse_drag", "content": err}
        try:
            pag = await asyncio.to_thread(self._get_pyautogui)
            duration = max(self.config.input.move_duration, 0.3)
            await asyncio.to_thread(pag.dragTo, int(x), int(y), duration, button="left")
        except Exception as exc:
            return {"name": "mouse_drag", "content": f"拖拽失败: {exc}"}
        return {"name": "mouse_drag", "content": f"已拖拽到 ({x}, {y})"}

    # ===== Tool：键盘控制 =====

    @Tool(
        "keyboard_type",
        description="在电脑当前焦点位置输入一段文本（支持中文）。用户要求『输入』『打字』『帮我搜索/回复』时使用",
        parameters=[
            ToolParameterInfo(name="text", param_type=ToolParamType.STRING, description="要输入的文本", required=True),
        ],
        visibility="visible",
    )
    async def tool_keyboard_type(self, text: str = "", **kwargs):
        """键盘输入文本"""
        del kwargs
        if err := self._check_input_enabled():
            return {"name": "keyboard_type", "content": err}
        if not text:
            return {"name": "keyboard_type", "content": "文本不能为空"}
        try:
            result = await asyncio.to_thread(self._type_text_sync, text, self.config.input.type_interval)
        except Exception as exc:
            return {"name": "keyboard_type", "content": f"输入失败: {exc}"}
        return {"name": "keyboard_type", "content": result}

    @Tool(
        "keyboard_hotkey",
        description="在电脑上按下组合键，如 ctrl+c、command+v、alt+tab、enter、esc。用户要求『复制』『粘贴』『切换窗口』『回车』等快捷键操作时使用",
        parameters=[
            ToolParameterInfo(name="keys", param_type=ToolParamType.STRING, description="组合键，用 + 连接，如 ctrl+c", required=True),
        ],
        visibility="visible",
    )
    async def tool_keyboard_hotkey(self, keys: str = "", **kwargs):
        """按下组合键"""
        del kwargs
        if err := self._check_input_enabled():
            return {"name": "keyboard_hotkey", "content": err}
        key_list = [k.strip().lower() for k in (keys or "").split("+") if k.strip()]
        if not key_list:
            return {"name": "keyboard_hotkey", "content": "组合键不能为空，例如 ctrl+c"}
        try:
            pag = await asyncio.to_thread(self._get_pyautogui)
            await asyncio.to_thread(pag.hotkey, *key_list)
        except Exception as exc:
            return {"name": "keyboard_hotkey", "content": f"组合键失败: {exc}"}
        return {"name": "keyboard_hotkey", "content": f"已按下组合键 {'+'.join(key_list)}"}

    # ===== Tool：截图 =====

    @Tool(
        "take_screenshot",
        description="截取电脑屏幕画面：图片会发送到当前聊天，同时画面内容会回传给你（你能看到屏幕）。只要用户提到『截图』『截个图』『看看我屏幕』『看一下我电脑画面』，就必须使用本工具，绝对不要回答『无法操作你的电脑』。截图后应继续观察画面内容并回复用户，或继续执行后续鼠标键盘操作",
        parameters=[
            ToolParameterInfo(name="note", param_type=ToolParamType.STRING, description="随截图附带的备注文字，可为空", required=False),
        ],
        visibility="visible",
    )
    async def tool_take_screenshot(self, note: str = "", stream_id: str = "", **kwargs):
        """截图并发送到聊天流，同时把画面回传给 LLM"""
        del kwargs
        if err := self._check_screenshot_enabled():
            return {"name": "take_screenshot", "content": err}
        if not stream_id:
            return {"name": "take_screenshot", "content": "缺少 stream_id，无法发送截图"}

        data_dir = Path(self.ctx.paths.data_dir) if getattr(self.ctx, "paths", None) else Path.cwd() / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        save_path = data_dir / f"screenshot_{int(time.time() * 1000)}.jpg"

        try:
            screen_w, screen_h = await asyncio.to_thread(self._capture_screen_sync, save_path)
        except Exception as exc:
            return {"name": "take_screenshot", "content": f"截图失败: {exc}"}

        try:
            with open(save_path, "rb") as f:
                image_b64 = base64.b64encode(f.read()).decode()
        except OSError as exc:
            return {"name": "take_screenshot", "content": f"读取截图文件失败: {exc}"}

        # 手动命令会传 note（如「🖥 当前屏幕截图」）；LLM 调用默认不带文字，直接发图
        caption = (note or "").strip()
        try:
            if caption:
                await self.ctx.send.hybrid(
                    [
                        {"type": "text", "content": caption},
                        {"type": "image", "content": image_b64},
                    ],
                    stream_id,
                )
            else:
                await self.ctx.send.image(image_b64, stream_id)
        except Exception as exc:
            return {"name": "take_screenshot", "content": f"截图已保存到 {save_path}，但发送失败: {exc}"}

        return {
            "name": "take_screenshot",
            "content": (
                f"截图已发送到聊天。屏幕尺寸: {screen_w}x{screen_h}。"
                "画面内容已附在 content_items 中，请查看图片并继续回应用户或执行后续操作。"
            ),
            "screen_size": f"{screen_w}x{screen_h}",
            "content_items": [
                {
                    "content_type": "image",
                    "data": image_b64,
                    "mime_type": "image/jpeg",
                    "name": "screenshot",
                    "description": f"当前屏幕画面（{screen_w}x{screen_h}）",
                }
            ],
        }

    # ===== Tool：屏幕信息 =====

    @Tool(
        "get_screen_info",
        description="获取电脑屏幕分辨率和鼠标当前位置。鼠标操作前用来确定坐标范围时使用",
        parameters=[],
        visibility="visible",
    )
    async def tool_get_screen_info(self, **kwargs):
        """获取屏幕信息"""
        del kwargs
        if err := self._check_input_enabled():
            return {"name": "get_screen_info", "content": err}
        try:
            pag = await asyncio.to_thread(self._get_pyautogui)
            size = await asyncio.to_thread(pag.size)
            pos = await asyncio.to_thread(pag.position)
        except Exception as exc:
            return {"name": "get_screen_info", "content": f"获取屏幕信息失败: {exc}"}
        return {
            "name": "get_screen_info",
            "content": f"屏幕分辨率: {size.width}x{size.height}，鼠标位置: ({pos.x}, {pos.y})",
        }

    # ===== Command：手动快捷入口 =====

    @Command("cu_screenshot", description="立即截图并发送到当前聊天", pattern=r"^/截图$")
    async def cmd_screenshot(self, stream_id: str = "", **kwargs):
        """手动截图命令 — 仅手动触发时附带「当前屏幕截图」文字"""
        del kwargs
        result = await self.tool_take_screenshot(stream_id=stream_id, note="🖥 当前屏幕截图")
        if "截图已发送" not in result.get("content", ""):
            await self.ctx.send.text(f"截图失败：{result.get('content', '未知错误')}", stream_id)
        return True, result.get("content", ""), True

    @Command("cu_status", description="查看 Computer Use 插件状态", pattern=r"^/cu状态$")
    async def cmd_status(self, stream_id: str = "", **kwargs):
        """插件状态命令"""
        del kwargs
        try:
            pag = await asyncio.to_thread(self._get_pyautogui)
            size = await asyncio.to_thread(pag.size)
            gui = "可用"
        except RuntimeError:
            size = None
            gui = "不可用（缺依赖或未授权）"
        size_desc = f"{size.width}x{size.height}" if size else "未知"
        text = (
            "🖥 Computer Use 插件状态\n"
            f"- 插件启用: {'是' if self.config.plugin.enabled else '否'}\n"
            f"- 工作空间: {self._workspace_root()}\n"
            f"- 鼠标键盘控制: {'启用' if self.config.input.enabled else '禁用'}\n"
            f"- 截图: {'启用' if self.config.screenshot.enabled else '禁用'}\n"
            f"- pyautogui: {gui}\n"
            f"- 屏幕分辨率: {size_desc}"
        )
        await self.ctx.send.text(text, stream_id)
        return True, "已发送插件状态", True


def create_plugin() -> ComputerUsePlugin:
    """创建 Computer Use 插件实例。"""
    return ComputerUsePlugin()
