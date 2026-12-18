"""
Geely ADB Unlock Master - Zero-Dependency TUI / CLI Interface
Old-school hacker / patcher terminal style with pure ANSI escape codes.
Features dynamic terminal width detection and responsive word-wrapping.
Works out of the box on Windows (cmd/PowerShell/Windows Terminal), macOS, and Linux.
"""

import sys
import os
import time
import re
import shutil
import textwrap
import threading
import unicodedata
from sound import play_sound, is_sound_enabled

# Terminal color and style definitions
C_RESET   = "\033[0m"
C_BOLD    = "\033[1m"
C_DIM     = "\033[2m"
C_CYAN    = "\033[96;1m"
C_GREEN   = "\033[92;1m"
C_YELLOW  = "\033[93;1m"
C_RED     = "\033[91;1m"
C_WHITE   = "\033[97;1m"
C_GRAY    = "\033[90m"

ANSI_REGEX = re.compile(r'\x1b\[[0-9;]*[a-zA-Z]')


def get_char_width(c):
    """Returns visual terminal cell width of a character (0, 1, or 2)."""
    if c in ('\ufe0e', '\ufe0f') or unicodedata.combining(c):
        return 0
    w = unicodedata.east_asian_width(c)
    if w in ('F', 'W'):
        return 2
    return 1


def visible_len(s):
    """Calculates visible display cell width of a string ignoring ANSI color codes."""
    clean = ANSI_REGEX.sub('', s)
    return sum(get_char_width(c) for c in clean)


def get_terminal_width():
    """Returns dynamic terminal width matching the actual console window."""
    cols = 0
    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            hOut = kernel32.CreateFileW("CONOUT$", 0x80000000 | 0x40000000, 3, None, 3, 0, None)
            if hOut != -1:
                class CONSOLE_SCREEN_BUFFER_INFO(ctypes.Structure):
                    _fields_ = [
                        ('dwSize_X', ctypes.c_short), ('dwSize_Y', ctypes.c_short),
                        ('dwCursorPosition_X', ctypes.c_short), ('dwCursorPosition_Y', ctypes.c_short),
                        ('wAttributes', ctypes.c_ushort),
                        ('srWindow_Left', ctypes.c_short), ('srWindow_Top', ctypes.c_short),
                        ('srWindow_Right', ctypes.c_short), ('srWindow_Bottom', ctypes.c_short),
                        ('dwMaximumWindowSize_X', ctypes.c_short), ('dwMaximumWindowSize_Y', ctypes.c_short),
                    ]
                csbi = CONSOLE_SCREEN_BUFFER_INFO()
                if kernel32.GetConsoleScreenBufferInfo(hOut, ctypes.byref(csbi)):
                    cols = csbi.srWindow_Right - csbi.srWindow_Left + 1
                kernel32.CloseHandle(hOut)
        except Exception:
            pass
    if not cols:
        cols = shutil.get_terminal_size(fallback=(100, 24)).columns
    return max(65, min(cols - 2, 130))


def pad_box_line(text, inner_width):
    """Pads text with spaces so it precisely fills the inner box width in display cells."""
    vlen = visible_len(text)
    if vlen > inner_width:
        clean = ""
        cur = 0
        for ch in ANSI_REGEX.sub('', text):
            cw = get_char_width(ch)
            if cur + cw > inner_width:
                break
            clean += ch
            cur += cw
        return clean + (" " * (inner_width - cur))
    return text + (" " * (inner_width - vlen))


class _WinLegacyColorStream:
    """Translates ANSI SGR color codes to Win32 SetConsoleTextAttribute for Windows 7/8."""
    ANSI_SPLIT = re.compile(r'(\x1b\[[0-9;?]*[a-zA-Z])')

    def __init__(self, stream, kernel32, handle):
        self._stream = stream
        self._k32 = kernel32
        self._handle = handle
        self._default_attr = 0x0007
        self._cur_attr = 0x0007
        self._fg_map = {
            30: 0x0000, 31: 0x0004, 32: 0x0002, 33: 0x0006,
            34: 0x0001, 35: 0x0005, 36: 0x0003, 37: 0x0007,
            90: 0x0008, 91: 0x000C, 92: 0x000A, 93: 0x000E,
            94: 0x0009, 95: 0x000D, 96: 0x000B, 97: 0x000F,
        }

    def _apply_sgr(self, seq):
        params = seq[2:-1]
        if not params:
            codes = [0]
        else:
            codes = [int(p) for p in params.split(';') if p.isdigit()]
        if not codes:
            codes = [0]
        attr = self._cur_attr
        for c in codes:
            if c == 0:
                attr = self._default_attr
            elif c == 1:
                attr |= 0x0008
            elif c == 2:
                attr &= ~0x0008
            elif c in self._fg_map:
                attr = (attr & ~0x000F) | self._fg_map[c]
            elif c == 39:
                attr = (attr & ~0x000F) | (self._default_attr & 0x000F)
        if attr != self._cur_attr:
            self._cur_attr = attr
            self._k32.SetConsoleTextAttribute(self._handle, attr)

    def _write_text(self, text):
        if not text:
            return
        try:
            import ctypes
            written = ctypes.c_ulong(0)
            ok = self._k32.WriteConsoleW(
                self._handle,
                ctypes.c_wchar_p(text),
                len(text),
                ctypes.byref(written),
                None
            )
            if ok:
                return
        except Exception:
            pass
        try:
            self._stream.write(text)
        except OSError:
            try:
                safe = text.encode("ascii", "replace").decode("ascii")
                self._stream.write(safe)
            except Exception:
                pass

    def write(self, data):
        if not data:
            return 0
        parts = self.ANSI_SPLIT.split(data)
        for part in parts:
            if not part:
                continue
            if part.startswith('\x1b['):
                if part.endswith('m'):
                    self.flush()
                    self._apply_sgr(part)
                # Strip other CSI sequences (cursor/clear) cleanly on legacy console
            else:
                self._write_text(part)
        return len(data)

    def flush(self):
        try:
            self._stream.flush()
        except Exception:
            pass

    def isatty(self):
        return self._stream.isatty()

    def __getattr__(self, name):
        return getattr(self._stream, name)


