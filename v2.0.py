# -*- coding: utf-8 -*-
"""
NFS 自动参赛脚本 v2.0fix —— 事件驱动重构修复版

相对 v1.7 的架构变更：
  1. 输入层：Win32 WH_KEYBOARD_LL 低级键盘钩子取代 keyboard 库轮询
     -> 刹车松油门延迟从 ~80-130ms 降到 ~1-2ms，且不会漏检短促点刹
     -> 钩子线程 GetMessageW 阻塞，空闲 CPU 占用为 0
  2. 自注入按键通过 LLKHF_INJECTED / dwExtraInfo 魔数过滤，杜绝自激与误判介入
  3. 油门状态机改为「期望状态 vs 系统真实状态」收敛模型 + GetAsyncKeyState 看门狗
  4. 视觉层：每帧只做一次灰度转换；恢复 v1.7 的全分辨率匹配判定语义
  5. 所有等待循环改为 Event.wait()，取消一切轮询

v2.0fix 视觉修复：
  1. 保持使用 OBS 虚拟摄像机（OpenCV + DirectShow），没有改为屏幕截图。
  2. 移除后台线程对 DirectShow 流的竞争性 grab，按需同步读取最新帧。
  3. 移除可能产生假阴性的 0.5 倍强制粗筛；模板最终判定与 v1.7 一致。
  4. 增加摄像头打开、首帧和连续读帧失败日志，便于区分取帧与识别问题。

依赖: opencv-python, numpy, pydirectinput
注意: 若游戏以管理员权限运行，本脚本也必须以管理员权限运行，否则钩子收不到按键、
      SendInput 也注入不进游戏。
"""

import ctypes
import os
import sys
import time
import random
import threading
import collections
from ctypes import wintypes
from datetime import datetime

import cv2
import numpy as np
import pydirectinput

# ================= 基础配置 =================
CAMERA_ID = 0
MATCH_THRESHOLD = 0.70          # 与 v1.7 相同的全分辨率判定阈值

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ASSET_DIR = os.path.join(SCRIPT_DIR, "assets")

INTERVAL_NORMAL = 1.0           # ACTIVE 模式扫描间隔
INTERVAL_SLEEP = 5.0            # SLEEP 模式扫描间隔
INTERVAL_RAPID = 0.3
INTERVAL_CONFIRM = 0.5

CAMERA_REOPEN_INTERVAL = 2.0    # 读帧失败后的摄像头重连间隔
CAMERA_ERROR_LOG_INTERVAL = 5.0 # 摄像头错误日志限频
THROTTLE_RELEASE_DELAY = 2.5
THROTTLE_RELEASE_TAP_DURATION = 0.05
WATCHDOG_INTERVAL = 0.5         # 油门状态看门狗周期

# 若你的键盘使用了 AutoHotkey 等软件改键，改键后的按键属于「注入事件」，
# 需要把这一项设为 False 才能被识别（代价是脚本可能看到自己发出的按键）。
IGNORE_INJECTED = True

pydirectinput.PAUSE = 0

# ================= 车辆选择自定义配置 =================
CAR_SELECTION_CONFIG = {
    "POLICE": {"a": 4, "b": 9, "c": 10, "d": 2, "e": 4},
    "RACER": {"a": 2, "b": 5, "c": 15, "d": 6, "e": 1}
}
# ====================================================
# ==a-9-police -benz

class Logger:
    @staticmethod
    def log(msg):
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")


# ============================================================================
#  Win32 底层：低级键盘钩子 + SendInput
# ============================================================================

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    winmm = ctypes.WinDLL("winmm")
except OSError:
    winmm = None

ULONG_PTR = wintypes.WPARAM

WH_KEYBOARD_LL = 13
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
LLKHF_INJECTED = 0x10

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

# 用于标记「这是本脚本自己发出的按键」，钩子里据此忽略，避免自激
MAGIC_EXTRA = 0x4E465342   # 'NFSB'

VK_A = 0x41
SC_A = 0x1E                # 'A' 的 set-1 扫描码


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD),
                ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD),
                ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]


HOOKPROC = ctypes.WINFUNCTYPE(wintypes.LPARAM, ctypes.c_int,
                              wintypes.WPARAM, wintypes.LPARAM)

