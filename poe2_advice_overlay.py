# -*- coding: utf-8 -*-
"""
PoE2 조언 오버레이 (카카오 버전 / Xbox 패드 토글)
================================================
- tkinter + ctypes(XInput)만 사용. pip 설치 불필요.
- pythonw.exe로 실행 (콘솔 창 없음).
- 항상 위에 표시, 클릭 통과(게임 클릭을 막지 않음), 포커스를 빼앗지 않음.
- 조언 내용은 advice.txt에서 읽음. 패널을 켤 때마다 다시 읽어서,
  advice.txt만 교체하면 오버레이를 재시작하지 않고도 내용이 바뀜.
- 패널을 켤 때(LT+Start 토글 온) update_advice_local.py를 먼저 실행해
  로그에서 최신 레벨/지역을 읽어 advice.txt를 갱신한 뒤 표시함.
  (트리거/예약 작업 없이, 토글할 때마다 그 자리에서 새로고침.)
- 토글 조합: 게임에서 안 쓰는 패드 버튼 2개. 첫 실행 시 설정 모드에서
  2개를 동시에 누르면 overlay_config.json에 저장됨.
- 게임에는 아무 입력도 보내지 않음. 패드 상태를 읽기만 함 (XInput).
- 작업 표시줄 트레이 아이콘(선택 사항, pystray 필요): 조언 토글,
  PoB 링크 붙여넣기 설정, 종료. pystray가 없으면 트레이만 빠지고
  오버레이는 그대로 동작함.
"""
import atexit
import ctypes
import json
import os
import queue
import time
import subprocess
import sys
import threading
import re
import tkinter as tk

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "overlay_config.json")
ADVICE_PATH = os.path.join(BASE_DIR, "advice.txt")
PID_PATH = os.path.join(BASE_DIR, "overlay.pid")
LOG_PATH = os.path.join(BASE_DIR, "overlay.log")
UPDATER_PATH = os.path.join(BASE_DIR, "update_advice_local.py")
POB_CONFIG_PATH = os.path.join(BASE_DIR, "pob_config.json")
POB_FETCH_PATH = os.path.join(BASE_DIR, "pob_fetch.py")

POB_URL_RE = re.compile(r"^https://pob\.co\.kr/poe2/b/[A-Za-z0-9_-]+/?$")
POB_URL_SEARCH_RE = re.compile(r"https://pob\.co\.kr/poe2/b/[A-Za-z0-9_-]+/?")


def pob_url_ok(url):
    """True only for a PoB KR share link (same rule as set_pob.py)."""
    return bool(url) and POB_URL_RE.match(url.strip()) is not None


def pob_code_ok(text):
    """True for a pasted PoB export code (long base64, no spaces)."""
    if not text:
        return False
    s = text.strip()
    return len(s) >= 100 and re.fullmatch(r"[A-Za-z0-9+/=_-]+", s) is not None


def extract_pob_url(text):
    """Find a PoB KR share link inside pasted/clipboard text, or ''."""
    if not text:
        return ""
    m = POB_URL_SEARCH_RE.search(text)
    return m.group(0) if m else ""

# ---------------------------------------------------------------- XInput
# XInput.h의 버튼 비트 (Xbox 컨트롤러 표준). 트리거는 아날로그라 제외.
BTN_NAMES = {
    0x0001: "방향키 위",
    0x0002: "방향키 아래",
    0x0004: "방향키 왼쪽",
    0x0008: "방향키 오른쪽",
    0x0010: "스타트(메뉴)",
    0x0020: "백(뷰)",
    0x0040: "L3(왼쪽 스틱 클릭)",
    0x0080: "R3(오른쪽 스틱 클릭)",
    0x0100: "LB",
    0x0200: "RB",
    0x1000: "A",
    0x2000: "B",
    0x4000: "X",
    0x8000: "Y",
}


class XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", ctypes.c_ushort),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", ctypes.c_ulong),
        ("Gamepad", XINPUT_GAMEPAD),
    ]


def load_xinput():
    for name in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            lib = ctypes.WinDLL(name)
            lib.XInputGetState.argtypes = [ctypes.c_ulong, ctypes.POINTER(XINPUT_STATE)]
            lib.XInputGetState.restype = ctypes.c_ulong
            return lib
        except Exception:
            continue
    return None