def init_terminal():
    """Initializes terminal encoding, enables ANSI/Win7 colors, and maximizes window on Windows."""
    is_win7_or_8 = (sys.platform == "win32" and sys.getwindowsversion().major < 10)
    if not is_win7_or_8:
        try:
            if hasattr(sys.stdout, 'reconfigure'):
                sys.stdout.reconfigure(encoding='utf-8', errors='replace')
                sys.stderr.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass

    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            user32 = ctypes.windll.user32

            if not is_win7_or_8:
                # Ensure UTF-8 console codepage on Win10+ even if launched directly via .exe
                try:
                    kernel32.SetConsoleOutputCP(65001)
                    kernel32.SetConsoleCP(65001)
                except Exception:
                    pass

            # 1. Maximize console window (SW_MAXIMIZE = 3) so all text, tables and UI fit cleanly
            hwnd = kernel32.GetConsoleWindow()
            if hwnd:
                user32.ShowWindow(hwnd, 3)
                time.sleep(0.08)
            else:
                os.system("mode con: cols=120 lines=42 >nul 2>&1")

            # 2. Enable virtual terminal processing (VT100 / ANSI colors) on Win10+, or fallback to Win32 colors on Win7/8
            hOut = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
            mode = ctypes.c_ulong()
            kernel32.GetConsoleMode(hOut, ctypes.byref(mode))
            # ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
            vt_ok = bool(kernel32.SetConsoleMode(hOut, mode.value | 0x0004))
            if (not vt_ok or is_win7_or_8) and not isinstance(sys.stdout, _WinLegacyColorStream):
                sys.stdout = _WinLegacyColorStream(sys.stdout, kernel32, hOut)
        except Exception:
            pass


def clear_screen():
    """Clears the terminal screen smoothly."""
    if sys.platform == "win32":
        os.system("cls")
    else:
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def print_banner(W=None):
    """Renders the cyan hacker-style header banner adaptively to window width."""
    if W is None:
        W = get_terminal_width()
    inner = W - 2

    top = f"{C_CYAN}╔" + ("═" * inner) + f"╗{C_RESET}"
    bot = f"{C_CYAN}╚" + ("═" * inner) + f"╝{C_RESET}"

    t1 = "GEELY ADB UNLOCK MASTER"
    t2 = "Flyme Auto / Ecarx Service Terminal • EX5 EM-i / X80 / Universal"

    def center_line(text, color):
        v = visible_len(text)
        left = max(0, (inner - v) // 2)
        right = max(0, inner - v - left)
        return f"{C_CYAN}║{C_RESET}{' ' * left}{color}{text}{C_RESET}{' ' * right}{C_CYAN}║{C_RESET}"

    print(top)
    print(center_line(t1, C_WHITE))
    print(center_line(t2, C_GRAY))
    print(bot)


def render_diagnostic_card(state):
    """Renders the live diagnostic status card adaptively."""
    W = get_terminal_width()
    inner = W - 4

    t = state.last_test
    has_test = bool(t)
    t = t or {}

    connected = t.get("connected", state.device_state == "connected")
    serial = t.get("serial") or state.device_serial or "Not detected"
    model = t.get("model") or ("Stock Geely HU" if connected else "-")
    os_info = t.get("os_info") or t.get("firmware") or ("Android OS" if connected else "-")

    if connected:
        adb_badge = f"{C_GREEN}[ ACTIVE ]{C_RESET}"
    elif t.get("state") == "unauthorized":
        adb_badge = f"{C_YELLOW}[ PERMISSION REQUIRED ]{C_RESET}"
    else:
        adb_badge = f"{C_RED}[ NOT CONNECTED ]{C_RESET}"

    if connected and has_test:
        p_desc = t.get("parrot_status_desc")
        if t.get("parrot_locked"):
            if p_desc == "hardcoded":
                parrot_badge = f"{C_RED}[ HARDCODED (OLD) ]{C_RESET}"
            else:
                parrot_badge = f"{C_YELLOW}[ BLOCKING ]{C_RESET}"
        elif p_desc == "absent":
            parrot_badge = f"{C_GREEN}[ ABSENT ]{C_RESET}"
        elif p_desc == "disabled":
            parrot_badge = f"{C_GREEN}[ DISABLED ]{C_RESET}"
        else:
            parrot_badge = f"{C_GREEN}[ REMOVED ]{C_RESET}"

        if t.get("verifier_active"):
            verifier_badge = f"{C_YELLOW}[ ACTIVE ]{C_RESET}"
        else:
            verifier_badge = f"{C_GREEN}[ DISABLED ]{C_RESET}"
    elif connected:
        parrot_badge = f"{C_GRAY}[ NOT CHECKED ]{C_RESET}"
        verifier_badge = f"{C_GRAY}[ NOT CHECKED ]{C_RESET}"
        os_info = f"{C_GRAY}Press [3] for a test{C_RESET}"
    else:
        parrot_badge = f"{C_GRAY}[ - ]{C_RESET}"
        verifier_badge = f"{C_GRAY}[ - ]{C_RESET}"

    emu_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".emulator_state.json")
    emu_info = ""
    if os.path.isfile(emu_file):
        try:
            with open(emu_file, "r", encoding="utf-8") as f:
                ed = json.load(f)
            if ed.get("active") and time.time() - ed.get("timestamp", 0) < 15.0:
                emu_info = f"🧪 TEST EMULATOR: {ed.get('profile', '')}"
        except Exception:
            pass

    if emu_info:
        title_str = f"┌─ STATUS ({emu_info}) "
    else:
        title_str = "┌─ CONNECTION & DIAGNOSTICS STATUS "
    dash_count = max(2, W - visible_len(title_str) - 1)
    print(f"{C_CYAN}{title_str}{'─' * dash_count}┐{C_RESET}")

    if W >= 74:
        # Two-column layout
        half = inner // 2
        col1_w = half
        col2_w = inner - half

        def fit_col(text, max_w):
            if visible_len(text) <= max_w:
                return text
            plain = ANSI_REGEX.sub('', text)
            if len(plain) > max_w - 1:
                plain = plain[:max(1, max_w - 4)] + "..."
            return plain

        l1_c1 = fit_col(f"ADB link:     {adb_badge}", col1_w - 1)
        l1_c2 = fit_col(f"Serial:    {C_WHITE}{serial}{C_RESET}", col2_w - 1)
        pad1 = " " * max(0, col1_w - visible_len(l1_c1))
        pad2 = " " * max(0, col2_w - visible_len(l1_c2))
        print(f"{C_CYAN}│{C_RESET} {l1_c1}{pad1}{l1_c2}{pad2} {C_CYAN}│{C_RESET}")

        l2_c1 = fit_col(f"HU model:     {C_WHITE}{model}{C_RESET}", col1_w - 1)
        l2_c2 = fit_col(f"HU OS:       {C_CYAN}{os_info}{C_RESET}", col2_w - 1)
        pad1 = " " * max(0, col1_w - visible_len(l2_c1))
        pad2 = " " * max(0, col2_w - visible_len(l2_c2))
        print(f"{C_CYAN}│{C_RESET} {l2_c1}{pad1}{l2_c2}{pad2} {C_CYAN}│{C_RESET}")

        l3_c1 = fit_col(f"Parrot prot: {parrot_badge}", col1_w - 1)
        l3_c2 = fit_col(f"Verifier: {verifier_badge}", col2_w - 1)
        pad1 = " " * max(0, col1_w - visible_len(l3_c1))
        pad2 = " " * max(0, col2_w - visible_len(l3_c2))
        print(f"{C_CYAN}│{C_RESET} {l3_c1}{pad1}{l3_c2}{pad2} {C_CYAN}│{C_RESET}")
    else:
        # Stacked layout for compact terminal
        def print_single(text):
            p = pad_box_line(text, inner)
            print(f"{C_CYAN}│{C_RESET} {p} {C_CYAN}│{C_RESET}")

        print_single(f"ADB link:     {adb_badge}")
        print_single(f"Serial:      {C_WHITE}{serial}{C_RESET}")
        print_single(f"HU model:    {C_WHITE}{model}{C_RESET}")
        print_single(f"HU OS:       {C_CYAN}{os_info}{C_RESET}")
        print_single(f"Parrot prot: {parrot_badge}")
        print_single(f"Verifier:    {verifier_badge}")

    # 4-stage transparent Roadmap
    prot_ok = connected and has_test and (not t.get("parrot_locked")) and (not t.get("verifier_active"))
    tog_ok = connected and has_test and bool(t.get("toggle_installed"))
    all_ok = connected and has_test and (not t.get("needs_unlock", True))
    s1 = f"{C_GREEN}[✓] USB/ADB{C_RESET}" if connected else f"{C_YELLOW}[●] USB/ADB{C_RESET}"
    s2 = f"{C_GREEN}[✓] Protection removed{C_RESET}" if prot_ok else (f"{C_YELLOW}[●] Protection removed{C_RESET}" if connected else f"{C_GRAY}[ ] Protection removed{C_RESET}")
    s3 = f"{C_GREEN}[✓] ADB-Toggle{C_RESET}" if tog_ok else (f"{C_YELLOW}[●] ADB-Toggle{C_RESET}" if prot_ok else f"{C_GRAY}[ ] ADB-Toggle{C_RESET}")
    s4 = f"{C_GREEN}[✓] Done{C_RESET}" if all_ok else f"{C_GRAY}[ ] Done{C_RESET}"
    roadmap_line = f"Stage: {s1} -> {s2} -> {s3} -> {s4}"
    print(f"{C_CYAN}├{'─' * (W - 2)}┤{C_RESET}")
    p_rm = pad_box_line(roadmap_line, inner)
    print(f"{C_CYAN}│{C_RESET} {p_rm} {C_CYAN}│{C_RESET}")

    print(f"{C_CYAN}└{'─' * (W - 2)}┘{C_RESET}")