user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC,
                                     wintypes.HINSTANCE, wintypes.DWORD)
user32.CallNextHookEx.restype = wintypes.LPARAM
user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int,
                                  wintypes.WPARAM, wintypes.LPARAM)
user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),
                               wintypes.HWND, wintypes.UINT, wintypes.UINT)
user32.SendInput.restype = wintypes.UINT
user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)

# 关键：必须声明返回/参数类型为指针宽度，否则 64 位 Python 下
# GetModuleHandleW / GetCurrentThread 返回的句柄会被 ctypes 默认的
# c_int(32位) 截断，导致 SetWindowsHookExW 收到非法句柄 -> WinError 126
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
kernel32.GetCurrentThread.restype = wintypes.HANDLE
kernel32.GetCurrentThread.argtypes = ()
kernel32.SetThreadPriority.restype = wintypes.BOOL
kernel32.SetThreadPriority.argtypes = (wintypes.HANDLE, ctypes.c_int)


def _make_key_input(scan, keyup, extended=False):
    flags = KEYEVENTF_SCANCODE
    if keyup:
        flags |= KEYEVENTF_KEYUP
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    return INPUT(type=INPUT_KEYBOARD,
                 u=_INPUT_UNION(ki=KEYBDINPUT(wVk=0, wScan=scan, dwFlags=flags,
                                              time=0, dwExtraInfo=MAGIC_EXTRA)))


# 热路径上复用同一个结构体，避免每次抬/踩油门都分配内存
_A_DOWN = _make_key_input(SC_A, False)
_A_UP = _make_key_input(SC_A, True)
_INPUT_SIZE = ctypes.sizeof(INPUT)


def send_throttle(down):
    """油门专用注入通道：单次 SendInput，耗时约 50 微秒"""
    p = _A_DOWN if down else _A_UP
    user32.SendInput(1, ctypes.byref(p), _INPUT_SIZE)


# ============================================================================
#  输入引擎：事件驱动的油门 / 刹车 / 热键
# ============================================================================

