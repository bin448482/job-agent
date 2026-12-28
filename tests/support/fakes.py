"""用内存快照驱动 BOSS 动作，记录调用并注入读取结果或异常。"""

from actions.device.interface import DeviceKey, ForegroundApp, ScreenSize


class SnapshotDevice:
    """共享设备读取与页面推进；子类保留各测试原有的调用记录格式。"""

    def __init__(self, trace, snapshots, *, device_alias, screenshot=b"PNG",
                 advance_on_dump=False):
        """保存 XML 或 (package, activity, XML) 序列，不建立设备连接。"""
        self.trace, self.snapshots = trace, snapshots
        self.device_alias = device_alias
        self.index = self.dump_count = self.tap_count = 0
        self.calls, self.parents = [], []
        self.activity = ".MainActivity"
        self.foregrounds = self.dump_snapshots = None
        self.dump_error_at = self.dump_error = self.screenshot_error = None
        self.screen_size = ScreenSize(1080, 2400)
        self.screenshot_bytes = screenshot
        self.advance_on_tap = True
        self.advance_on_back = self.advance_on_swipe = self.advance_on_dump = advance_on_dump
        self.on_back = None
        self.swipes: list[tuple[int, int, int, int, int]] = []
        self.commands: list[tuple[str, tuple[str, ...]]] = []
        self.ime_shown: bool | None = None
        self.ime_shown_reply: str | None = None
        self.ime_shown_on_restore: bool | None = None
        self.ime_dismissals = 0
        self.on_ime_dismiss = None
        self.previous_ime = "com.example.flyime/.ImeService"

    def _record(self, name, *args, timeout_s, parent_operation_id):
        """记录按实际发生顺序排列的原语及其父操作。"""
        self.calls.append((name, *args, parent_operation_id))

    def _advance(self):
        """动作后进入下一快照，末帧保持不变。"""
        self.index = min(self.index + 1, len(self.snapshots) - 1)

    def _xml(self):
        """返回当前快照 XML，兼容带前台信息的导航快照。"""
        current = self.snapshots[min(self.index, len(self.snapshots) - 1)]
        return current[2] if isinstance(current, tuple) else current

    def get_foreground_app(self, *, timeout_s, parent_operation_id=None):
        """按当前快照或注入的前台序列返回包名和 Activity。"""
        self._record("foreground", timeout_s=timeout_s, parent_operation_id=parent_operation_id)
        if self.foregrounds is not None:
            return ForegroundApp(*self.foregrounds[min(self.index, len(self.foregrounds) - 1)])
        current = self.snapshots[min(self.index, len(self.snapshots) - 1)]
        if isinstance(current, tuple):
            return ForegroundApp(*current[:2])
        return ForegroundApp("com.hpbr.bosszhipin", self.activity)

    def dump_ui(self, *, timeout_s, parent_operation_id=None):
        """读取当前 XML；支持按读取次数注入快照、一次读取异常或读后推进。"""
        self._record("dump_ui", timeout_s=timeout_s, parent_operation_id=parent_operation_id)
        self.dump_count += 1
        if self.dump_count == self.dump_error_at and self.dump_error is not None:
            raise self.dump_error
        if self.dump_snapshots is not None:
            xml = self.dump_snapshots[min(self.dump_count - 1, len(self.dump_snapshots) - 1)]
        else:
            xml = self._xml()
        if self.advance_on_dump:
            self._advance()
        return xml

    def get_screen_size(self, *, timeout_s, parent_operation_id=None):
        """返回可注入的合成屏幕尺寸并记录读取。"""
        self._record("screen_size", timeout_s=timeout_s, parent_operation_id=parent_operation_id)
        return self.screen_size

    def screenshot(self, *, timeout_s=5.0, parent_operation_id=None):
        """返回注入的图片字节或截图异常。"""
        self._record("screenshot", timeout_s=timeout_s, parent_operation_id=parent_operation_id)
        if self.screenshot_error is not None:
            raise self.screenshot_error
        return self.screenshot_bytes

    def tap(self, x, y, *, timeout_s=5.0, parent_operation_id=None):
        """记录点击；按开关和吞掉的点击次数推进页面。"""
        self._record("tap", x, y, timeout_s=timeout_s, parent_operation_id=parent_operation_id)
        self.tap_count += 1
        if self.advance_on_tap and self.tap_count > getattr(self, "swallow_first_tap", 0):
            self._advance()

    def long_press(self, x, y, duration_ms, *, timeout_s, parent_operation_id=None):
        """记录长按并推进到菜单快照。"""
        self._record("long_press", x, y, duration_ms, timeout_s=timeout_s,
                     parent_operation_id=parent_operation_id)
        self._advance()

    def swipe(self, x1, y1, x2, y2, duration_ms, *, timeout_s=5.0, parent_operation_id=None):
        """记录手势起止坐标与时长；仅在原用例要求滚动推进时切换快照。"""
        self._record("swipe", x1, y1, x2, y2, duration_ms, timeout_s=timeout_s,
                     parent_operation_id=parent_operation_id)
        self.swipes.append((x1, y1, x2, y2, duration_ms))
        if self.advance_on_swipe:
            self._advance()

    def press_key(self, key, *, timeout_s, parent_operation_id=None):
        """记录按键；BACK 使用注入回调或既有推进策略。"""
        self._record("press_key", key, timeout_s=timeout_s, parent_operation_id=parent_operation_id)
        if key == DeviceKey.BACK:
            if self.on_back is not None:
                self.on_back()
            elif self.advance_on_back:
                self._advance()

    def launch_app(self, package, *, timeout_s, parent_operation_id=None):
        """记录应用启动并切换到启动后的合成快照。"""
        self._record("launch_app", package, timeout_s=timeout_s, parent_operation_id=parent_operation_id)
        self._advance()

    def _run_device_command(
        self, operation, args, *, timeout_s, started_at=None,
        parent_operation_id=None, minimum_runtime_s=0.0, output="text",
        may_have_side_effects=False,
    ):
        """响应输入法状态读取/恢复/收起的最小合成命令，不执行外部进程。"""
        self.commands.append((operation, tuple(args)))
        if operation == "read_input_method_shown":
            if self.ime_shown_reply is not None:
                return self.ime_shown_reply
            if self.ime_shown is None:
                return "InputMethodManagerService dump without shown field"
            return f"  mInputShown={'true' if self.ime_shown else 'false'}"
        if operation == "verify_input_method_restore":
            return self.previous_ime
        if operation == "restore_input_method":
            if list(args[:3]) == ["shell", "ime", "set"] and self.ime_shown_on_restore is not None:
                self.ime_shown = self.ime_shown_on_restore
            return ""
        if operation == "disable_temporary_input_method":
            return ""
        if operation == "dismiss_input_method":
            self.ime_dismissals += 1
            if list(args[-1:]) == ["BACK"]:
                self.ime_shown = False
                if self.on_ime_dismiss is not None:
                    self.on_ime_dismiss()
            return ""
        raise AssertionError(f"unexpected device command {operation}")