def render_menu(state, classic_mode=False):
    """Renders the smart hybrid action menu (or classic manual menu)."""
    W = get_terminal_width()
    inner = W - 4

    t = state.last_test or {}
    connected = t.get("connected", state.device_state == "connected")
    needs_unlock = t.get("needs_unlock", True)

    if classic_mode:
        title_str = "┌─ CLASSIC MENU (MANUAL MODE) "
    elif connected and needs_unlock:
        title_str = "┌─ SMART MENU (ADB ONLINE — UNLOCK REQUIRED) "
    elif connected:
        title_str = "┌─ SMART MENU (HU FULLY READY!) "
    else:
        title_str = "┌─ SMART MENU (VEHICLE NOT CONNECTED) "
    dash_count = max(2, W - visible_len(title_str) - 1)
    print(f"{C_CYAN}{title_str}{'─' * dash_count}┐{C_RESET}")

    def print_menu_item(text):
        p = pad_box_line(text, inner)
        print(f"{C_CYAN}│{C_RESET} {p} {C_CYAN}│{C_RESET}")

    sound_badge = f"{C_GREEN}[ON]{C_RESET}" if is_sound_enabled() else f"{C_GRAY}[OFF]{C_RESET}"

    if classic_mode:
        print_menu_item(f"{C_GREEN}{C_BOLD}[1] Open ADB from scratch (Jumper + HU reset + Remove protection + Toggle){C_RESET}")
        if connected and needs_unlock:
            print_menu_item(f"{C_YELLOW}{C_BOLD}[2] Remove protection after dealer update (+ Install ADB-Toggle switcher){C_RESET}")
        else:
            print_menu_item(f"{C_WHITE}[2]{C_RESET} Remove protection after dealer update (+ Install ADB-Toggle switcher)")
        print_menu_item(f"{C_WHITE}[3]{C_RESET} Check HU status (Connection diagnostics and lock state)")
        print_menu_item(f"{C_GREEN}{C_BOLD}[4] Open GeelyTune in browser (HU tweaks and assistant){C_RESET}")
        print_menu_item(f"{C_WHITE}[5]{C_RESET} Open EX5 Apps store (@wingus — checkbox queue and auto-install)")
        print_menu_item(f"{C_WHITE}[6]{C_RESET} Restart ADB service (Clean up hung processes)")
        print_menu_item(f"{C_WHITE}[7]{C_RESET} Sound effects: {sound_badge}")
        print_menu_item(f"{C_YELLOW}[8]{C_RESET} Help: What does the program do? (In simple words)")
        if t.get("parrot_status_desc") == "hardcoded":
            print_menu_item(f"{C_YELLOW}{C_BOLD}[T] Install APK via Parrot Trust (for early firmware < 2.1.4.5){C_RESET}")
        else:
            print_menu_item(f"{C_GRAY}[T] Install APK via Parrot Trust (only for early firmware < 2.1.4.5){C_RESET}")
        print_menu_item(f"{C_CYAN}[M] Back to smart adaptive menu{C_RESET}   {C_GRAY}[0] Exit{C_RESET}")
    elif connected and needs_unlock:
        print_menu_item(f"{C_GREEN}{C_BOLD}[Enter / 1] Finish configuration automatically (Remove protection + Install ADB-Toggle){C_RESET}")
        print_menu_item(f"{C_WHITE}[2]{C_RESET} Check HU status (Connection diagnostics and locks)")
        print_menu_item(f"{C_WHITE}[3]{C_RESET} Restart ADB service / reconnect USB")
        print_menu_item(f"{C_WHITE}[4]{C_RESET} Open GeelyTune in browser {C_GRAY}(it will remove protection itself first){C_RESET}")
        print_menu_item(f"{C_WHITE}[5]{C_RESET} Open EX5 Apps store {C_GRAY}(it will remove protection itself first){C_RESET}")
        print_menu_item(f"{C_CYAN}[M] All items manually{C_RESET}  |  [7] Sound: {sound_badge}  |  [8] Help  |  {C_GRAY}[0] Exit{C_RESET}")
    elif connected:
        print_menu_item(f"{C_GREEN}{C_BOLD}[Enter / 1] Open GeelyTune in browser (HU tweaks and assistant){C_RESET}")
        print_menu_item(f"{C_CYAN}{C_BOLD}[2] Open EX5 Apps store (checkbox queue and auto-install){C_RESET}")
        print_menu_item(f"{C_WHITE}[3]{C_RESET} Check HU status (Connection diagnostics and locks)")
        print_menu_item(f"{C_WHITE}[6]{C_RESET} Restart ADB service")
        print_menu_item(f"{C_CYAN}[M] All items manually{C_RESET}  |  [7] Sound: {sound_badge}  |  [8] Help  |  {C_GRAY}[0] Exit{C_RESET}")
    else:
        print_menu_item(f"{C_GREEN}{C_BOLD}[1] First time — port factory-closed (Jumper + Reset + Setup){C_RESET}")
        print_menu_item(f"{C_YELLOW}{C_BOLD}[2] ADB already opened earlier / after dealer — find USB (Waiting for cable){C_RESET}")
        print_menu_item(f"    {C_GRAY}(Make sure Toggle/GT is not in 'Storage/Flash drive' mode){C_RESET}")
        print_menu_item(f"{C_WHITE}[3]{C_RESET} Restart ADB service and search for the car again")
        print_menu_item(f"{C_WHITE}[5]{C_RESET} Open EX5 Apps store {C_GRAY}(browse catalog / prepare queue){C_RESET}")
        print_menu_item(f"{C_CYAN}[M] All items manually{C_RESET}  |  [7] Sound: {sound_badge}  |  [8] Help  |  {C_GRAY}[0] Exit{C_RESET}")

    print(f"{C_CYAN}└{'─' * (W - 2)}┘{C_RESET}")