class InputEngine:
    BRAKE_VKS = frozenset({0x5A, 0x20})          # Z / SPACE
    ARROW_VKS = frozenset({0x25, 0x27})          # LEFT / RIGHT
    HOTKEYS = {0x37: '7', 0x67: '7',             # 主键盘 7 / 小键盘 7
               0x39: '9', 0x69: '9',
               0x35: '5', 0x65: '5',
               0x30: '0', 0x60: '0'}

    def __init__(self, on_hotkey=None, on_arrow=None, on_confirm=None):
        self._on_hotkey = on_hotkey or (lambda k: None)
        self._on_arrow = on_arrow or (lambda: None)
        self._on_confirm = on_confirm or (lambda: None)

        self.enabled = False          # 自动油门总开关
        self._brake = set()           # 当前物理按下的刹车键
        self._a_down = False          # 对系统层 A 键状态的信念
        self._physical_a_down = False
        self._release_timer = None
        self._hot_down = set()        # 热键按下沿去重
        self._lock = threading.Lock()

        self._proc_ref = HOOKPROC(self._hook_proc)   # 必须持有引用，防 GC
        self._handle = None
        self._ready = threading.Event()

        threading.Thread(target=self._hook_thread, daemon=True).start()
        if not self._ready.wait(3.0):
            raise RuntimeError("键盘钩子安装失败（尝试以管理员身份运行）")
        threading.Thread(target=self._watchdog, daemon=True).start()

    # ---------- 钩子线程 ----------

    def _hook_thread(self):
        # 提高优先级：保证 OpenCV 跑模板匹配时刹车响应不产生抖动
        kernel32.SetThreadPriority(kernel32.GetCurrentThread(), 2)  # HIGHEST

        hmod = kernel32.GetModuleHandleW(None)
        self._handle = user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, self._proc_ref, hmod, 0)
        if not self._handle:
            # 低级钩子（WH_KEYBOARD_LL）允许 hMod 为 NULL，作为回退再试一次
            self._handle = user32.SetWindowsHookExW(
                WH_KEYBOARD_LL, self._proc_ref, None, 0)
        if not self._handle:
            Logger.log("[致命] SetWindowsHookExW 失败: "
                       f"{ctypes.WinError(ctypes.get_last_error())}")
            return
        self._ready.set()

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _hook_proc(self, nCode, wParam, lParam):
        # 这个函数运行在系统输入路径上，必须极快返回（我们这里是微秒级）
        if nCode == 0:
            try:
                kb = ctypes.cast(lParam,
                                 ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                injected = (kb.flags & LLKHF_INJECTED) if IGNORE_INJECTED else 0
                if not injected and kb.dwExtraInfo != MAGIC_EXTRA:
                    self._on_physical(
                        kb.vkCode, wParam in (WM_KEYDOWN, WM_SYSKEYDOWN))
            except Exception:
                pass
        return user32.CallNextHookEx(None, nCode, wParam, lParam)

    def _on_physical(self, vk, down):
        if vk == 0x20 and down:
            self._on_confirm()            # 玩家确认选车；仍继续执行原有 SPACE 刹车逻辑
        if vk in self.BRAKE_VKS:
            with self._lock:
                if down:
                    self._brake.add(vk)
                else:
                    self._brake.discard(vk)
                self._apply_locked()
            return

        if vk == VK_A:
            with self._lock:
                self._physical_a_down = down
                self._a_down = False
            return

        if vk in self.ARROW_VKS:
            if down:
                self._on_arrow()
            return

        name = self.HOTKEYS.get(vk)
        if name is not None:
            if down:
                if vk not in self._hot_down:
                    self._hot_down.add(vk)
                    self._on_hotkey(name)   # 只处理按下沿
            else:
                self._hot_down.discard(vk)

    # ---------- 状态收敛 ----------

    def _apply_locked(self):
        want = self.enabled and not self._brake and not self._physical_a_down
        if want != self._a_down:
            send_throttle(want)
            self._a_down = want

    def set_enabled(self, value, *, recover_release=True):
        with self._lock:
            if (value or not recover_release) and self._release_timer is not None:
                self._release_timer.cancel()
                self._release_timer = None
            if self.enabled == value:
                if not recover_release:
                    self._apply_locked()
                return
            self.enabled = value
            self._apply_locked()
            if not value and recover_release:
                self._release_timer = threading.Timer(
                    THROTTLE_RELEASE_DELAY, self._tap_to_release_throttle)
                self._release_timer.daemon = True
                self._release_timer.start()
        Logger.log(f"[系统] 自动油门引擎: {'启动' if value else '停止'}")

    def _tap_to_release_throttle(self):
        timer = threading.current_thread()
        with self._lock:
            if self._release_timer is not timer:
                return
            if self._physical_a_down:
                self._release_timer = None
                return
            send_throttle(True)
            self._a_down = True
        try:
            time.sleep(THROTTLE_RELEASE_TAP_DURATION)
        finally:
            with self._lock:
                if self._release_timer is timer:
                    self._release_timer = None
                    self._apply_locked()

    @property
    def braking(self):
        return bool(self._brake)

    def _watchdog(self):
        """
        低频（2Hz）用系统真实状态纠正信念偏差：切换前后台、按键被游戏吞掉等场景。
        只做「该踩没踩就补踩」这一个方向，绝不反向强制抬起，以免误放玩家的手动油门。
        """
        while True:
            time.sleep(WATCHDOG_INTERVAL)
            try:
                with self._lock:
                    if not self.enabled or self._brake or self._physical_a_down:
                        continue
                    if not (user32.GetAsyncKeyState(VK_A) & 0x8000):
                        self._a_down = False
                    self._apply_locked()
            except Exception:
                pass


# ============================================================================
#  摄像头
# ============================================================================

class Camera:
    def __init__(self, cam_id):
        self.cam_id = cam_id
        self.lock = threading.Lock()
        self.cap = None
        self._last_reopen = 0.0
        self._last_error_log = 0.0
        self._first_frame_reported = False
        self._consecutive_failures = 0
        with self.lock:
            self._open_locked()

    def _open_locked(self):
        """使用与 v1.7 相同的 DirectShow 路径打开 OBS 虚拟摄像机。"""
        if self.cap is not None:
            self.cap.release()
        self._last_reopen = time.time()
        self.cap = cv2.VideoCapture(self.cam_id, cv2.CAP_DSHOW)
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1920)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 1080)
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        if self.cap.isOpened():
            Logger.log(f"[视觉] 已打开摄像头 ID {self.cam_id} "
                       "(DirectShow，请确认该设备为 OBS Virtual Camera)")
        else:
            self._log_error("无法打开摄像头；请启动 OBS 虚拟摄像机并检查 CAMERA_ID")

    def _log_error(self, message):
        now = time.time()
        if now - self._last_error_log >= CAMERA_ERROR_LOG_INTERVAL:
            Logger.log(f"[视觉][错误] {message}")
            self._last_error_log = now

    def _ensure_open_locked(self):
        if self.cap is not None and self.cap.isOpened():
            return True
        if time.time() - self._last_reopen >= CAMERA_REOPEN_INTERVAL:
            self._open_locked()
        return self.cap is not None and self.cap.isOpened()

    def fresh_frame(self):
        with self.lock:
            if not self._ensure_open_locked():
                return None
            # 与 v1.7 一致：同步丢弃少量旧帧后读取，不让其他线程消费此视频流。
            for _ in range(3):
                if not self.cap.grab():
                    break
            ok, frame = self.cap.read()
            if not ok or frame is None:
                self._consecutive_failures += 1
                self._log_error("读取 OBS 虚拟摄像机帧失败")
                if self._consecutive_failures >= 3:
                    self.cap.release()
                return None
            self._consecutive_failures = 0
            if not self._first_frame_reported:
                h, w = frame.shape[:2]
                Logger.log(f"[视觉] 已收到 OBS 视频帧: {w}x{h}")
                self._first_frame_reported = True
            return frame

    def flush(self):
        with self.lock:
            if not self._ensure_open_locked():
                return 0
            n = sum(1 for _ in range(8) if self.cap.grab())
            self.cap.read()
        return n

    def release(self):
        with self.lock:
            if self.cap is not None:
                self.cap.release()