XINPUT = load_xinput()


TRIGGER_THRESHOLD = 150  # LT/RT를 "눌림"으로 보는 아날로그 값 (0-255)

# 영문 버튼 이름 -> XInput 비트 (설정 파일에서 사용)
BTN_BITS_EN = {
    "U": 0x0001, "D": 0x0002, "L": 0x0004, "R": 0x0008,
    "Start": 0x0010, "Back": 0x0020, "L3": 0x0040, "R3": 0x0080,
    "LB": 0x0100, "RB": 0x0200, "A": 0x1000, "B": 0x2000, "X": 0x4000, "Y": 0x8000,
}


def combo_pressed(combo, buttons, lt, rt):
    """조합의 모든 입력이 눌렸는지 확인. 조합 원소는 'LT'/'RT' 또는 버튼 이름/비트."""
    if not combo:
        return False
    for item in combo:
        if item == "LT":
            if lt < TRIGGER_THRESHOLD:
                return False
        elif item == "RT":
            if rt < TRIGGER_THRESHOLD:
                return False
        elif isinstance(item, str) and item in BTN_BITS_EN:
            if not (buttons & BTN_BITS_EN[item]):
                return False
        elif isinstance(item, int):
            if not (buttons & item):
                return False
        else:
            return False
    return True


def combo_display(combo):
    parts = []
    for item in combo:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, int):
            parts.append(BTN_NAMES.get(item, str(item)))
    return " + ".join(parts)


def read_gamepad():
    """연결된 첫 번째 컨트롤러의 (버튼 비트마스크, LT값, RT값, 우측 스틱 Y)을 반환. 없으면 (0, 0, 0, 0).
    우측 스틱 Y: 위로 밀면 양수, 아래로 밀면 음수."""
    if XINPUT is None:
        return (0, 0, 0, 0)
    state = XINPUT_STATE()
    for index in range(4):
        try:
            if XINPUT.XInputGetState(index, ctypes.byref(state)) == 0:
                gp = state.Gamepad
                return (int(gp.wButtons), int(gp.bLeftTrigger), int(gp.bRightTrigger), int(gp.sThumbRY))
        except Exception:
            continue
    return (0, 0, 0, 0)


def read_buttons():
    """연결된 첫 번째 컨트롤러의 버튼 비트마스크를 반환. 없으면 0."""
    buttons, _lt, _rt, _ry = read_gamepad()
    return buttons


def button_names(mask):
    return [name for bit, name in sorted(BTN_NAMES.items()) if mask & bit]


def pressed_inputs(buttons, lt, rt):
    """Return currently pressed setup inputs; triggers are stored as names."""
    triggers = [name for name, value in (("LT", lt), ("RT", rt))
                if value >= TRIGGER_THRESHOLD]
    return triggers + [bit for bit in BTN_NAMES if buttons & bit]


def log(msg):
    try:
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 1024 * 1024:
            backup = LOG_PATH + ".1"
            try:
                if os.path.exists(backup):
                    os.remove(backup)
                os.replace(LOG_PATH, backup)
            except OSError:
                pass
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass

# ---------------------------------------------------------------- 설정/조언
def _combo_item_ok(item):
    if item in ("LT", "RT"):
        return True
    if isinstance(item, str) and item in BTN_BITS_EN:
        return True
    if isinstance(item, int) and item in BTN_NAMES:
        return True
    return False


def load_combo():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        combo = data.get("combo", [])
        if (
            isinstance(combo, list)
            and len(combo) == 2
            and all(_combo_item_ok(c) for c in combo)
            and combo[0] != combo[1]
        ):
            return combo
    except Exception as e:
        log("config 읽기 실패: %r" % (e,))
    return []


def save_combo(bits):
    names = []
    for b in bits:
        if isinstance(b, str):
            names.append(b)
        else:
            names.append(BTN_NAMES.get(b, str(b)))
    data = {
        "combo": bits,
        "combo_names": names,
        "note": "토글할 패드 입력 2개. LT/RT는 아날로그 트리거(150 이상이면 눌림). 다시 설정하려면 이 파일을 지우고 오버레이를 재시작하세요.",
    }
    from atomic_write import write_json
    write_json(CONFIG_PATH, data)