def render_recent_logs(state, count=5):
    """Prints recent log entries with responsive multi-line word-wrapping."""
    W = get_terminal_width()
    inner = W - 4

    title_str = "┌─ MESSAGE LOG "
    dash_count = max(2, W - visible_len(title_str) - 1)
    print(f"{C_CYAN}{title_str}{'─' * dash_count}┐{C_RESET}")

    recent = state.logs[-count:] if state.logs else []
    if not recent:
        p = pad_box_line(f"{C_GRAY}Log is empty. Choose an action in the menu above.{C_RESET}", inner)
        print(f"{C_CYAN}│{C_RESET} {p} {C_CYAN}│{C_RESET}")
    else:
        for entry in recent:
            level = entry.get("level", "info")
            color = {
                "cmd": C_CYAN,
                "success": C_GREEN,
                "warning": C_YELLOW,
                "error": C_RED,
                "info": C_WHITE
            }.get(level, C_WHITE)

            raw_text = entry.get("formatted", entry.get("text", ""))
            clean_text = ANSI_REGEX.sub('', raw_text)

            # Responsive word wrapping inside box
            wrapped_lines = textwrap.wrap(clean_text, width=inner, subsequent_indent="   ")
            for sub_line in wrapped_lines:
                colored_sub = f"{color}{sub_line}{C_RESET}"
                p = pad_box_line(colored_sub, inner)
                print(f"{C_CYAN}│{C_RESET} {p} {C_CYAN}│{C_RESET}")

    print(f"{C_CYAN}└{'─' * (W - 2)}┘{C_RESET}")


def print_error_card(err):
    """Renders a structured, clear diagnostic error card with actionable advice."""
    W = get_terminal_width()
    inner = W - 4

    title_str = "┌─ DIAGNOSTICS AND FAILURE CAUSE "
    dash_count = max(2, W - visible_len(title_str) - 1)
    print(f"\n{C_RED}{title_str}{'─' * dash_count}┐{C_RESET}")

    def print_line(styled_text):
        p = pad_box_line(styled_text, inner)
        print(f"{C_RED}│{C_RESET} {p} {C_RED}│{C_RESET}")

    def print_empty():
        print(f"{C_RED}│{C_RESET} {' ' * inner} {C_RED}│{C_RESET}")

    # Title
    title = err.get("title", "Operation failed")
    print_line(f"{C_RED}{C_BOLD}[!] FAILURE: {title}{C_RESET}")
    print(f"{C_RED}├{'─' * (W - 2)}┤{C_RESET}")

    # Reason
    reason = err.get("reason", "")
    if reason:
        print_line(f"{C_YELLOW}{C_BOLD}• The problem in simple words:{C_RESET}")
        for r_line in textwrap.wrap(reason, width=inner - 4):
            print_line(f"  {r_line}")
        print_empty()

    # Steps
    steps = err.get("steps", [])
    if steps:
        print_line(f"{C_GREEN}{C_BOLD}• What to do step by step:{C_RESET}")
        for i, step in enumerate(steps, 1):
            wrapped = textwrap.wrap(f"{i}. {step}", width=inner - 4, subsequent_indent="   ")
            for s_line in wrapped:
                print_line(f"  {s_line}")
        print_empty()

    # Technical ADB details (if available and different from title and reason)
    raw = err.get("raw", "")
    if raw and raw.strip() not in [title.strip(), reason.strip()]:
        print_line(f"{C_GRAY}• Technical error code (for reference):{C_RESET}")
        clean_raw = ANSI_REGEX.sub('', str(raw)).strip()
        for raw_line in clean_raw.splitlines()[:2]:
            for w_r in textwrap.wrap(raw_line, width=inner - 4):
                print_line(f"  {C_GRAY}{w_r}{C_RESET}")

    print(f"{C_RED}└{'─' * (W - 2)}┘{C_RESET}")