# ============================================================================
#  主体
# ============================================================================

class NFSBot:
    WAKE_KEYS = ["main_page.png", "online_main_page.png", "select_car.png",
                 "status_waiting_joinin.png", "status_success_joinin.png"]
    POLICE_LIST = [f"policecar_{c}.png" for c in "abcde"]
    RACER_LIST = [f"racercar_{c}.png" for c in "abcde"]

    def __init__(self):
        self.mode = "STOPPED"          # STOPPED / ACTIVE / SLEEP
        self.cam = Camera(CAMERA_ID)
        self.templates = self.load_assets()

        self.last_scan_time = 0.0
        self.last_action_time = 0.0
        self.interrupted = False
        self._car_selected = False     # 本轮脚本或玩家已确认选车，非空闲计时
        self._reset_selection_tracking()
        self._interrupt_logged = False

        self._wake = threading.Event()
        self._pending = collections.deque(maxlen=4)

        self.input = InputEngine(on_hotkey=self._hotkey_cb,
                                 on_arrow=self._arrow_cb,
                                 on_confirm=self._confirm_cb)

        Logger.log("NFS 自动参赛脚本 v2.0fix (支持玩家接管选车)")
        Logger.log("输入层: WH_KEYBOARD_LL 钩子 | 刹车响应 ~1ms | 空闲 CPU ~0")
        Logger.log("按 '7': 运行 | '9'/'5': 睡眠(油门) | '0': 深度休眠")

    # ---------- 来自钩子线程的回调（保持极短，不做 I/O） ----------

    def _hotkey_cb(self, name):
        self._pending.append(name)
        self._wake.set()

    def _arrow_cb(self):
        # 只在菜单模式下把方向键视为「玩家介入」；SLEEP 模式下方向键是转向操作
        if self.mode == "ACTIVE" and not self.interrupted:
            self.interrupted = True
            if self._on_car_page:
                self._player_selection = True
                self._player_confirmed = self._car_selected

    def _confirm_cb(self):
        # 仅记录玩家输入，不在键盘钩子里执行视觉、等待或按键注入。
        if self.mode == "ACTIVE" and self.interrupted and self._on_car_page:
            self._player_selection = True
            self._player_confirmed = True

    def _reset_selection_tracking(self):
        self._on_car_page = False
        self._selection_role = None
        self._player_selection = False
        self._player_confirmed = False
        self._takeover_logged = False

    # ---------- 资源与识别 ----------

    def load_assets(self):
        required = self.WAKE_KEYS + ["select_color.png"] \
            + self.POLICE_LIST + self.RACER_LIST
        templates = {}
        if not os.path.exists(ASSET_DIR):
            os.makedirs(ASSET_DIR)
            Logger.log(f"[警告] 素材目录不存在，已创建: {ASSET_DIR}")
            return templates
        for name in required:
            path = os.path.join(ASSET_DIR, name)
            if not os.path.exists(path):
                continue
            img = cv2.imread(path)
            if img is None:
                continue
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) \
                if img.ndim == 3 else img
            templates[name] = gray              # 模板仅预转一次灰度
        Logger.log(f"[视觉] 已加载 {len(templates)}/{len(required)} 个模板")
        return templates

    @staticmethod
    def prepare(frame):
        """每帧只做一次灰度转换，供本轮所有模板复用。"""
        h = frame.shape[0]
        return cv2.cvtColor(frame[0:h // 2, :], cv2.COLOR_BGR2GRAY)

    def match_all(self, prep, keys):
        """
        与 v1.7 一致地对所有模板做全分辨率匹配。

        v2.0 的 0.5 倍粗筛会把低于粗筛阈值的模板永久丢弃；缩放插值可能让
        原图本可达到 0.70 的匹配在粗图上低于 0.62，形成假阴性。这里仍复用
        单次灰度转换，但不再让近似粗筛改变最终识别结果。
        """
        gray = prep
        results = {}
        for k in keys:
            template = self.templates.get(k)
            if template is None:
                continue
            if (template.shape[0] > gray.shape[0]
                    or template.shape[1] > gray.shape[1]):
                continue
            score = cv2.minMaxLoc(
                cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED))[1]
            if score >= MATCH_THRESHOLD:
                results[k] = score
        return results

    def best_of(self, results, keys):
        best, best_score = None, 0.0
        for k in keys:
            s = results.get(k, 0.0)
            if s > best_score:
                best, best_score = k, s
        return best

    def detect_one(self, prep, key):
        return key in self.match_all(prep, [key])

    # ---------- 按键与中断 ----------

    def press_key(self, key, count=1, interval=0.1):
        for _ in range(count):
            if self._pending or self.check_interrupt():
                return False
            pydirectinput.keyDown(key)
            time.sleep(0.05)
            pydirectinput.keyUp(key)
            time.sleep(interval)
        return True

    def check_interrupt(self):
        if self.interrupted:
            if not self._interrupt_logged:
                Logger.log("[中断] 玩家介入菜单操作！")
                self._interrupt_logged = True
            return True
        return False

    def clear_interrupt(self):
        self.interrupted = False
        self._interrupt_logged = False

    def get_clicks_from_config(self, car_img_name, role_type):
        try:
            suffix = car_img_name.split('_')[-1].replace('.png', '')
            return CAR_SELECTION_CONFIG[role_type].get(suffix, 0)
        except Exception:
            return 0

    def wait_interruptible(self, duration):
        """
        纯事件等待：期间线程完全休眠，CPU 为 0；
        任何热键都会由钩子立即唤醒（毫秒级），交回主循环统一处理。
        """
        deadline = time.time() + duration
        while True:
            remain = deadline - time.time()
            if remain <= 0:
                return True
            if self._wake.wait(remain):
                if self._pending:
                    Logger.log("[中断] 等待被热键取消")
                    return False
                self._wake.clear()

    # ---------- 业务逻辑 ----------

    def logic_active(self, prep):
        keys = self.WAKE_KEYS + ["select_color.png"] \
            + self.POLICE_LIST + self.RACER_LIST
        results = self.match_all(prep, keys)
        now = time.time()

        if "select_car.png" in results:
            self._on_car_page = True
            police = self.best_of(results, self.POLICE_LIST)
            racer = self.best_of(results, self.RACER_LIST)
            if police:
                self._selection_role = "POLICE"
            elif racer:
                self._selection_role = "RACER"
            if self.interrupted:
                self._player_selection = True
            if self._player_selection:
                if not self._takeover_logged:
                    Logger.log("[接管] 玩家接管选车；请自行选车并按空格确认，随后脚本继续。")
                    self._takeover_logged = True
                return                 # 仍在选车页：不发方向键，不启动8秒倒计时
            if police:
                self.sequence_police(police)
            elif racer:
                self.sequence_racer(racer)
            return

        if self._player_selection:
            # 回大厅表示取消本轮选车，不能把返回大厅误判成比赛开始。
            if "main_page.png" in results or "online_main_page.png" in results:
                self._reset_selection_tracking()
                self._car_selected = False
                return
            color_seen = "select_color.png" in results
            # 空白/加载帧本身不是选车确认；需要玩家空格或明确的颜色界面。
            if not self._player_confirmed and not color_seen:
                return
            role = "RACER" if color_seen else self._selection_role
            if role is None or self._pending:
                return
            self._on_car_page = False
            self._player_selection = False
            self._player_confirmed = False
            self.clear_interrupt()     # 消费本次“接管选车”，允许后续自动确认与油门
            self._car_selected = True
            Logger.log(f"[接管完成] {role} 玩家已选车，继续后续流程。")
            if role == "POLICE":
                self.finish_police_selection()
            elif color_seen:
                self.sequence_color_confirm_random()
            else:
                self.wait_for_color_and_confirm()
            return

        self._on_car_page = False
        if self.interrupted:
            # 不再根据介入后的空闲时间推断比赛开始。按 7 可重新接管菜单。
            return

        if "main_page.png" in results:
            if now - self.last_action_time > 1.0:
                Logger.log("状态: 主页面 -> 动作")
                self.press_key('left', interval=0.5)
                self.press_key('space')
                self.last_action_time = now
            return

        if "online_main_page.png" in results:
            if now - self.last_action_time > 2.0:
                Logger.log("状态: 联机大厅 -> 动作")
                self.press_key('space')
                self.last_action_time = now
            return

    def logic_sleep(self, prep):
        results = self.match_all(prep, self.WAKE_KEYS)
        found = self.best_of(results, self.WAKE_KEYS)
        if found:
            Logger.log(f"[唤醒] 发现 {found} -> 切换至 ACTIVE")
            self.enter_active()

    def sequence_police(self, car_img_name):
        self._car_selected = False
        clicks = self.get_clicks_from_config(car_img_name, "POLICE")
        Logger.log(f"Police: {car_img_name} -> 右移 {clicks}")
        if clicks > 0:
            if not self.press_key('right', clicks, INTERVAL_RAPID):
                return
            time.sleep(INTERVAL_CONFIRM)
        if not self.press_key('space', 1):
            return
        self._car_selected = True
        if self._player_selection:
            self._player_confirmed = True
            return                    # 确认键发送期间发生接管，交回主循环观察页面切换
        self._on_car_page = False
        self.finish_police_selection()

    def finish_police_selection(self):
        """警察没有选色页；脚本选车和玩家接管选车共用准备流程。"""
        Logger.log("等待警车模型加载动画...")
        if not self.wait_interruptible(6.0):
            return

        Logger.log("确认准备 (Shift)...")
        if not self.press_key('shift', count=1, interval=0.5):
            return
        Logger.log("已确认。等待40秒 (按 9 或 5 可立刻开始)...")
        self.mode = "STOPPED"
        if not self.wait_interruptible(40.0):
            return
        self.enter_sleep()

    def sequence_racer(self, car_img_name):
        self._car_selected = False
        clicks = self.get_clicks_from_config(car_img_name, "RACER")
        Logger.log(f"Racer: {car_img_name} -> 右移 {clicks}")
        if clicks > 0:
            if not self.press_key('right', clicks, INTERVAL_RAPID):
                return
            time.sleep(INTERVAL_CONFIRM)
        if not self.press_key('space', 1):
            return
        self._car_selected = True
        if self._player_selection:
            self._player_confirmed = True
            return
        self._on_car_page = False
        self.wait_for_color_and_confirm()

    def sequence_color_confirm_random(self):
        if not self._car_selected or self.check_interrupt():
            return
        Logger.log("随机选色...")
        shifts = random.randint(0, 9)
        if shifts > 0:
            if not self.press_key('right', count=shifts, interval=0.15):
                return
        time.sleep(0.5)
        Logger.log("确认颜色 (Shift)...")
        if not self.press_key('shift', count=1, interval=0.5):
            return
        Logger.log("已确认。等待40秒 (按 9 或 5 可立刻开始)...")
        self.mode = "STOPPED"
        if not self.wait_interruptible(40.0):
            return
        self.enter_sleep()

    def wait_for_color_and_confirm(self):
        deadline = time.time() + 8.0
        while time.time() < deadline:
            if self._pending or self.check_interrupt():
                return
            frame = self.cam.fresh_frame()
            if frame is None:
                time.sleep(0.05)
                continue
            if self.detect_one(self.prepare(frame), "select_color.png"):
                self.sequence_color_confirm_random()
                return
            time.sleep(0.1)
        # 这是脚本或玩家确认选车后的专用等待超时，不是普通空闲计时。
        Logger.log("[超时] 选车后等待颜色界面超过8秒，尝试进入 SLEEP（自动油门）。")
        self.enter_sleep()

    # ---------- 模式切换 ----------

    def enter_sleep(self, manual=False):
        # 自动启动只能来自本轮已确认选车的流程；9/5 是明确的手动指令。
        if not manual and (not self._car_selected or self.interrupted or self._pending):
            Logger.log("[保护] 选车未完成或已被中断，不自动启动油门。")
            return
        Logger.log(">>> [SLEEP] 睡眠模式 (启动自动油门)")
        self.cam.flush()                    # 清理管道残影
        self.clear_interrupt()
        self.mode = "SLEEP"
        self.last_scan_time = time.time()   # 强制闭眼一个扫描周期
        self.input.set_enabled(True)
        self._car_selected = False
        self._reset_selection_tracking()

    def enter_active(self):
        Logger.log(">>> [ACTIVE] 运行模式")
        self.input.set_enabled(False)
        self.clear_interrupt()
        self.mode = "ACTIVE"
        self._car_selected = False
        self._reset_selection_tracking()
        self.last_scan_time = 0.0

    def enter_stopped(self):
        Logger.log(">>> [深度休眠] 脚本挂起")
        self.input.set_enabled(False)
        self.mode = "STOPPED"
        self._car_selected = False
        self._reset_selection_tracking()

    def _handle_hotkey(self, name):
        if name == '0':
            if self.mode != "STOPPED":
                self.enter_stopped()
        elif name == '7':
            if self.mode != "ACTIVE" or self.interrupted:
                self.enter_active()
        elif name in ('9', '5'):
            if self.mode != "SLEEP":
                self.enter_sleep(manual=True)

    # ---------- 主循环 ----------

    def run(self):
        try:
            while True:
                while self._pending:
                    self._handle_hotkey(self._pending.popleft())
                self._wake.clear()

                if self.mode == "STOPPED":
                    self._wake.wait(3600)
                    continue

                interval = INTERVAL_NORMAL if self.mode == "ACTIVE" \
                    else INTERVAL_SLEEP
                remain = self.last_scan_time + interval - time.time()
                if remain > 0:
                    self._wake.wait(remain)
                    continue

                frame = self.cam.fresh_frame()
                self.last_scan_time = time.time()
                if frame is None:
                    continue

                prep = self.prepare(frame)
                if self.mode == "ACTIVE":
                    self.logic_active(prep)
                elif self.mode == "SLEEP":
                    self.logic_sleep(prep)
        except KeyboardInterrupt:
            Logger.log("用户终止")
        finally:
            self.input.set_enabled(False, recover_release=False)
            self.cam.release()


if __name__ == "__main__":
    # Windows 定时器精度提到 1ms（否则 sleep(0.05) 实际可能是 62ms）
    if winmm:
        winmm.timeBeginPeriod(1)
    # 缩短 GIL 切换间隔，降低钩子回调被主线程阻塞的抖动
    sys.setswitchinterval(0.0005)
    # 限制 OpenCV 内部线程数，避免模板匹配时线程池抢占刹车响应
    cv2.setNumThreads(2)

    try:
        NFSBot().run()
    finally:
        if winmm:
            winmm.timeEndPeriod(1)