def refresh_advice():
    """update_advice_local.py를 실행해 advice.txt를 최신 로그 기준으로 갱신.
    실패하면 기존 advice.txt를 그대로 씀 (False 반환)."""
    try:
        if not os.path.exists(UPDATER_PATH):
            return False
        # 같은 파이썬(pythonw)으로 실행 — 콘솔 창 없음. 최대 15초 대기.
        res = subprocess.run(
            [sys.executable, UPDATER_PATH],
            cwd=BASE_DIR,
            timeout=15,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if res.returncode != 0:
            log("조언 갱신 실패: updater exit code=%d" % res.returncode)
            return False
        # 성공 로그: 토글 갱신이 실제로 돌았는지 overlay.log에서 확인 가능
        try:
            head = load_advice().splitlines()[0] if os.path.exists(ADVICE_PATH) else "(없음)"
            log("조언 갱신 완료: %s" % head)
        except Exception:
            pass
        return True
    except Exception as e:
        try:
            log("조언 갱신 실패: %r" % (e,))
        except Exception:
            pass
        return False


def load_advice():
    try:
        with open(ADVICE_PATH, "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception as e:
        return "advice.txt를 읽을 수 없습니다.\n(%r)" % (e,)


# ---------------------------------------------------------------- 윈도우 스타일
def apply_window_style(hwnd):
    """클릭 통과 + 포커스 안 빼앗음 + 작업 표시줄/Alt-Tab에서 숨김 + 최상위.
    주의: WS_EX_LAYERED를 쓰지 않는다. 레이어드 창은 시작할 때 그린 내용을
    그대로 붙들고 토글 때 내용을 다시 그리지 않았다 (update_idletasks,
    1px 넛지, 텍스트 위젯 재생성, RedrawWindow 모두 안 먹혔음).
    클릭 통과는 WS_EX_TRANSPARENT 단독으로 되므로 레이어드 없이 간다.
    패널은 불투명이 되지만 배경이 원래 거의 검은색이라 보기엔 같다."""

    GWL_EXSTYLE = -20
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_TOPMOST = 0x00000008
    WS_EX_NOACTIVATE = 0x08000000
    WS_EX_TOOLWINDOW = 0x00000080
    try:
        user32 = ctypes.windll.user32
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            get_fn = user32.GetWindowLongPtrW
            set_fn = user32.SetWindowLongPtrW
        else:
            get_fn = user32.GetWindowLongW
            set_fn = user32.SetWindowLongW
        get_fn.argtypes = [ctypes.c_void_p, ctypes.c_int]
        get_fn.restype = ctypes.c_void_p
        set_fn.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        set_fn.restype = ctypes.c_void_p
        cur = get_fn(hwnd, GWL_EXSTYLE)
        ex = int(cur) if cur is not None else 0
        ex |= WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        set_fn(hwnd, GWL_EXSTYLE, ex)
        # 프레임 갱신 + 최상위 유지 (SWP_NOMOVE|SWP_NOSIZE|SWP_FRAMECHANGED)
        user32.SetWindowPos.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
        ]
        user32.SetWindowPos.restype = ctypes.c_int
        user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, 0x0023)
        return True
    except Exception as e:
        log("윈도우 스타일 설정 실패: %r" % (e,))
        return False