def run_interactive_task(state, task_fn, title="Executing operation"):
    """Runs a background task while streaming live logs and an animated spinner adaptively."""
    clear_screen()
    print_banner()
    W = get_terminal_width()

    print(f"\n{C_CYAN}{C_BOLD}[*] {title.upper()}{C_RESET}")
    print(f"{C_GRAY}Press Ctrl+C to interrupt if necessary.{C_RESET}\n")

    state.stop_worker = False
    state.status = "running"
    state.last_error_details = None
    worker_finished = threading.Event()
    play_sound("step")

    def runner():
        try:
            task_fn()
        except Exception as e:
            state.log(f"Exception in process: {e}", "error")
        finally:
            worker_finished.set()

    t = threading.Thread(target=runner, daemon=True)
    t.start()

    spinner_frames = ["-", "\\", "|", "/"]
    idx = 0
    last_log_count = len(state.logs)

    try:
        while not worker_finished.is_set():
            # Check for new logs
            current_len = len(state.logs)
            if current_len > last_log_count:
                # Clear active spinner line before printing logs
                if sys.stdout.isatty():
                    sys.stdout.write("\r" + (" " * (W + 2)) + "\r")
                    sys.stdout.flush()
                for entry in state.logs[last_log_count:current_len]:
                    lvl = entry.get("level", "info")
                    col = {
                        "cmd": C_CYAN,
                        "success": C_GREEN,
                        "warning": C_YELLOW,
                        "error": C_RED,
                        "info": C_WHITE
                    }.get(lvl, C_WHITE)

                    raw_text = entry.get('formatted', entry.get('text', ''))
                    clean_text = ANSI_REGEX.sub('', raw_text)
                    for wrapped_line in textwrap.wrap(clean_text, width=max(40, W - 4), subsequent_indent="   "):
                        print(f" {col}{wrapped_line}{C_RESET}")
                last_log_count = current_len

            if sys.stdout.isatty():
                frame = spinner_frames[idx % len(spinner_frames)]
                status_text = state.status_message[:max(10, W - 14)]
                spinner_line = f" {C_CYAN}[{frame}]{C_RESET} {C_GRAY}{status_text}{C_RESET}"
                padding = " " * max(0, W - 2 - visible_len(spinner_line))
                sys.stdout.write(f"\r{spinner_line}{padding}\r")
                sys.stdout.flush()

            # Soft, musical sonar progress beacon every ~2.5 seconds (25 ticks * 0.1s)
            if idx > 0 and idx % 25 == 0:
                play_sound("radar")

            idx += 1
            time.sleep(0.1)

        # Clear spinner line completely
        if sys.stdout.isatty():
            sys.stdout.write("\r" + (" " * (W + 2)) + "\r")
            sys.stdout.flush()

        # Print remaining logs
        current_len = len(state.logs)
        if current_len > last_log_count:
            for entry in state.logs[last_log_count:current_len]:
                lvl = entry.get("level", "info")
                col = {
                    "cmd": C_CYAN,
                    "success": C_GREEN,
                    "warning": C_YELLOW,
                    "error": C_RED,
                    "info": C_WHITE
                }.get(lvl, C_WHITE)

                raw_text = entry.get('formatted', entry.get('text', ''))
                clean_text = ANSI_REGEX.sub('', raw_text)
                for wrapped_line in textwrap.wrap(clean_text, width=max(40, W - 4), subsequent_indent="   "):
                    print(f" {col}{wrapped_line}{C_RESET}")

        if state.status == "success":
            play_sound("success")
            print(f"\n{C_GREEN}{C_BOLD}[OK] OPERATION COMPLETED SUCCESSFULLY!{C_RESET}")
        elif state.status == "error":
            play_sound("error")
            err = getattr(state, "last_error_details", None)
            if err:
                print_error_card(err)
            else:
                title = state.status_message
                print(f"\n{C_RED}{C_BOLD}[!] AN ERROR OCCURRED: {title}{C_RESET}")

    except KeyboardInterrupt:
        state.stop_worker = True
        play_sound("step")
        print(f"\n\n{C_YELLOW}[!] Operation interrupted by user.{C_RESET}")

    print()
    try:
        input(f"{C_CYAN}Press Enter to return to the menu...{C_RESET}")
    except (KeyboardInterrupt, EOFError):
        pass


def render_firmware_version_table(W=None):
    """Renders the community firmware identification table (by @icmprequest / Dmitry L)."""
    if W is None:
        W = get_terminal_width()
    inner = W - 4

    t = "┌─ [T1.0.0 MASK] HOW TO IDENTIFY FIRMWARE BEFORE DISASSEMBLY (Dmitry L / @icmprequest) "
    dash = max(2, W - visible_len(t) - 1)
    print(f"\n{C_CYAN}{t}{'─' * dash}┐{C_RESET}")

    def row(styled_text):
        p = pad_box_line(styled_text, inner)
        print(f"{C_CYAN}│{C_RESET} {p} {C_CYAN}│{C_RESET}")

    def wrap_row(text, color=C_WHITE):
        clean = ANSI_REGEX.sub('', text)
        for wl in textwrap.wrap(clean, width=inner, subsequent_indent="  "):
            row(f"{color}{wl}{C_RESET}")

    wrap_row("HU settings everywhere say 'T1.0.0', but the exact branch is visible from the build string in 'Settings' and the icons:", C_WHITE)

    if W >= 102:
        c1, c2 = 16, 21
        c3 = inner - c1 - c2 - 6  # separators " | "
        sep_top = f"{C_CYAN}├{'─' * (c1 + 2)}┬{'─' * (c2 + 2)}┬{'─' * (c3 + 2)}┤{C_RESET}"
        sep_mid = f"{C_CYAN}├{'─' * (c1 + 2)}┼{'─' * (c2 + 2)}┼{'─' * (c3 + 2)}┤{C_RESET}"
        sep_bot = f"{C_CYAN}├{'─' * (c1 + 2)}┴{'─' * (c2 + 2)}┴{'─' * (c3 + 2)}┤{C_RESET}"

        def tbl_row(col1, col2, col3, col_color=C_WHITE):
            p1 = pad_box_line(f"{col_color}{col1}{C_RESET}", c1)
            p2 = pad_box_line(f"{C_WHITE}{col2}{C_RESET}", c2)
            p3 = pad_box_line(f"{col_color}{col3}{C_RESET}", c3)
            print(f"{C_CYAN}│{C_RESET} {p1} {C_CYAN}│{C_RESET} {p2} {C_CYAN}│{C_RESET} {p3} {C_CYAN}│{C_RESET}")

        print(sep_top)
        tbl_row("Version", "In HU 'Settings'", "Jumper, signs and APK install", C_CYAN + C_BOLD)
        print(sep_mid)
        tbl_row("2.1.3.1–2.1.3.3", "v26.02.12.4033", "Jumper: YES  | Needs [T] Parrot Trust (Wingus error)", C_YELLOW)
        tbl_row("2.1.3.4", "v26.03.17.4060.RC6", "Jumper: YES  | Voice fixed, needs [T] for APKs", C_YELLOW)
        tbl_row("2.1.4", "v26.04.17.4200.RC7", "Jumper: YES  | April/May 2026", C_GREEN)
        tbl_row("2.1.4.1", "V26.05.11.4105.RC8", "Jumper: YES  | Heating icons appeared in bottom bar", C_GREEN)
        tbl_row("2.1.4.2", "V26.06.16.4247.RC9", "Jumper: YES  | Wingus store without cert issues", C_GREEN)
        tbl_row("2.1.4.5–2.1.4.6", "v26.07.16.4445.RC10", "Jumper: YES  | Engineering menu closed via dial pad", C_GREEN)
        tbl_row("2.2.0 (from 03.11)", "v26.09.20.4843.RC11", "Jumper: NO | Root and jumper CLOSED! (@eucsoft)", C_RED)
        print(sep_bot)
    else:
        print(f"{C_CYAN}├{'─' * (W - 2)}┤{C_RESET}")
        wrap_row("• 2.1.3.1–2.1.3.3 (v26.02.12.4033)     — Jumper: YES | Needs [T] Parrot Trust", C_YELLOW)
        wrap_row("• 2.1.3.4         (v26.03.17.4060.RC6) — Jumper: YES | Voice OK, needs [T]", C_YELLOW)
        wrap_row("• 2.1.4           (v26.04.17.4200.RC7) — Jumper: YES | April/May 2026", C_GREEN)
        wrap_row("• 2.1.4.1         (V26.05.11.4105.RC8) — Jumper: YES | Heating icons in bar", C_GREEN)
        wrap_row("• 2.1.4.2         (V26.06.16.4247.RC9) — Jumper: YES | Wingus without cert", C_GREEN)
        wrap_row("• 2.1.4.5–2.1.4.6 (v26.07.16.4445.RC10)— Jumper: YES | Engineering menu closed", C_GREEN)
        wrap_row("• 2.2.0           (v26.09.20.4843.RC11)— Jumper: NO! Root/jumper CLOSED (@eucsoft)", C_RED)
        print(f"{C_CYAN}├{'─' * (W - 2)}┤{C_RESET}")

    wrap_row("[!] IMPORTANT FOR BELGEE X80: on 2.2.0 (RC11) the speed limiter exists on EX5 EM-i, but NOT on Belgee X80!", C_YELLOW)
    wrap_row("    So always check build string v26.09.20.4843.RC11 in Settings — don't disassemble the cabin on it!", C_RED)
    wrap_row("    Also 2.2.0 added a store and navigator, but they may disappear from the app list.", C_GRAY)
    wrap_row("Thanks for the version table: Dmitry L (@icmprequest)", C_CYAN)
    print(f"{C_CYAN}└{'─' * (W - 2)}┘{C_RESET}")


def render_help_screen():
    """Renders a friendly, easy-to-understand explanation of what the program does with the car."""
    clear_screen()
    print_banner()
    W = get_terminal_width()
    inner = W - 4

    def box_title(title):
        t = f"┌─ {title} "
        dash = max(2, W - visible_len(t) - 1)
        print(f"\n{C_CYAN}{t}{'─' * dash}┐{C_RESET}")

    def box_line(text, color=C_WHITE):
        clean = ANSI_REGEX.sub('', text)
        for line in textwrap.wrap(clean, width=inner, subsequent_indent="  "):
            p = pad_box_line(f"{color}{line}{C_RESET}", inner)
            print(f"{C_CYAN}│{C_RESET} {p} {C_CYAN}│{C_RESET}")

    def box_bottom():
        print(f"{C_CYAN}└{'─' * (W - 2)}┘{C_RESET}")

    box_title("[1] THE POINT OF THE PROGRAM: WHAT DO WE DO TO THE CAR?")
    box_line("The Geely multimedia screen is an ordinary Android tablet. But from the factory", C_WHITE)
    box_line("it's locked in a 'armored safe':", C_WHITE)
    box_line(" 1. The USB connector is blocked: the laptop cable can't see it.", C_YELLOW)
    box_line(" 2. Your own apps (Yandex Navigator, YouTube) can't be installed — two 'guards' stand watch.", C_YELLOW)
    box_line(" 3. Any temporary changes are reset when the car restarts.", C_YELLOW)
    box_line("Our program is a safe digital key that configures everything.", C_GREEN)
    box_bottom()

    render_firmware_version_table(W)

    box_title("[!] WHAT'S THE DIFFERENCE: ITEM 1 OR ITEM 2?")
    box_line("• Item [1] — Open ADB from scratch (port factory-closed):", C_GREEN)
    box_line("  If the car is new and the laptop can't see the HU over cable. Jumper and HU reset needed.", C_WHITE)
    box_line("  The program itself will open permanent ADB, remove protection and install the ADB-Toggle switcher.", C_GREEN)
    box_line("  (Works on firmware up to 2.2.0 — where there's no 'Speed limit' in the menu).", C_CYAN)
    box_line("• Item [2] — Removing protection after dealer update (+ ADB-Toggle switcher):", C_YELLOW)
    box_line("  IMPORTANT: Item [2] does NOT open a closed ADB port! It's needed if the cable ALREADY sees the HU", C_RED)
    box_line("  (opened earlier, or updated at a dealer with ADB on and the toggle got erased).", C_WHITE)
    box_line("  Jumper and reset NOT needed: the script itself will remove all protections and restore the ADB-Toggle switcher.", C_GREEN)
    box_bottom()

    print()
    try:
        input(f"{C_CYAN}Page 1/2 — Press Enter to continue (Steps 1–3 and Memo)...{C_RESET}")
    except (KeyboardInterrupt, EOFError):
        return
    clear_screen()
    print_banner()

    box_title("[STEP 1] OPENING SERVICE CONNECTION (ADB)")
    box_line("• Why a jumper? The factory left engineers a secret backdoor. When two contacts", C_WHITE)
    box_line("  are shorted, the tablet thinks: 'I'm at service, need to open the service port'.", C_WHITE)
    box_line("• Why a factory reset? During restore to factory settings (in the car menu)", C_WHITE)
    box_line("  the tablet reboots and opens a service window for exactly 20 seconds.", C_WHITE)
    box_line("• What does the program do? The computer catches these 20 seconds and instantly sends", C_CYAN)
    box_line("  the VHAL fixation command: 'Enable permanent ADB!'. The tablet saves the flag.", C_CYAN)
    box_line("  IMPORTANT: don't remove the jumper until the very end! Only AFTER GeelyTune and tweaks", C_YELLOW)
    box_line("  switch off power via HU menu (wait 1 min for screen to go dark) and remove it.", C_GREEN)
    box_line("  (Car power during setup is turned on by briefly pressing the brake pedal).", C_WHITE)
    box_bottom()

    box_title("[STEP 2] PUTTING TO SLEEP THE 'GUARDS' THAT BLOCK INSTALLATION")
    box_line("1. The 'Parrot' guard on 2.1.4.5 checked Geely factory digital signatures.", C_WHITE)
    box_line("   If no signature — it threw out the APK. We switch app_verify=false.", C_CYAN)
    box_line("   On firmware 2.2.0 and after GMC Parrot is already removed by the manufacturer, but", C_GREEN)
    box_line("   opening system partitions and safe cleanup of old scratch layers is required.", C_GREEN)
    box_line("2. The 'AutoInstallVerifier' guard — a system robot blocking APK installation.", C_WHITE)
    box_line("   The program disables this robot for all HU user profiles.", C_GREEN)
    box_bottom()

    box_title("[STEP 3] TOGGLE (ADB TOGGLE), GEELYTUNE TWEAKS AND APPS")
    box_line("• An ADB Toggle switcher is installed on the HU screen: in one click you can switch", C_WHITE)
    box_line("  the connector between a regular flash drive with music and a debug cable.", C_WHITE)
    box_line("• GeelyTune opens for installing the HU assistant and convenient interface tweaks.", C_CYAN)
    box_line("  On 2.1.3 when warned, press 'Allow GeelyTune on this firmware' on the site.", C_YELLOW)
    box_line("• Apps on 2.1.4.5+ and 2.2.0 install freely from https://ex5app.wingie.ru/ (author @wingus).", C_GREEN)
    box_line("  On branch 2.1.3 the store doesn't support signing — install any APKs via item [T] in our program.", C_YELLOW)
    box_bottom()

    box_title("[MEMO] DEALER VISIT RULES AND UPDATES BEFORE 2.2.0")
    box_line("1. DON'T do a factory reset without urgent need (especially if 'Storage' mode is on)!", C_RED)
    box_line("   Before reset/dealer visit ALWAYS turn on 'Debugging' in GT or 'USB: ADB' in the toggle!", C_YELLOW)
    box_line("   If during reset or flashing to 2.2.0 the port is switched to 'Storage' — ADB closes forever!", C_RED)
    box_line("2. BEFORE updating to 2.2.0 delete GeelyTune components (in the GeelyTune menu).", C_YELLOW)
    box_line("   This prevents conflict of old overlays with the new firmware.", C_WHITE)
    box_line("3. Owners of custom GMC firmware:", C_YELLOW)
    box_line("   Update from GMC authors or ask the dealer to remove it, otherwise ADB will break.", C_WHITE)
    box_line("4. AFTER a dealer update before 2.2.0 / GMC — RUN Item [2] of our program IMMEDIATELY!", C_GREEN)
    box_line("   Item [2] is the official GeelyTune adaptation script + ADB-Toggle restoration.", C_CYAN)
    box_line("   It moves old layers aside in scratch, removes locks and reinstalls the toggle.", C_GREEN)
    box_bottom()

    box_title("[SECURITY] WHAT ABOUT THE CAR AND TABLET?")
    box_line("• We do NOT touch engine, brakes, steering or airbag firmware.", C_WHITE)
    box_line("• System partitions are protected: changes are applied via a virtual layer (overlay).", C_WHITE)
    box_line("• Factory files are not overwritten; old temporary layers are safely isolated.", C_WHITE)
    box_line("• European versions (e245_eu) are detected programmatically and protected from extra reboots.", C_WHITE)
    box_bottom()

    box_title("[ABOUT THE BUILD AUTHOR AND PROJECT HISTORY (@leonkil318)]")
    box_line("• To be clear right away: I am not the author of these scripts. Over the entire", C_WHITE)
    box_line("  existence of our ADB branch quite a few scripts and developments have accumulated.", C_WHITE)
    box_line("  I just gathered them together, added built-in ADB and wrapped it in a convenient", C_WHITE)
    box_line("  console shell.", C_WHITE)
    box_line("• All error messages are translated into human-readable English.", C_CYAN)
    box_line("• The program exits correctly via item [0] of the Menu or Ctrl+C key combination.", C_WHITE)
    box_line("• If you have constructive suggestions or remarks — write to @leonkil318.", C_GREEN)
    box_bottom()

    print()
    try:
        input(f"{C_CYAN}Press Enter to go to the application main menu...{C_RESET}")
    except (KeyboardInterrupt, EOFError):
        pass