# ---------------------------------------------------------------- 오버레이
class Overlay:
    def __init__(self, root):
        self.root = root
        self.combo = load_combo()
        self.setup_mode = len(self.combo) != 2
        self.combo_held = False
        self.last_buttons = 0
        self.last_lt = 0
        self.last_rt = 0
        self.last_pressed = []
        self.visible = False
        self.last_hint = None
        self.refreshing = False
        self.refresh_thread = None
        self.ui_queue = queue.Queue()
        self.last_pob_refresh = 0.0
        self.tray_icon = None
        self.pob_dialog = None
        self.pob_status = None

        root.title("PoE2 조언")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        # -alpha를 쓰지 않는다. -alpha를 켜면 tkinter가 WS_EX_LAYERED를
        # 다시 붙여서, 토글 때 내용이 안 바뀌는 문제가 돌아온다.

        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        w, h = 460, 720
        if h > sh - 40:
            h = sh - 40
        x = max(0, sw - w - 20)
        y = 20
        root.geometry("%dx%d+%d+%d" % (w, h, x, y))
        root.configure(bg="#1a1a1a")

        self.header = tk.Label(
            root, text="PoE2 조언", font=("맑은 고딕", 11, "bold"),
            bg="#1a1a1a", fg="#ffd54a", anchor="w", padx=12, pady=6,
        )
        self.header.pack(fill="x")

        self.text = tk.Text(
            root, font=("맑은 고딕", 10), bg="#111111", fg="#e8e8e8",
            wrap="word", padx=12, pady=8, relief="flat",
            highlightthickness=0, takefocus=False,
        )
        self.text.pack(fill="both", expand=True)
        self.text.configure(state="disabled")

        if self.setup_mode:
            self.render_setup([])
            self.root.deiconify()
            self.visible = True
        else:
            # 항상 보이게 시작 (토글은 숨기기/보이기용). 안 보이면 쓸모가 없음.
            # 주의: __init__ 중에는 _apply_style()을 직접 부르지 말 것.
            # 창이 아직 완전히 만들어지기 전이라 스타일을 건드리면 렌더링이 안 됨.
            # 스타일은 아래 root.after(100, self._apply_style)가 적용함.
            self.header.configure(text="PoE2 조언  (숨기기: %s · 스크롤: 우측 스틱)" % combo_display(self.combo))
            self.set_text(load_advice())
            self.root.deiconify()
            self.visible = True

        root.after(100, self._apply_style)
        root.after(50, self.poll)
        self.start_tray()

    def _apply_style(self):
        try:
            apply_window_style(self.root.winfo_id())
        except Exception as e:
            log("스타일 적용 실패: %r" % (e,))

    def _new_text_widget(self):
        # 레이어드 창이 내용을 다시 그리지 않는 문제의 강한 대책:
        # 텍스트 위젯을 통째로 새로 만들면 컴포지터가 새 위젯을 처음부터 그리므로
        # 예전 화면이 남지 않는다. (update_idletasks와 1px 넛지만으로는
        # 22:30 시작 내용이 22:58까지도 안 바뀌었음.)
        try:
            self.text.destroy()
        except Exception:
            pass
        self.text = tk.Text(
            self.root, font=("맑은 고딕", 10), bg="#111111", fg="#e8e8e8",
            wrap="word", padx=12, pady=8, relief="flat",
            highlightthickness=0, takefocus=False,
        )
        self.text.pack(fill="both", expand=True)
        self.text.configure(state="disabled")

    def set_text(self, s):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", s)
        self.text.configure(state="disabled")
        try:
            first = s.splitlines()[0] if s else "(빈 내용)"
            log("표시 갱신: %s" % first)
        except Exception:
            pass

    def render_setup(self, pressed):
        self.header.configure(text="PoE2 조언 — 토글 버튼 설정 중")
        if XINPUT is None:
            hint = "XInput DLL을 찾을 수 없습니다. 패드를 인식할 수 없습니다."
        else:
            names = [item if isinstance(item, str) else BTN_NAMES[item]
                     for item in pressed]
            hint = "지금 눌린 입력: " + (" + ".join(names) if names else "(없음)")
        body = (
            "토글할 패드 버튼 2개를 동시에 눌러주세요.\n\n"
            "게임에서 안 쓰는 버튼 2개를 고르세요.\n"
            "예: LB + RB, 백 + 스타트 등.\n\n"
            "%s\n\n"
            "2개를 동시에 누르면 저장되고 조언이 표시됩니다.\n"
            "조합을 바꾸려면 overlay_config.json을 지우고\n"
            "오버레이를 재시작하세요."
        ) % hint
        if body != self.last_hint:
            self.last_hint = body
            self.set_text(body)

    def _start_refresh(self):
        if self.refreshing:
            return
        self.refreshing = True

        def worker():
            self.refresh_result = refresh_advice()

        self.refresh_thread = threading.Thread(
            target=worker, name="advice-refresh", daemon=True
        )
        self.refresh_thread.start()
        self.root.after(100, self._check_refresh)

    def _check_refresh(self):
        # Poll from Tk's own event loop; worker threads never call Tk APIs.
        if self.refresh_thread is not None and self.refresh_thread.is_alive():
            self.root.after(100, self._check_refresh)
            return
        ok = getattr(self, "refresh_result", False)
        self.refresh_thread = None
        self._finish_refresh(ok)

    def _finish_refresh(self, ok):
        self.refreshing = False
        if not self.visible:
            return
        if ok:
            self.set_text(load_advice())
            try:
                self.text.yview_moveto(0)
            except Exception:
                pass
        else:
            log("갱신 실패 — 기존 조언 표시 유지")

    def show_advice(self):
        names = combo_display(self.combo)
        self.header.configure(text="PoE2 조언  (숨기기: %s · 스크롤: 우측 스틱)" % names)
        # 켜질 때마다 로그에서 최신 정보를 읽어 advice.txt를 갱신한 뒤 표시
        self._start_refresh()
        self._new_text_widget()
        self.set_text(load_advice())
        # 켤 때마다 맨 위부터 보여주기
        try:
            self.text.yview_moveto(0)
        except Exception:
            pass
        self.root.deiconify()
        self.root.attributes("-topmost", True)
        self._apply_style()
        # 숨긴 상태에서 내용을 바꿨을 때 화면이 예전 내용으로 남는 경우가 있어
        # 강제로 다시 그리게 함 (update()는 이벤트 재진입 위험이 있어 update_idletasks만 사용)
        try:
            self.root.update_idletasks()
        except Exception:
            pass
        # 20:57 이후 토글 갱신이 로그에만 남고 화면은 20:50 내용에 멈춘 채로
        # update_idletasks만으로는 다시 그려지지 않았음 (22:27 스크린샷 확인).
        # 레이어드 창은 위치 이동 시 컴포지터가 표면을 다시 그리므로 1px 넛지로 강제 재그리기.
        try:
            g = self.root.geometry()
            match = re.match(r"^(\d+x\d+)([+-]\d+)([+-]\d+)$", g)
            if not match:
                raise ValueError("unrecognized Tk geometry: %s" % g)
            size, px, py = match.groups()
            x0, y0 = int(px), int(py)
            self.root.geometry(f"{size}{x0 + 1:+d}{y0:+d}")
            self.root.update_idletasks()
            self.root.geometry(f"{size}{x0:+d}{y0:+d}")
            self.root.update_idletasks()
            log("화면 넛지 완료: %s" % g)
        except Exception as e:
            log("화면 넛지 실패: %r" % (e,))
        # WM_PAINT를 강제로 즉시 처리해 레이어드 표면을 다시 그리게 함
        try:
            _u32 = ctypes.windll.user32
            _u32.RedrawWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
            _u32.RedrawWindow.restype = ctypes.c_bool
            _ok = _u32.RedrawWindow(self.root.winfo_id(), None, None, 0x0001 | 0x0100 | 0x0080)
            log("다시그리기 요청: %s" % (_ok,))
        except Exception as e:
            log("다시그리기 요청 실패: %r" % (e,))
        self.visible = True

    def hide(self):
        self.root.withdraw()
        self.visible = False

    def toggle(self):
        if self.visible:
            self.hide()
        else:
            self.show_advice()

    # ------------------------------------------------------------ 트레이/PoB
    def _drain_ui_queue(self):
        """Tray/dialog callbacks run on other threads; they only enqueue
        actions here so every Tk call stays on the Tk event loop."""
        while True:
            try:
                action = self.ui_queue.get_nowait()
            except queue.Empty:
                return
            try:
                if action == "toggle":
                    self.toggle()
                elif action == "pob_dialog":
                    self.open_pob_dialog()
                elif action == "quit":
                    self.quit_overlay()
                elif isinstance(action, tuple) and action[0] == "pob_fetch_done":
                    ok = action[1]
                    log("PoB 링크 저장 후 조회 %s" % ("완료" if ok else "실패"))
                    if self.pob_status is not None:
                        try:
                            self.pob_status.configure(
                                text="조회 완료 — 조언을 갱신했어요." if ok
                                else "조회 실패 — 링크를 확인하세요."
                            )
                        except Exception:
                            pass
                    if ok and self.visible:
                        self._start_refresh()
            except Exception as e:
                log("UI 큐 처리 오류: %r" % (e,))

    def start_tray(self):
        """Taskbar tray icon (optional pystray). Without pystray the
        overlay still runs; only the tray icon/menu are missing."""
        try:
            import pystray
            from PIL import Image, ImageDraw
        except Exception as e:
            log("트레이 아이콘 없음 (pystray 미설치): %r" % (e,))
            return
        try:
            img = Image.new("RGB", (64, 64), "#1a1a1a")
            draw = ImageDraw.Draw(img)
            draw.rectangle([4, 4, 60, 60], outline="#ffd54a", width=4)
            draw.text((24, 18), "P", fill="#ffd54a")
            menu = pystray.Menu(
                pystray.MenuItem("조언 보기/숨기기",
                                 lambda icon, item: self.ui_queue.put("toggle")),
                pystray.MenuItem("PoB 링크/코드 설정...",
                                 lambda icon, item: self.ui_queue.put("pob_dialog")),
                pystray.MenuItem("종료",
                                 lambda icon, item: self.ui_queue.put("quit")),
            )
            self.tray_icon = pystray.Icon(
                "poe2-advice-overlay", img, "PoE2 조언 오버레이", menu
            )
            self.tray_icon.run_detached()
            log("트레이 아이콘 시작")
        except Exception as e:
            log("트레이 아이콘 시작 실패: %r" % (e,))
            self.tray_icon = None

    def quit_overlay(self):
        log("트레이 메뉴로 종료")
        try:
            if self.tray_icon is not None:
                self.tray_icon.stop()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def open_pob_dialog(self):
        """Small dialog to paste a PoB KR share link without a terminal."""
        if self.pob_dialog is not None:
            try:
                self.pob_dialog.lift()
                self.pob_dialog.focus_force()
                return
            except Exception:
                self.pob_dialog = None
        dlg = tk.Toplevel(self.root)
        self.pob_dialog = dlg
        dlg.title("PoB 링크/코드 설정")
        dlg.configure(bg="#1a1a1a")
        dlg.attributes("-topmost", True)
        dlg.geometry("520x170")
        tk.Label(
            dlg, text="PoB KR 공유 링크를 붙여넣으세요 (https://pob.co.kr/poe2/b/...)",
            font=("맑은 고딕", 10), bg="#1a1a1a", fg="#e8e8e8", anchor="w",
            padx=12, pady=8,
        ).pack(fill="x")
        entry = tk.Entry(dlg, font=("맑은 고딕", 10), width=64)
        entry.pack(fill="x", padx=12)
        # Prefill: clipboard link first, else the currently saved link.
        prefill = ""
        try:
            prefill = extract_pob_url(self.root.clipboard_get())
        except Exception:
            pass
        if not prefill:
            try:
                with open(POB_CONFIG_PATH, "r", encoding="utf-8") as f:
                    prefill = json.load(f).get("pob_url", "")
            except Exception:
                prefill = ""
        if prefill:
            entry.insert(0, prefill)
            entry.select_range(0, "end")
        status = tk.Label(
            dlg, text="", font=("맑은 고딕", 9), bg="#1a1a1a",
            fg="#ffd54a", anchor="w", padx=12, pady=4,
        )
        status.pack(fill="x")
        self.pob_status = status

        def on_close():
            self.pob_dialog = None
            self.pob_status = None
            dlg.destroy()

        def on_clipboard():
            try:
                clip = self.root.clipboard_get()
            except Exception:
                clip = ""
            url = extract_pob_url(clip)
            if not url and pob_code_ok(clip):
                url = clip.strip()
            if url:
                entry.delete(0, "end")
                entry.insert(0, url)
                kind = "링크" if pob_url_ok(url) else "코드"
                status.configure(text="클립보드에서 %s를 가져왔어요." % kind)
            else:
                status.configure(text="클립보드에 PoB 링크나 코드가 없어요.")

        def on_save():
            url = entry.get().strip()
            is_code = not pob_url_ok(url) and pob_code_ok(url)
            if not pob_url_ok(url) and not is_code:
                status.configure(text="PoB 링크나 코드 형식이 아니에요.")
                return
            try:
                from datetime import datetime, timedelta, timezone
                from atomic_write import write_json
                now = datetime.now(timezone(timedelta(hours=9)))
                data = {"updated_at_kst": now.strftime("%Y-%m-%d %H:%M:%S")}
                data["pob_code" if is_code else "pob_url"] = url
                write_json(POB_CONFIG_PATH, data)
            except Exception as e:
                status.configure(text="저장 실패: %r" % (e,))
                return
            status.configure(text="저장됨 — 백그라운드에서 조회 중...")
            log("PoB 링크 저장 (트레이 메뉴)")

            def worker():
                ok = False
                try:
                    res = subprocess.run(
                        [sys.executable, POB_FETCH_PATH, "--force"],
                        cwd=BASE_DIR, timeout=60,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                    ok = res.returncode == 0
                except Exception:
                    ok = False
                self.ui_queue.put(("pob_fetch_done", ok))

            threading.Thread(target=worker, name="pob-fetch",
                             daemon=True).start()

        btns = tk.Frame(dlg, bg="#1a1a1a")
        btns.pack(fill="x", padx=12, pady=6)
        tk.Button(btns, text="클립보드에서 가져오기",
                  command=on_clipboard).pack(side="left", padx=4)
        tk.Button(btns, text="저장", command=on_save).pack(side="left", padx=4)
        tk.Button(btns, text="닫기", command=on_close).pack(side="left", padx=4)
        dlg.protocol("WM_DELETE_WINDOW", on_close)
        entry.focus_set()

    def _periodic_pob_refresh(self):
        """Re-fetch the saved PoB link every minute in the background.

        The link itself is fixed; pob_fetch.py enforces its own cache
        TTL, so this only spawns a cheap check. Advice still refreshes
        on toggle; the snapshot behind it stays current.
        """
        now = time.monotonic()
        if now - self.last_pob_refresh < 60:
            return
        self.last_pob_refresh = now
        try:
            kwargs = {"cwd": BASE_DIR,
                      "stdout": subprocess.DEVNULL,
                      "stderr": subprocess.DEVNULL}
            if os.name == "nt":
                kwargs["creationflags"] = (
                    subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW
                )
            subprocess.Popen([sys.executable, POB_FETCH_PATH], **kwargs)
            log("PoB 주기 조회 시작")
        except Exception as e:
            log("PoB 주기 조회 실패: %r" % (e,))

    def poll(self):
        # 콜백에서 예외가 나면 tkinter가 조용히 삼키고 창만 예전 내용으로 남길 수 있어
        # 원인을 overlay.log에 남기기 위해 여기서 잡음
        try:
            self._drain_ui_queue()
            self._periodic_pob_refresh()
            self._poll_step()
        except Exception as e:
            log("poll 오류: %r" % (e,))
        self.root.after(50, self.poll)

    def _poll_step(self):
        buttons, lt, rt, ry = read_gamepad()
        if self.setup_mode:
            pressed = pressed_inputs(buttons, lt, rt)
            self.render_setup(pressed)
            if pressed != self.last_pressed and len(pressed) == 2:
                try:
                    save_combo(pressed)
                except Exception as e:
                    log("config 저장 실패: %r" % (e,))
                else:
                    self.combo = pressed
                    self.setup_mode = False
                    # 설정할 때 누른 조합이 바로 토글로 먹지 않게,
                    # 입력을 뗄 때까지 토글을 잠금
                    self.combo_held = True
                    self.show_advice()
            self.last_pressed = pressed
        else:
            if buttons != self.last_buttons:
                log("buttons=%d [%s]" % (buttons, ", ".join(button_names(buttons)) or "none"))
            if lt != self.last_lt or rt != self.last_rt:
                log("triggers LT=%d RT=%d" % (lt, rt))
            # 오른쪽 스틱 위/아래로 조언 스크롤 (보일 때만, 데드존 12000)
            # 스틱 위로 밀면 위로, 아래로 밀면 아래로. 세게 밀수록 빨리.
            if self.visible and abs(ry) > 12000:
                step = 1 if abs(ry) < 24000 else 2
                self.text.yview_scroll(-step if ry > 0 else step, "units")
            if self.combo:
                if combo_pressed(self.combo, buttons, lt, rt):
                    if not self.combo_held:
                        log("COMBO %s detected (buttons=%d LT=%d RT=%d), toggling, visible=%s" % (combo_display(self.combo), buttons, lt, rt, self.visible))
                        self.toggle()
                        self.combo_held = True
                else:
                    self.combo_held = False
        self.last_buttons = buttons
        self.last_lt = lt
        self.last_rt = rt


def main():
    try:
        with open(PID_PATH, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass

    def _cleanup():
        try:
            if os.path.exists(PID_PATH):
                os.remove(PID_PATH)
        except Exception:
            pass

    atexit.register(_cleanup)

    root = tk.Tk()
    Overlay(root)
    try:
        root.mainloop()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