def scroll_to_top():
    """Scrolls the Windows console viewport to the top (0, 0) so the first line is visible."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        hOut = kernel32.CreateFileW("CONOUT$", 0x80000000 | 0x40000000, 3, None, 3, 0, None)
        if hOut != -1:
            class CONSOLE_SCREEN_BUFFER_INFO(ctypes.Structure):
                _fields_ = [
                    ('dwSize_X', ctypes.c_short), ('dwSize_Y', ctypes.c_short),
                    ('dwCursorPosition_X', ctypes.c_short), ('dwCursorPosition_Y', ctypes.c_short),
                    ('wAttributes', ctypes.c_ushort),
                    ('srWindow_Left', ctypes.c_short), ('srWindow_Top', ctypes.c_short),
                    ('srWindow_Right', ctypes.c_short), ('srWindow_Bottom', ctypes.c_short),
                    ('dwMaximumWindowSize_X', ctypes.c_short), ('dwMaximumWindowSize_Y', ctypes.c_short),
                ]
            class SMALL_RECT(ctypes.Structure):
                _fields_ = [('Left', ctypes.c_short), ('Top', ctypes.c_short),
                            ('Right', ctypes.c_short), ('Bottom', ctypes.c_short)]

            csbi = CONSOLE_SCREEN_BUFFER_INFO()
            if kernel32.GetConsoleScreenBufferInfo(hOut, ctypes.byref(csbi)):
                w = csbi.srWindow_Right - csbi.srWindow_Left
                h = csbi.srWindow_Bottom - csbi.srWindow_Top
                rect = SMALL_RECT(0, 0, w, h)
                kernel32.SetConsoleWindowInfo(hOut, True, ctypes.byref(rect))
            kernel32.CloseHandle(hOut)
    except Exception:
        pass


def render_author_disclaimer(W=None):
    """Renders author's note and disclaimer before program start with full original text and aligned borders."""
    if W is None:
        W = get_terminal_width()
    inner = W - 4

    def box_title(title):
        t = f"┌─ {title} "
        dash = max(2, W - visible_len(t) - 1)
        print(f"{C_CYAN}{t}{'─' * dash}┐{C_RESET}")

    def box_line(text, color=C_WHITE):
        clean = ANSI_REGEX.sub('', text)
        if not clean:
            p = " " * inner
            print(f"{C_CYAN}│{C_RESET} {p} {C_CYAN}│{C_RESET}")
            return
        for line in textwrap.wrap(clean, width=inner, subsequent_indent="  "):
            p = pad_box_line(f"{color}{line}{C_RESET}", inner)
            print(f"{C_CYAN}│{C_RESET} {p} {C_CYAN}│{C_RESET}")

    def box_bottom():
        print(f"{C_CYAN}└{'─' * (W - 2)}┘{C_RESET}")

    box_title("IMPORTANT MESSAGE FROM THE BUILD AUTHOR (@leonkil318)")
    box_line("To be clear right away: I am not the author of these scripts. Over the entire", C_WHITE)
    box_line("existence of our ADB branch, as different car versions appeared, quite a few", C_WHITE)
    box_line("different scripts and developments have accumulated. I just gathered them together,", C_WHITE)
    box_line("added the necessary dependencies and made a convenient tool for those who", C_WHITE)
    box_line("don't want or can't figure out the command line on their own.", C_WHITE)
    box_line("", C_WHITE)
    box_line("Essentially, I just wrapped standard ADB operations in an understandable shell, and", C_CYAN)
    box_line("error messages where necessary were translated into human-readable English,", C_CYAN)
    box_line("so it's clear what's happening and what to do next.", C_CYAN)
    box_line("", C_WHITE)
    box_line("The script was built with all necessary dependencies — nothing extra", C_WHITE)
    box_line("to download from the internet or install separately, including ADB, is required.", C_WHITE)
    box_line("No extra functionality like Fastboot in there.", C_WHITE)
    box_line("", C_WHITE)
    box_line("I see no point in covering it with checks for every possible scenario,", C_YELLOW)
    box_line("including closing CMD with the X button. This is a console application, and its", C_YELLOW)
    box_line("correct termination method was specified separately: only via item [0] of the Menu or Ctrl+C.", C_YELLOW)
    box_line("", C_WHITE)
    box_line("The script does its job. If you don't follow the specified order of work,", C_WHITE)
    box_line("incorrect process termination is entirely expected. This doesn't mean the", C_WHITE)
    box_line("tool itself needs additional checks for every possible case.", C_WHITE)
    box_line("", C_WHITE)
    box_line("If you have specific improvement suggestions or remarks about how it works —", C_GREEN)
    box_line("write. If they really make sense, I'll refine it.", C_GREEN)
    box_line("", C_WHITE)
    box_line("[!] WARNING AND DISCLAIMER:", C_RED)
    box_line("Everything you do with your car, multimedia system and electronic", C_YELLOW)
    box_line("blocks, you do ENTIRELY AT YOUR OWN RISK!", C_RED)
    box_line("Neither the author of this build (@leonkil318) nor the authors of the original scripts bear", C_YELLOW)
    box_line("any responsibility for possible consequences: loss of factory warranty,", C_YELLOW)
    box_line("HU malfunctions, freezes, bricking ('brick'), port closure or", C_YELLOW)
    box_line("any other damage to your property. If you are not sure about your actions or", C_YELLOW)
    box_line("don't understand what you're doing — close the program immediately and contact specialists.", C_YELLOW)
    box_bottom()
    scroll_to_top()


def render_exit_screen(seconds=5):
    """Displays a large, centered farewell message on exit and holds for specified seconds."""
    clear_screen()
    W = get_terminal_width()
    inner = max(40, min(W - 4, 90))

    banner_lines = [
        "",
        "★ ★ ★   PLEASANT TRIPS AND GOOD ROADS!   ★ ★ ★",
        "",
        "Take care of yourself and your Geely! May every trip bring you joy.",
        "Thank you for trust and mutual respect in the community!",
        "",
        f"Until we meet on the road again! Window closes in {seconds} sec...",
        ""
    ]

    # Vertical centering padding
    pad_top = max(1, (24 - len(banner_lines) - 4) // 2)
    sys.stdout.write("\n" * pad_top)

    # Horizontal centering of box
    margin = " " * max(0, (W - inner - 2) // 2)

    print(f"{margin}{C_GREEN}╔" + ("═" * inner) + f"╗{C_RESET}")
    for line in banner_lines:
        v = visible_len(line)
        left = max(0, (inner - v) // 2)
        right = max(0, inner - v - left)
        print(f"{margin}{C_GREEN}║{C_RESET}{' ' * left}{C_WHITE}{C_BOLD}{line}{C_RESET}{' ' * right}{C_GREEN}║{C_RESET}")
    print(f"{margin}{C_GREEN}╚" + ("═" * inner) + f"╝{C_RESET}")

    sys.stdout.flush()
    time.sleep(seconds)


def render_browser_session_screen(url, site_name, is_geelytune=False):
    """Renders a clean, structured TUI screen for GeelyTune / EX5 Apps WebUSB browser sessions."""
    clear_screen()
    W = get_terminal_width()
    print_banner(W)
    inner = W - 4

    def box_top(title_text, color=C_CYAN):
        t_str = f"┌─ {title_text} "
        dash = max(2, W - visible_len(t_str) - 1)
        print(f"{color}{t_str}{'─' * dash}┐{C_RESET}")

    def box_row(text, border_color=C_CYAN):
        p = pad_box_line(text, inner)
        print(f"{border_color}│{C_RESET} {p} {border_color}│{C_RESET}")

    def box_wrap(text, color=C_WHITE, border_color=C_CYAN, indent=""):
        if not text:
            box_row("", border_color)
            return
        for wl in textwrap.wrap(text, width=max(30, inner - 2), subsequent_indent=indent):
            box_row(f"{color}{wl}{C_RESET}", border_color)

    def box_end(color=C_CYAN):
        print(f"{color}└{'─' * (W - 2)}┘{C_RESET}\n")

    # 1. USB Port status box
    box_top(f"WEB MODE: {site_name.upper()}", C_GREEN)
    box_wrap("[OK] ADB service stopped (adb kill-server executed automatically).", C_GREEN, C_GREEN)
    box_wrap("[OK] USB port fully free and handed over to the browser (WebUSB).", C_GREEN, C_GREEN)
    box_wrap(f"Address: {url}", C_CYAN, C_GREEN)
    box_end(C_GREEN)

    # 2. Step-by-step instruction tailored to GeelyTune or EX5 Apps
    if is_geelytune:
        box_top("GEELYTUNE INSTALLATION INSTRUCTIONS FOR THE VEHICLE", C_CYAN)
        box_wrap("1. Open the site in Chrome or Edge browser (Safari/Firefox don't support WebUSB).", C_WHITE, C_CYAN, "   ")
        box_wrap("2. Turn on the car (if the HU screen is asleep — briefly press the brake pedal).", C_WHITE, C_CYAN, "   ")
        box_wrap("3. On the page press the blue 'Connect vehicle' button and choose the HU in the browser window.", C_CYAN + C_BOLD, C_CYAN, "   ")
        box_wrap("4. Install the HU assistant and the tweaks you need right from the site interface.", C_WHITE, C_CYAN, "   ")
        box_wrap("", C_WHITE, C_CYAN)
        box_wrap("For early firmware (< 2.1.4.5): if a red window appears, press 'Allow GeelyTune on this firmware' -> 'Try again' on the site.", C_YELLOW, C_CYAN, "   ")
        box_end(C_CYAN)

        box_top("IMPORTANT JUMPER REMOVAL RULE (IF YOU OPENED FROM SCRATCH)", C_YELLOW)
        box_wrap("If you opened ADB via item [1] — the service jumper is still in the connector.", C_WHITE, C_YELLOW)
        box_wrap("ONLY AFTER installing GeelyTune and all needed tweaks:", C_GREEN + C_BOLD, C_YELLOW)
        box_wrap("  1) Switch off the car's power via the HU screen menu ('Power off').", C_WHITE, C_YELLOW, "     ")
        box_wrap("  2) Wait 1 minute until the screen fully goes dark and blocks are unpowered.", C_WHITE, C_YELLOW, "     ")
        box_wrap("  3. Carefully remove the jumper from the connector and reassemble the panel.", C_WHITE, C_YELLOW, "     ")
        box_end(C_YELLOW)
    else:
        box_top("EX5 APPS CATALOG INSTRUCTIONS (@WINGUS)", C_CYAN)
        box_wrap("1. Open the site in Chrome or Edge browser and press the connect-to-car button.", C_WHITE, C_CYAN, "   ")
        box_wrap("2. Make sure the car's power is on (if asleep — press the brake pedal).", C_WHITE, C_CYAN, "   ")
        box_wrap("3. Choose needed apps and install them right from the browser.", C_WHITE, C_CYAN, "   ")
        box_wrap("", C_WHITE, C_CYAN)
        box_wrap("For early firmware (< 2.1.4.5): on a Parrot signature error download the APK to your PC and install it via item [T] of our menu.", C_YELLOW, C_CYAN, "   ")
        box_end(C_CYAN)

    # 3. Return instructions
    box_top("NEXT ACTIONS", C_GRAY)
    box_wrap("1. Press [1] to open the site in the browser (USB port is already free for WebUSB).", C_WHITE, C_GRAY)
    box_wrap("2. After finishing work on the site CLOSE the browser tab (or press 'Disconnect') and press [2] to return to the menu and reclaim ADB.", C_WHITE, C_GRAY)
    box_end(C_GRAY)
    scroll_to_top()