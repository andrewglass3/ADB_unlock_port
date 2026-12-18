"""
Geely ADB Unlock Master - Core Engine
Handles all device discovery, ADB communication, VHAL interactions,
and unlock workflows across Windows, macOS, and Linux without external dependencies.
"""

import sys
import os
import re
import json
import platform
import subprocess
import threading
import time
from sound import play_sound

# Base directories
if getattr(sys, 'frozen', False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

ROOT_DIR = os.path.dirname(BASE_DIR)
BIN_DIR = os.path.join(BASE_DIR, 'bin')

def get_resource_path(relative_path):
    """Returns absolute path to a bundled or local resource."""
    if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
        bundle_path = os.path.join(sys._MEIPASS, relative_path)
        if os.path.exists(bundle_path):
            return bundle_path
    
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        exe_path = os.path.join(exe_dir, relative_path)
        if os.path.exists(exe_path):
            return exe_path

    base_path = os.path.join(BASE_DIR, relative_path)
    if os.path.exists(base_path):
        return base_path

    return base_path


def humanize_adb_error(raw_err, context=""):
    """
    Translates raw low-level ADB errors, OS socket errors, and Android status messages
    into clear, respectful, and actionable diagnostic explanations in plain English
    with step-by-step guidance for non-IT users.
    """
    raw_str = str(raw_err or "").strip()
    raw_lower = raw_str.lower()

    # 1. Connection / Device not found / Power sleep / Feature set failure
    if any(k in raw_lower for k in [
        "no devices/emulators found", "no devices", "device not found",
        "failed to get feature set", "device 'null' not found", "error: closed",
        "device offline"
    ]):
        title = "Vehicle (head unit) not detected via USB"
        reason = "The computer cannot see the vehicle's multimedia system: the cable is not connected, the USB port was not reconnected after reboot, or ADB debugging is not yet activated."
        steps = [
            "Unplug and firmly plug in the USB cable into the car connector itself (without adapters and USB hubs).",
            "If you are setting up ADB debugging for the first time: select Item [1] in the main menu (Open ADB from scratch via jumper)."
        ]
        return title, reason, steps

    # 2. Unauthorized
    if "unauthorized" in raw_lower:
        title = "Access confirmation required on the head unit screen"
        reason = "The head unit is waiting for your confirmation to connect over USB."
        steps = [
            "Look at the central multimedia screen of the car.",
            "In the pop-up window 'Allow USB debugging?' check 'Always allow from this computer' and press 'OK'."
        ]
        return title, reason, steps

    # 3. Multiple devices
    if "more than one device" in raw_lower:
        title = "Several USB devices are connected"
        reason = "Multiple Android-mode devices are connected to the computer (e.g., your smartphone and the car cable)."
        steps = [
            "Disconnect any foreign smartphones, tablets, and external gadgets from the laptop.",
            "Leave only the USB cable going to the vehicle connected."
        ]
        return title, reason, steps

    # 4. Root / Permissions
    if any(k in raw_lower for k in ["must be root", "adbd cannot run as root", "not in root mode", "uid is not 0", "uid != 0"]):
        title = "Missing superuser (root) privileges"
        reason = "The head unit system did not grant access to the system partitions."
        steps = [
            "If you are opening ADB from scratch: make sure the jumper is inserted into the connector and a factory reset was started while the program was running.",
            "If you have firmware 2.2.0: run Item [2] in the menu (it will automatically apply root mode for GeelyTune)."
        ]
        return title, reason, steps

    # 5. Read-only filesystem / Remount failed / Permission denied
    if any(k in raw_lower for k in [
        "read-only file system", "remount failed", "read-only", "cannot copy",
        "permission denied", "operation not permitted"
    ]):
        title = "Head unit system partition is write-protected"
        reason = "The vehicle's factory protection system blocks saving files to the head unit's system memory."
        steps = [
            "Make sure the car screen is on (briefly press the brake pedal if needed).",
            "In the main menu select item [6] (Restart ADB service), then repeat the operation."
        ]
        return title, reason, steps

    # 6. Parrot certificate rejection
    if any(k in raw_lower for k in [
        "install_parse_failed_no_certificates", "install_failed_no_certificates",
        "no certificates", "parrot certificates"
    ]):
        title = "Installation blocked by Parrot protection"
        reason = "The factory Geely firmware rejected the APK installation because it has no factory digital signature."
        steps = [
            "If you have firmware 2.1.4.5+ or 2.2.0: select Item [2] in the menu (it will remove the Parrot check and allow installing any programs).",
            "If you have early firmware (before 2.1.4.5): use item [T] to add the app's key to the Parrot Trust store."
        ]
        return title, reason, steps

    # 7. Verification failure (AutoInstallVerifier)
    is_verifier_turned_off = any(neg in raw_lower for neg in [
        "disabled", "not found", "absent", "already disabled"
    ])
    if not is_verifier_turned_off and any(k in raw_lower for k in [
        "install_failed_verification_failure", "install_failed_verifier",
        "autoinstallverifier", "xsfinstallverifier"
    ]):
        title = "Installation blocked by Geely verifier"
        reason = "The head unit's built-in security robot (AutoInstallVerifier) blocks the installation of third-party programs."
        steps = [
            "Run Item [2] in the main menu: the program will automatically disable the system verifier for all profiles."
        ]
        return title, reason, steps

    # 8. Insufficient storage
    if any(k in raw_lower for k in ["install_failed_insufficient_storage", "no space left"]):
        title = "Not enough free memory on the head unit"
        reason = "The vehicle's multimedia system ran out of free disk space."
        steps = [
            "Open settings on the car screen and delete unused apps or downloaded music.",
            "Repeat the app installation."
        ]
        return title, reason, steps

    # 9. App already exists with different signature
    if any(k in raw_lower for k in ["install_failed_update_incompatible", "signatures do not match"]):
        title = "Signature conflict with a previously installed app"
        reason = "Another version of this app is already installed on the vehicle with a different digital signature."
        steps = [
            "Delete the old version of the app from the car screen.",
            "Repeat the installation."
        ]
        return title, reason, steps

    # 10. Connection broken / Timeout / USB glitch
    if any(k in raw_lower for k in [
        "timeoutexpired", "timed out", "protocol fault",
        "broken pipe", "connection reset"
    ]):
        title = "Connection to the vehicle interrupted or timed out"
        reason = "Data exchange over the USB cable was interrupted during operation (the wire came loose or the car cut power)."
        steps = [
            "Check the USB cable — contact may have come loose from vibration.",
            "Briefly press the brake pedal to resume power supply to the head unit.",
            "Repeat the operation from the menu."
        ]
        return title, reason, steps

    # 11. ADB Server / Daemon conflict on computer
    if any(k in raw_lower for k in ["cannot connect to daemon", "connection refused", "failed to start daemon", "address already in use"]):
        title = "ADB background service failure on the computer"
        reason = "The adb.exe background process hung or network port 5037 on the laptop is occupied by another program."
        steps = [
            "In the main menu select item [6] (Restart ADB service).",
            "Close any phone sync programs on the computer (Mi PC Suite, Huawei Suite) and Android emulators."
        ]
        return title, reason, steps

    # Fallback with context
    title = context or "Operation failed"
    reason = "The head unit system could not execute the command due to a lack of connection or access lockout."
    steps = [
        "Check the USB cable connection and head unit screen activity (briefly press the brake pedal).",
        "In the main menu select item [3] (Check HU status) for diagnostics."
    ]
    return title, reason, steps


class AppState:
    def __init__(self):
        self.lock = threading.Lock()
        self.os_name = platform.system().lower()  # 'windows', 'darwin', 'linux'
        self.adb_path = None
        self.adb_ready = False
        self.status = "idle"  # idle, working, success, error
        self.status_message = "Ready to work"
        self.last_error_details = None
        self.device_serial = None
        self.device_state = "disconnected"
        self.last_test = None
        self.logs = []
        self.stop_worker = False

    def log(self, text, level="info"):
        timestamp = time.strftime("%H:%M:%S")
        prefix = {
            "info": "[i]",
            "success": "[OK]",
            "warning": "[!]",
            "error": "[X]",
            "cmd": "[*]"
        }.get(level, "•")
        
        # Strip any legacy leading emojis so terminal fonts never show broken ?? boxes
        clean_text = text.strip()
        for em in ["ℹ️", "✅", "⚠️", "❌", "⚡", "🔍", "🔑", "📂", "💡", "⚙️", "🔄", "📱", "🎉", "🔓", "🔒", "🏆", "🔌", "🚘", "⏳", "🚀", "📦", "📺", "🎬"]:
            if clean_text.startswith(em):
                clean_text = clean_text[len(em):].strip()

        entry = f"[{timestamp}] {prefix} {clean_text}"
        
        with self.lock:
            self.logs.append({"time": timestamp, "text": clean_text, "level": level, "formatted": entry})
            if len(self.logs) > 500:
                self.logs.pop(0)

        try:
            log_file = os.path.join(BASE_DIR, "debug.log")
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(entry + "\n")
        except Exception:
            pass

    def set_error(self, title, reason="", steps=None, raw=""):
        check_text = (str(reason or "") + " " + str(raw or "") + " " + str(title or "")).strip()
        check_lower = check_text.lower()

        # Check if text contains technical ADB / OS error signatures
        has_tech = any(k in check_lower for k in [
            "failed to get feature set", "no devices", "device offline",
            "not found", "unauthorized", "must be root", "remount failed",
            "read-only", "cannot connect", "broken pipe", "connection reset",
            "install_failed", "install_parse_failed", "failure [", "permission denied",
            "adb: error", "adbd cannot", "timeoutexpired", "timed out", "error: closed"
        ])

        if has_tech or not reason:
            h_title, h_reason, h_steps = humanize_adb_error(check_text, context=title)
            final_title = h_title if (not title or any(w in title.lower() for w in ["error", "fail", "adb", "could not"])) else title
            final_reason = h_reason
            final_steps = steps if (steps and len(steps) > 1 and not has_tech) else h_steps
            final_raw = raw or (reason if reason != h_reason else "") or title
        else:
            final_title = title
            final_reason = reason
            final_steps = steps or []
            final_raw = raw

        details = {
            "title": final_title,
            "reason": final_reason,
            "steps": final_steps,
            "raw": str(final_raw).strip() if final_raw else ""
        }
        with self.lock:
            self.status = "error"
            self.status_message = final_title
            self.last_error_details = details
        self.log(final_title, level="error")

    def set_status(self, status, message, step=None):
        with self.lock:
            self.status = status
            self.status_message = message
            if status != "error":
                self.last_error_details = None
            elif not self.last_error_details:
                title, reason, steps = humanize_adb_error(message)
                self.last_error_details = {
                    "title": title,
                    "reason": reason,
                    "steps": steps,
                    "raw": message
                }
        self.log(message, level="info" if status != "error" else "error")


STATE = AppState()


def locate_or_download_adb():
    """Finds adb in bundle, bin/, system PATH, or downloads it automatically."""
    is_win = STATE.os_name == "windows"
    adb_binary = "adb.exe" if is_win else "adb"

    # 1. Check embedded resource path
    bundled_adb = get_resource_path(os.path.join("bin", adb_binary))
    if os.path.isfile(bundled_adb):
        if not is_win:
            try:
                os.chmod(bundled_adb, 0o755)
            except Exception:
                pass
        STATE.adb_path = bundled_adb
        STATE.adb_ready = True
        return bundled_adb

    # 2. Check core/bin/
    local_adb = os.path.join(BIN_DIR, adb_binary)
    if not os.path.isfile(local_adb):
        if STATE.os_name == "darwin":
            darwin_pkg = get_resource_path(os.path.join("bin", "adb-darwin"))
            if os.path.isfile(darwin_pkg):
                try:
                    import shutil
                    shutil.copy2(darwin_pkg, local_adb)
                except Exception:
                    local_adb = darwin_pkg
        elif STATE.os_name == "linux":
            linux_pkg = get_resource_path(os.path.join("bin", "adb-linux"))
            if os.path.isfile(linux_pkg):
                try:
                    import shutil
                    shutil.copy2(linux_pkg, local_adb)
                except Exception:
                    local_adb = linux_pkg

    if os.path.isfile(local_adb):
        if not is_win:
            try:
                os.chmod(local_adb, 0o755)
            except Exception:
                pass
        STATE.adb_path = local_adb
        STATE.adb_ready = True
        return local_adb

    # 3. Check system PATH
    system_adb = None
    try:
        which_cmd = ["where", "adb"] if is_win else ["which", "adb"]
        res = subprocess.run(which_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0:
            lines = res.stdout.strip().splitlines()
            if lines:
                system_adb = lines[0].strip()
    except Exception:
        pass

    if system_adb and os.path.isfile(system_adb):
        STATE.adb_path = system_adb
        STATE.adb_ready = True
        return system_adb

    # 4. Auto-download from Google
    STATE.log("ADB not found on the computer. Downloading official Google Platform-Tools...", "warning")
    os.makedirs(BIN_DIR, exist_ok=True)

    urls = {
        "windows": "https://dl.google.com/android/repository/platform-tools-latest-windows.zip",
        "darwin": "https://dl.google.com/android/repository/platform-tools-latest-darwin.zip",
        "linux": "https://dl.google.com/android/repository/platform-tools-latest-linux.zip"
    }
    url = urls.get(STATE.os_name, urls["windows"])
    try:
        import urllib.request
        import zipfile
        import io

        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read()
        z = zipfile.ZipFile(io.BytesIO(data))
        for member in z.namelist():
            filename = os.path.basename(member)
            if not filename:
                continue
            if filename in ["adb", "adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "lib64"]:
                target_path = os.path.join(BIN_DIR, filename)
                with open(target_path, "wb") as f:
                    f.write(z.read(member))
                if not is_win:
                    os.chmod(target_path, 0o755)
        if os.path.isfile(local_adb):
            if not is_win:
                os.chmod(local_adb, 0o755)
            STATE.adb_path = local_adb
            STATE.adb_ready = True
            STATE.log("ADB successfully downloaded and prepared!", "success")
            return local_adb
    except Exception as e:
        STATE.log(f"Failed to automatically download ADB: {e}", "error")

    STATE.adb_ready = False
    return None


def _save_emulator_state(state, state_file):
    try:
        tmp = state_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, state_file)
    except Exception:
        pass


def run_emulator_adb(args):
    """
    If Head Unit emulator is active (port published in .emulator_port),
    routes ADB commands directly to the emulator in real time via loopback IPC.
    """
    port_file = os.path.join(BASE_DIR, ".emulator_port")
    if not os.path.isfile(port_file):
        return None

    try:
        with open(port_file, "r", encoding="utf-8") as f:
            port = int(f.read().strip())
    except Exception:
        return None

    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.35)
        s.connect(("127.0.0.1", port))
        payload = json.dumps({"action": args[0] if args else "", "args": args})
        s.sendall(payload.encode("utf-8") + b"\n")
        raw = b""
        while b"\n" not in raw:
            chunk = s.recv(1024)
            if not chunk:
                break
            raw += chunk
        s.close()
        if raw:
            data = json.loads(raw.decode("utf-8").strip())
            return data.get("code", 0), data.get("out", ""), data.get("err", "")
    except (ConnectionRefusedError, socket.timeout):
        try:
            if os.path.isfile(port_file):
                os.remove(port_file)
        except Exception:
            pass

    return None


def _legacy_emulator_fallback(args):

    state_file = os.path.join(BASE_DIR, ".emulator_state.json")
    if not os.path.isfile(state_file):
        return None

    state = None
    for _ in range(3):
        try:
            with open(state_file, "r", encoding="utf-8") as f:
                state = json.load(f)
            break
        except Exception:
            time.sleep(0.03)

    if not state or not state.get("active"):
        return None

    now = time.time()
    if now - state.get("timestamp", 0) > 60.0:
        return None

    action = args[0] if args else ""
    is_rebooting = now < state.get("rebooting_until", 0.0)
    window_end = state.get("window_end", 0.0)
    in_reset_window = (now < window_end) if window_end > 0 else (state.get("in_reset_window", False) and state.get("window_remaining", 0) > 0)
    cable_ok = state.get("cable_connected", True)
    jumper_ok = state.get("jumper_inserted", True)
    vhal_ok = state.get("vhal_unlocked", False)
    toggle_ok = state.get("toggle_active", True) if state.get("toggle_installed", False) else True
    adb_open = cable_ok and not is_rebooting and (vhal_ok or (in_reset_window and jumper_ok)) and toggle_ok

    profile = state.get("profile", "2.1.4.5")

    if not cable_ok:
        if action == "devices":
            return 0, "List of devices attached\n\n", ""
        return 1, "", "error: no devices/emulators found"

    if action == "devices":
        if not adb_open:
            return 0, "List of devices attached\n\n", ""
        return 0, "List of devices attached\nGEELY-EX5-EMULATOR\tdevice\n", ""

    if action == "get-state":
        if is_rebooting:
            return 1, "", "error: device offline"
        if not adb_open:
            return 1, "", "error: no devices/emulators found"
        return 0, "device", ""

    if not adb_open:
        return 1, "", "error: device not found (ADB is closed)"

    if action == "root":
        if profile == "2.2.0" and not state.get("gt_root_forced"):
            return 1, "", "adbd cannot run as root in production builds"
        return 0, "adbd is already running as root", ""

    if action == "wait-for-device":
        return 0, "", ""

    if action == "remount":
        state["remounted_rw"] = True
        _save_emulator_state(state, state_file)
        return 0, "remount succeeded", ""

    if action == "reboot":
        state["rebooting_until"] = now + 4.0
        state["remounted_rw"] = False
        state["gt_root_forced"] = False
        _save_emulator_state(state, state_file)
        return 0, "", ""

    if action == "push":
        dest = args[2] if len(args) > 2 else ""
        return 0, f"1 file pushed: {dest}", ""

    if action == "install":
        state["toggle_installed"] = True
        _save_emulator_state(state, state_file)
        return 0, "Success", ""

    if action == "shell":
        cmd = " ".join(args[1:]) if len(args) > 1 else ""

        if "toggle_disable" in cmd or "persist.adb.enable 0" in cmd:
            state["toggle_active"] = False
            _save_emulator_state(state, state_file)
            return 0, "ADB disabled via Toggle", ""

        if "toggle_enable" in cmd or "persist.adb.enable 1" in cmd:
            state["toggle_active"] = True
            _save_emulator_state(state, state_file)
            return 0, "ADB enabled via Toggle", ""

        if cmd == "id -u":
            if profile == "2.2.0" and not state.get("gt_root_forced"):
                return 0, "2000", ""
            return 0, "0", ""

        if "service.adb.root 1" in cmd:
            state["gt_root_forced"] = True
            _save_emulator_state(state, state_file)
            return 0, "", ""

        if cmd.startswith("getprop ro.product.model"):
            return 0, "Geely EX5 EM-i", ""

        if cmd.startswith("getprop ro.build.display.id"):
            if profile == "early":
                return 0, "FlymeAuto-2.1.0-e245", ""
            elif profile == "2.1.4.5":
                return 0, "FlymeAuto-2.1.4.5-e245_eu", ""
            return 0, "FlymeAuto-2.2.0-GMC-p145", ""

        if cmd.startswith("getprop ro.vendor.ecarx.app_verify"):
            if profile in ["early", "2.2.0"]:
                return 0, "", ""
            return 0, "false" if state.get("parrot_disabled") else "true", ""

        if cmd.startswith("getprop ro.boot.veritymode"):
            return 0, "enforcing" if profile == "2.2.0" else "disabled", ""

        if cmd.startswith("getprop sys.boot_completed"):
            if now < state.get("rebooting_until", 0.0):
                return 0, "0", ""
            return 0, "1", ""

        if "[ -d /system/etc/security/parrot ]" in cmd:
            has_dir = profile in ["early", "2.1.4.5"]
            return 0, "1" if has_dir else "0", ""

        if "557872680" in cmd:
            if profile == "2.2.0" and not state.get("gt_root_forced"):
                return 1, "Must be root to access vehicle HAL", ""
            if not jumper_ok:
                return 1, "VHAL: Jumper not detected, hardware strap missing", ""
            state["vhal_unlocked"] = True
            _save_emulator_state(state, state_file)
            return 0, "Set property: 557872680 to i: 0 a: 0", ""

        if "pm list packages -e" in cmd:
            if state.get("verifier_disabled"):
                return 0, "", ""
            return 0, "package:com.ecarx.xsfinstallverifier", ""

        if "pm list packages" in cmd:
            pkgs = ["package:com.android.settings", "package:com.ecarx.system"]
            if state.get("toggle_installed"):
                pkgs.append("package:com.yahooeu2k.ex5.adbtoggle")
            return 0, "\n".join(pkgs), ""

        if "pm disable-user" in cmd and "com.ecarx.xsfinstallverifier" in cmd:
            state["verifier_disabled"] = True
            _save_emulator_state(state, state_file)
            return 0, "Package com.ecarx.xsfinstallverifier new state: disabled-user", ""

        if "gt-unlock.sh" in cmd:
            if "rescue" in cmd:
                state["scratch_parked"] = True
                _save_emulator_state(state, state_file)
                return 0, "GT:REBOOT", ""

            state["verifier_disabled"] = True
            if profile == "early":
                _save_emulator_state(state, state_file)
                return 0, "Parrot signature check: always enabled on this firmware and has no switch\nGT:PARROT", ""

            if profile == "2.1.4.5":
                if not state.get("remounted_rw"):
                    _save_emulator_state(state, state_file)
                    return 0, "Install verifier (AutoInstallVerifier): disabled\nParrot signature check: enabled, opening system partitions\nGT:REMOUNT", ""
                else:
                    state["parrot_disabled"] = True
                    _save_emulator_state(state, state_file)
                    return 0, "Parrot signature check: disabled in file, reboot required\nGT:REBOOT", ""

            if profile == "2.2.0":
                state["scratch_parked"] = True
                if not state.get("mark_remount"):
                    state["mark_remount"] = True
                    _save_emulator_state(state, state_file)
                    return 0, "Install verifier (AutoInstallVerifier): absent or already disabled\nParrot signature check: not present on this firmware\nOld firmware layer moved aside in the scratch partition\nOpening system partitions for the lower panel and media bridge\nGT:REMOUNT", ""
                else:
                    state["mark_remount"] = False
                    _save_emulator_state(state, state_file)
                    return 0, "Parrot signature check: not present on this firmware\nGT:OK", ""

        if "/system/etc/security/parrot/" in cmd:
            _save_emulator_state(state, state_file)
            return 0, "", ""

        return 0, "", ""

    return 0, "", ""


def run_adb(args, timeout=30):
    """Executes an adb command safely without opening popup windows and with robust UTF-8 encoding."""
    # 0. Check virtual stand emulator
    emu_res = run_emulator_adb(args)
    if emu_res is not None:
        return emu_res

    if not STATE.adb_path or not os.path.isfile(STATE.adb_path):
        locate_or_download_adb()
        if not STATE.adb_path:
            return -1, "", "ADB unavailable"

    cmd = [STATE.adb_path] + args
    try:
        creationflags = 0x08000000 if STATE.os_name == "windows" else 0
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creationflags
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except subprocess.TimeoutExpired:
        return -1, "", "ADB command timed out"
    except Exception as e:
        return -1, "", str(e)


def kill_adb_processes():
    """Kills conflicting adb server processes to free the port and restarts daemon."""
    STATE.log("Cleaning up hung ADB processes in the system...", "cmd")
    try:
        if STATE.adb_path and os.path.isfile(STATE.adb_path):
            subprocess.run([STATE.adb_path, "kill-server"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    except Exception:
        pass
    try:
        if STATE.os_name == "windows":
            subprocess.run(["taskkill", "/F", "/IM", "adb.exe"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.run(["killall", "-9", "adb"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass
    time.sleep(1)
    code, stdout, stderr = run_adb(["start-server"], timeout=10)
    if code == 0:
        STATE.set_status("success", "ADB service successfully restarted from scratch")
        STATE.log("ADB service restarted from scratch", "success")
    else:
        title, reason, steps = humanize_adb_error(stderr or stdout, context="Failed to start ADB server")
        STATE.set_error(title, reason, steps, raw=stderr or stdout)


def stop_adb_server():
    """Completely terminates ADB server processes so that the browser (WebUSB) can exclusively access the vehicle."""
    STATE.log("Stopping ADB service to free the USB port...", "cmd")
    try:
        if STATE.adb_path and os.path.isfile(STATE.adb_path):
            subprocess.run([STATE.adb_path, "kill-server"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    except Exception:
        pass
    try:
        if STATE.os_name == "windows":
            subprocess.run(["taskkill", "/F", "/IM", "adb.exe"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.run(["killall", "-9", "adb"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass
    STATE.device_state = "disconnected"
    STATE.device_serial = None
    STATE.log("Background ADB service stopped. USB port fully handed over to the browser.", "success")


def reclaim_adb_connection(retries=4, delay=0.8, force_usb_reset=False):
    """
    Unified ADB/USB recovery: restarts local adb daemon, checks devices, and if still
    missing (or force_usb_reset=True), automatically enables/restarts disabled or
    browser-locked ADB Gadget PnP devices in Windows.
    """
    STATE.log("Taking over USB port control: restarting ADB service...", "cmd")
    kill_adb_processes()
    time.sleep(0.4)
    if not force_usb_reset:
        for _ in range(max(1, retries // 2)):
            if check_devices():
                return True
            time.sleep(delay)

    # Auto-heal disabled / errored / WebUSB-held ADB gadget in Windows
    h = heal_windows_adb_usb(auto_enable=True)
    STATE.last_usb_heal = h
    if h.get("healed"):
        STATE.log("🔧 Windows reconnected the ADB adapter automatically — checking connection...", "success")
        time.sleep(1.5)
    elif h.get("admin_needed"):
        STATE.log("⚠️ Browser/Windows is holding the ADB gadget, but Administrator rights were not enough for an auto-reset.", "warning")

    for _ in range(retries):
        if check_devices():
            return True
        time.sleep(delay)
    return False


def check_devices():
    """Checks connected devices."""
    code, stdout, _ = run_adb(["devices"])
    if code != 0:
        STATE.device_state = "error"
        STATE.device_serial = None
        return False

    lines = stdout.splitlines()[1:] if stdout else []
    devices = []
    for line in lines:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devices.append(parts[0])

    if len(devices) == 1:
        STATE.device_serial = devices[0]
        STATE.device_state = "connected"
        return True
    elif len(devices) > 1:
        STATE.device_serial = devices[0]
        STATE.device_state = "multiple"
        return True
    else:
        STATE.device_serial = None
        STATE.device_state = "disconnected"
        STATE.last_test = None
        return False


def heal_windows_adb_usb(auto_enable=True):
    """
    Checks Windows PnP devices for disabled or errored ADB / Android Gadget devices
    and attempts to automatically enable/restart them via pnputil (no external deps).
    Returns dict: {"disabled": [...], "error": [...], "healed": bool, "admin_needed": bool}.

    NOTE: The Cyrillic patterns below are intentional — they match localized output of
    Windows Device Manager / pnputil on Russian-language systems and must not be translated.
    """
    res = {"disabled": [], "error": [], "healed": False, "admin_needed": False}
    if platform.system() != "Windows":
        return res
    try:
        cf = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        p = subprocess.run(
            ["pnputil", "/enum-devices", "/connected"],
            capture_output=True, text=True, timeout=5, creationflags=cf,
            encoding="utf-8", errors="replace"
        )
        if p.returncode != 0 or not p.stdout:
            return res
        blocks = re.split(r"\r?\n\s*\r?\n", p.stdout)
        for blk in blocks:
            low = blk.lower()
            if not any(k in low for k in ["adb", "android", "gadget"]):
                continue
            m_id = re.search(r"(?:Instance ID|Код экземпляра|ИД экземпляра)\s*:\s*(.+)", blk, re.I)
            m_st = re.search(r"(?:Status|Состояние)\s*:\s*(.+)", blk, re.I)
            if not m_id or not m_st:
                continue
            inst_id = m_id.group(1).strip()
            st_txt = m_st.group(1).strip().lower()
            is_dis = any(w in st_txt for w in ["disabled", "отключен", "остановлен"])
            is_err = any(w in st_txt for w in ["problem", "error", "проблем", "ошибк"])
            if is_dis:
                res["disabled"].append(inst_id)
                if auto_enable:
                    p2 = subprocess.run(["pnputil", "/enable-device", inst_id], capture_output=True, timeout=5, creationflags=cf)
                    if p2.returncode == 0:
                        res["healed"] = True
                    else:
                        res["admin_needed"] = True
            elif is_err:
                res["error"].append(inst_id)
                if auto_enable:
                    p2 = subprocess.run(["pnputil", "/restart-device", inst_id], capture_output=True, timeout=6, creationflags=cf)
                    if p2.returncode == 0:
                        res["healed"] = True
                    else:
                        res["admin_needed"] = True
    except Exception:
        pass
    return res


def ensure_root(timeout=60):
    """
    Ensures root access (UID 0), handling cases where adbd restarts after boot
    or drops root privileges on newer 2.2.0 / GMC firmwares.
    Matches gt_root logic from the official GeelyTune unlock scripts.
    """
    # 0. Fast check: maybe we already have root
    code_id, out_id, _ = run_adb(["shell", "id", "-u"], timeout=5)
    if code_id == 0 and out_id.strip() == "0":
        return True

    # 1. Standard adb root attempt (safe for 2.1.4.x and 2.1.3)
    STATE.log("🔑 Requesting root privileges (the HU will reconnect USB in 2–3 seconds — this is normal)...", "info")
    code_r, out_r, err_r = run_adb(["root"], timeout=10)
    combined_r = f"{out_r} {err_r}".lower()
    time.sleep(2.5)
    run_adb(["wait-for-device"], timeout=8)

    code_id, out_id, _ = run_adb(["shell", "id", "-u"], timeout=5)
    if code_id == 0 and out_id.strip() == "0":
        return True

    # 2. Retry loop: avoid spamming ctl.restart adbd while device is offline or settling
    start_time = time.time()
    iteration = 0
    usb_heal_tried = False
    while time.time() - start_time < timeout:
        if STATE.stop_worker:
            return False

        # Ensure device is online before trying root escalation
        c_st, out_st, _ = run_adb(["get-state"], timeout=3)
        if c_st != 0 or out_st.strip() != "device":
            if not usb_heal_tried and (time.time() - start_time) > 4.0:
                usb_heal_tried = True
                reclaim_adb_connection(retries=3, delay=0.8, force_usb_reset=True)
                continue
            time.sleep(1.5)
            iteration += 1
            continue

        code_id, out_id, _ = run_adb(["shell", "id", "-u"], timeout=5)
        if code_id == 0 and out_id.strip() == "0":
            return True

        if "cannot run as root" in combined_r or iteration >= 2:
            # 2.2.0 / stubborn adbd fallback: setprop + restart adbd, then wait for reconnect
            run_adb(["shell", "setprop service.adb.root 1; setprop ctl.restart adbd"], timeout=5)
            time.sleep(3)
            run_adb(["wait-for-device"], timeout=8)
        else:
            code_r, out_r, err_r = run_adb(["root"], timeout=8)
            combined_r = f"{out_r} {err_r}".lower()
            time.sleep(2.5)
            run_adb(["wait-for-device"], timeout=6)

        code_id, out_id, _ = run_adb(["shell", "id", "-u"], timeout=5)
        if code_id == 0 and out_id.strip() == "0":
            return True
        iteration += 1

    return False


def test_adb_connection():
    """Runs a comprehensive test of the ADB connection, head unit state, and security locks."""
    STATE.log("🔍 Starting vehicle connection check (ADB Test)...", "cmd")

    if not STATE.adb_path or not os.path.isfile(STATE.adb_path):
        locate_or_download_adb()
        if not STATE.adb_path:
            res = {
                "ok": False,
                "connected": False,
                "error": "ADB not found on the computer",
                "recommendation": "check_adb"
            }
            STATE.last_test = res
            STATE.log("❌ Error: ADB executable file not found.", "error")
            return res

    # 1. Devices check
    code, stdout, _ = run_adb(["devices"], timeout=5)
    lines = stdout.splitlines()[1:] if stdout else []
    connected_devs = []
    unauth_devs = []
    for line in lines:
        parts = line.split()
        if len(parts) >= 2:
            if parts[1] == "device":
                connected_devs.append(parts[0])
            elif parts[1] == "unauthorized":
                unauth_devs.append(parts[0])

    if unauth_devs and not connected_devs:
        STATE.device_state = "unauthorized"
        STATE.log("⚠️ Device found, but debugging authorization is required on the car screen (unauthorized).", "warning")
        res = {
            "ok": True,
            "connected": False,
            "state": "unauthorized",
            "message": "USB debugging confirmation required on the multimedia screen",
            "recommendation": "authorize"
        }
        STATE.last_test = res
        return res

    if not connected_devs:
        if reclaim_adb_connection(retries=2, delay=0.8, force_usb_reset=True) and STATE.device_serial:
            connected_devs = [STATE.device_serial]

    if not connected_devs:
        STATE.device_state = "disconnected"
        STATE.device_serial = None
        title, reason, steps = humanize_adb_error("no devices/emulators found")
        h = getattr(STATE, "last_usb_heal", None) or {}
        if h.get("admin_needed"):
            reason = "The ADB adapter in Windows Device Manager is disabled or held by the browser, and the program lacked Administrator rights to enable it."
            steps = [
                "Close the GeelyTune tab in the browser (if open) and plug the USB cable into the car.",
                "Or open Windows Device Manager → right-click 'ADB gadget' → 'Enable' (or run the program as Administrator)."
            ]
        STATE.log("Vehicle not detected on the USB bus (adb devices list is empty)", "warning")
        STATE.set_error(title, reason, steps, raw="no devices/emulators found")
        res = {
            "ok": False,
            "connected": False,
            "state": "disconnected",
            "message": title,
            "reason": reason,
            "steps": steps,
            "recommendation": "not_connected"
        }
        STATE.last_test = res
        return res

    serial = connected_devs[0]
    STATE.device_serial = serial
    STATE.device_state = "connected"
    if len(connected_devs) > 1:
        STATE.log(f"⚠️ Attention: several devices are connected to the laptop ({len(connected_devs)}). Disconnect foreign phones/tablets.", "warning")
    STATE.log(f"✅ Vehicle successfully connected! Serial number: {serial}", "success")

    # 2. Test root access
    STATE.log("🔑 Checking superuser access (adb root)...", "cmd")
    root_ok = ensure_root(timeout=8)
    if root_ok:
        STATE.log("✅ Root access confirmed (UID: 0).", "success")
    else:
        code_id, out_id, _ = run_adb(["shell", "id", "-u"], timeout=3)
        STATE.log(f"⚠️ Root access is limited or not provided (UID: {out_id or 'unknown'}).", "warning")

    # 3. Read firmware & system properties
    STATE.log("📋 Reading device information (ADB getprop)...", "cmd")
    _, fw_build, _ = run_adb(["shell", "getprop", "ro.build.display.id"], timeout=5)
    _, fw_inc, _ = run_adb(["shell", "getprop", "ro.build.version.incremental"], timeout=5)
    _, model, _ = run_adb(["shell", "getprop", "ro.product.model"], timeout=5)
    _, android_rel, _ = run_adb(["shell", "getprop", "ro.build.version.release"], timeout=5)

    build_id = (fw_build.strip() or fw_inc.strip())
    android_ver = android_rel.strip()
    model_info = model.strip() or "Stock Geely head unit"

    if android_ver and build_id:
        os_info = f"Android {android_ver} ({build_id})"
    elif android_ver:
        os_info = f"Android {android_ver}"
    elif build_id:
        os_info = build_id
    else:
        os_info = "Android OS"

    STATE.log(f"🚘 HU model: {model_info} | {os_info}", "info")

    # 4. Check Parrot app_verify and firmware generation
    _, parrot_val, _ = run_adb(["shell", "getprop", "ro.vendor.ecarx.app_verify"], timeout=5)
    parrot_val = parrot_val.strip().lower()
    code_pdir, out_pdir, _ = run_adb(["shell", "[ -d /system/etc/security/parrot ] && echo 1 || echo 0"], timeout=5)
    has_parrot_dir = (code_pdir == 0 and out_pdir.strip() == "1")

    if parrot_val == "true":
        parrot_locked = True
        parrot_status_desc = "locked"
        fw_family = "~2.1.4.5+ branch (Parrot disableable)"
        STATE.log("🔒 Parrot protection: ENABLED (~2.1.4.5+ branch under T1.0.0 mask; reference: windshield heating mini-icons at the bottom of the climate bar).", "warning")
    elif parrot_val == "false":
        parrot_locked = False
        parrot_status_desc = "disabled"
        fw_family = "~2.1.4.5+ branch (Parrot already disabled)"
        STATE.log("🔓 Parrot protection: DISABLED (~2.1.4.5+ branch, installing any APK is allowed).", "success")
    elif has_parrot_dir:
        parrot_locked = True
        parrot_status_desc = "hardcoded"
        fw_family = "~2.1.3 / early branch (Parrot hardcoded in)"
        STATE.log("ℹ️ Parrot protection: EARLY ~2.1.3 BRANCH (under T1.0.0 mask; protection is hardcoded without a switch).", "warning")
        STATE.log("💡 This firmware has no speed limit and no windshield heating mini-icons in the climate bar.", "info")
    else:
        parrot_locked = False
        parrot_status_desc = "absent"
        fw_family = "~2.2.0 / GMC branch (Parrot absent)"
        STATE.log("🔓 Parrot protection: ABSENT (~2.2.0 / GMC branch under T1.0.0 mask; reference: 'Speed limit' item in the HU menu).", "success")

    if android_ver:
        os_info = f"Android {android_ver} • {fw_family}"
    else:
        os_info = fw_family

    # 5. Check AutoInstallVerifier package
    _, pm_out, _ = run_adb(["shell", "pm", "list", "packages", "-e"], timeout=8)
    verifier_active = "com.ecarx.xsfinstallverifier" in (pm_out or "")
    if verifier_active:
        STATE.log("🔒 System verifier AutoInstallVerifier: ACTIVE", "warning")
    else:
        STATE.log("🔓 System verifier AutoInstallVerifier: DISABLED or absent", "success")

    # 6. Check toggle app
    _, toggle_out, _ = run_adb(["shell", "pm", "list", "packages"], timeout=5)
    toggle_installed = any(pkg in (toggle_out or "") for pkg in ["com.yahooeu2k.ex5.adbtoggle", "com.geely.adbtoggle", "adbtoggle", "geelyadbtoggle"])
    if toggle_installed:
        STATE.log("📱 ADB-Toggle switcher app: already installed on the HU", "info")
    else:
        STATE.log("📱 ADB-Toggle switcher app: not found (will be installed when needed)", "info")

    needs_unlock = parrot_locked or verifier_active or not toggle_installed
    if needs_unlock:
        recommendation = "quick_unlock"
        STATE.log("💡 VERDICT: ADB is active! Jumper NOT required.", "success")
        STATE.log("💡 Just run express restriction removal in 1 click (suitable for 2.1.4.5, 2.2.0 and GMC).", "success")
    else:
        recommendation = "ready"
        STATE.log("🎉 VERDICT: All locks already removed! The HU is ready to install any apps and GeelyTune tweaks.", "success")

    res = {
        "ok": True,
        "connected": True,
        "serial": serial,
        "model": model_info,
        "firmware": os_info,
        "os_info": os_info,
        "root_ok": root_ok,
        "parrot_locked": parrot_locked,
        "parrot_status_desc": parrot_status_desc,
        "verifier_active": verifier_active,
        "toggle_installed": toggle_installed,
        "needs_unlock": needs_unlock,
        "recommendation": recommendation,
        "message": "ADB is active! Jumper not required." if needs_unlock else "HU fully unlocked!"
    }
    STATE.last_test = res
    return res


# ==================== STEP 2: FACTORY RESET CATCH ====================
def worker_catch_factory_reset():
    """Continuously waits for device reboot, grants root, and sets VHAL property with adaptive 2.2.0 support."""
    STATE.set_status("working", "Waiting for HU reboot after factory reset... Do not close the window!", 2)
    STATE.log("ATTENTION: On the car screen go to: 'Main application' ➔ 'My vehicle' ➔ 'Restore factory settings' and agree with the warnings.", "warning")
    STATE.log("💡 How it works: during a reset the system briefly opens a 20-second service window. The program continuously scans USB and instantly locks in permanent ADB.", "info")

    vhal_cmd = "/system/bin/lshal debug android.hardware.automotive.vehicle@2.0::IVehicle/default --set 557872680 i 0 a 0"
    attempt = 0

    while not STATE.stop_worker:
        code, stdout, _ = run_adb(["get-state"], timeout=2)
        if code != 0 or stdout != "device":
            time.sleep(0.2)
            continue

        attempt += 1
        STATE.log(f"⚡ Device detected on the USB bus! Attempt to catch the service window #{attempt}...", "cmd")

        # Fast multi-attempt loop inside the open 20-second window
        window_start = time.time()
        while time.time() - window_start < 25 and not STATE.stop_worker:
            # 1. Immediate root request
            run_adb(["root"], timeout=3)

            # 2. Immediately send VHAL command directly without wasting time on remount
            code, out, err = run_adb(["shell", vhal_cmd], timeout=4)
            combined_out = f"{out} {err}".strip()

            if "Set property" in combined_out:
                play_sound("catch")
                STATE.log("🎉 SUCCESS! The vehicle confirmed port fixation (Set property)! Permanent ADB activated.", "success")
                STATE.set_status("success", "ADB locked in! Do NOT touch the jumper. Confirm HU reboot.", 3)
                return

            if "Must be root" in combined_out or "cannot run as root" in combined_out:
                # Trigger internal adbd root restart (crucial for 2.2.0 firmwares)
                run_adb(["shell", "setprop service.adb.root 1; setprop ctl.restart adbd"], timeout=2)
                time.sleep(0.4)
            elif combined_out:
                STATE.log(f"HU system response: {combined_out}")
                time.sleep(0.4)
            else:
                time.sleep(0.3)

        STATE.log("⚠️ Service window (20 sec) ended. If the window closed before fixation — press 'Restore factory settings' on the car screen again (the script continues scanning)...", "warning")
        time.sleep(1)


def _wait_for_hu_reboot(prev_boot_id="", timeout=110, settle=3):
    """Waits for HU reboot completion using boot_id tracking and automatic USB/ADB reclaim."""
    time.sleep(15)
    start_time = time.time()
    reclaim_tried = False
    hint_shown = False
    while not STATE.stop_worker:
        elapsed = time.time() - start_time
        if elapsed > timeout:
            return False
        if not reclaim_tried and elapsed > 45:
            reclaim_tried = True
            reclaim_adb_connection(retries=2, delay=1.0, force_usb_reset=True)
        if not hint_shown and elapsed > 75:
            hint_shown = True
            STATE.log("⏳ The HU has been silent for a long time — if the car screen is already on, plug the USB into the car!", "info")
        code, out, _ = run_adb(["shell", "getprop", "sys.boot_completed"], timeout=5)
        if code == 0 and out.strip() == "1":
            if prev_boot_id:
                _, cur_boot_id, _ = run_adb(["shell", "cat", "/proc/sys/kernel/random/boot_id"], timeout=5)
                cur_boot_id = cur_boot_id.strip()
                if cur_boot_id and cur_boot_id == prev_boot_id:
                    time.sleep(3)
                    continue
            time.sleep(settle)
            return True
        time.sleep(3)
    return False


# ==================== STEP 3: REBOOT & VERIFY ====================
def worker_reboot_and_verify():
    """Reboots HU and waits for full boot (jumper safely remains in place)."""
    STATE.set_status("working", "Rebooting HU (screen will go dark, this is normal!). Waiting for boot...", 3)
    STATE.log("⚠️ ATTENTION: THE CAR SCREEN WILL NOW GO DARK AND REBOOT!", "warning")
    STATE.log("💡 This is an absolutely normal standard process: the HU reboots to save permanent ADB.", "info")
    STATE.log("⏳ Please don't panic and don't touch anything! The multimedia screen will turn on by itself in 1.5 - 2 minutes.", "info")
    STATE.log("🔌 Leave the USB cable and service jumper in place, do not switch off the car's power.", "info")

    # Read current boot session id before reboot to prevent catching stale status
    _, prev_boot_id, _ = run_adb(["shell", "cat", "/proc/sys/kernel/random/boot_id"], timeout=5)
    prev_boot_id = prev_boot_id.strip()

    run_adb(["reboot"], timeout=10)
    if not _wait_for_hu_reboot(prev_boot_id, timeout=110, settle=2):
        if STATE.stop_worker:
            return
        STATE.set_error(
            title="HU rebooted but USB connection could not be raised",
            reason="The car screen rebooted, but the cable or Windows did not raise the ADB port automatically. Do NOT repeat the jumper and reset!",
            steps=[
                "1. Plug the USB cable into the car connector itself.",
                "2. If a GeelyTune tab is open — close it (or enable 'ADB gadget' in Device Manager).",
                "3. Continue with Item [2] in the menu (without jumper)."
            ],
            raw="Boot verification timeout (110s)"
        )
        return

    STATE.log("✅ The car screen turned on and fully booted! Checking ADB connection stability...", "success")
    check_devices()
    if STATE.device_state == "connected":
        STATE.log("🎉 Connection confirmed! ADB is stably active in the HU system.", "success")
        STATE.set_status("success", "HU rebooted, ADB is active. Moving on to removing system restrictions.", 4)
    else:
        title, reason, steps = humanize_adb_error("no devices/emulators found", context="Connection to HU lost after reboot")
        STATE.set_error(title, reason, steps, raw="check_devices != connected after reboot")


# ==================== STEP 4: UNLOCK PARROT & INSTALL TOGGLE ====================
def worker_unlock_and_install():
    """Executes unlock-hu.sh and installs Geely-ADB-Toggle apk."""
    STATE.set_status("working", "Removing install restrictions and configuring the system...", 4)
    unlock_script = get_resource_path("unlock-hu.sh")
    apk_file = get_resource_path("Geely-ADB-Toggle-1.1.0.apk")

    if not os.path.isfile(unlock_script):
        STATE.set_error(
            title="System script unlock-hu.sh is missing",
            reason=f"Script file not found inside the program package: {unlock_script}",
            steps=["Make sure the integrity of the program files was not broken."],
            raw=""
        )
        return

    # 1. Pre-flight check: is device physically connected?
    STATE.log("🔍 Checking connection to the vehicle head unit...", "cmd")
    code, stdout, _ = run_adb(["get-state"], timeout=2)
    if code != 0 or stdout.strip() != "device":
        run_adb(["wait-for-device"], timeout=3)
        code2, stdout2, err2 = run_adb(["get-state"], timeout=2)
        if code2 != 0 or stdout2.strip() != "device":
            title, reason, steps = humanize_adb_error(err2 or "no devices/emulators found")
            STATE.set_error(title, reason, steps, raw=err2 or "no devices/emulators found")
            return

    # 2. Check root access
    STATE.log("🔑 Checking superuser privileges (adb root)...", "cmd")
    root_ok = ensure_root(timeout=60)
    if not root_ok:
        title, reason, steps = humanize_adb_error("must be root", context="Missing superuser (root) privileges on the HU")
        STATE.set_error(title, reason, steps, raw="UID != 0 after ensure_root")
        return

    # 3. Push script
    STATE.log("📂 Uploading unlock system script (unlock-hu.sh) to the HU...", "cmd")
    STATE.log("💡 Note: universal script for 2.1.4.5 and 2.2.0. It disables Parrot/AutoInstallVerifier protection, prepares system partitions and isolates old overlays in scratch.", "info")
    code, out_p, err_p = run_adb(["push", unlock_script, "/data/local/tmp/gt-unlock.sh"], timeout=15)
    if code != 0:
        title, reason, steps = humanize_adb_error(err_p or out_p, context="Error uploading script to HU")
        STATE.set_error(title, reason, steps, raw=err_p or out_p)
        return

    # Run loop
    unlocked_ok = False
    is_early_parrot = False
    for pass_num in range(1, 9):
        if STATE.stop_worker:
            STATE.log("⚠️ Operation interrupted by user", "warning")
            return

        play_sound("step")
        STATE.log(f"⚙️ Executing protection removal procedures (pass {pass_num}/8)...", "cmd")
        code, out, _ = run_adb(["shell", "sh", "/data/local/tmp/gt-unlock.sh"], timeout=60)
        
        for line in out.splitlines():
            line_str = line.strip()
            if line_str and not line_str.startswith("GT:"):
                STATE.log(line_str)

        if "GT:OK" in out:
            run_adb(["shell", "rm", "-f", "/data/local/tmp/gt-unlock.sh"], timeout=5)
            STATE.log("✅ All system restrictions successfully removed!", "success")
            STATE.log("💡 Now the vehicle system will allow installing any standard Android APKs: software catalog at https://ex5app.wingie.ru/ (author — @wingus) or your own APKs.", "info")
            unlocked_ok = True
            break
        elif "GT:PARROT" in out:
            run_adb(["shell", "rm", "-f", "/data/local/tmp/gt-unlock.sh"], timeout=5)
            STATE.log("ℹ️ Factory early branch 2.1.3 detected (under T1.0.0 mask; Parrot is hardcoded into the system).", "info")
            STATE.log("🔑 Parrot protection in this version has no global switch. Automatically applying Parrot Trust technology...", "cmd")
            STATE.log("📦 Deploying trusted key for the Geely-ADB-Toggle switcher...", "cmd")

            toggle_apk = apk_file
            if not os.path.isfile(toggle_apk):
                toggle_apk = get_resource_path("Geely-ADB-Toggle-1.1.0.apk")
            if not os.path.isfile(toggle_apk):
                toggle_apk = os.path.join(CURRENT_DIR, "Geely-ADB-Toggle-1.1.0.apk")
            if not os.path.isfile(toggle_apk):
                toggle_apk = os.path.join(ROOT_DIR, "core", "Geely-ADB-Toggle-1.1.0.apk")

            if os.path.isfile(toggle_apk):
                worker_install_via_parrot_trust(toggle_apk, "Geely-ADB-Toggle-1.1.0")
            else:
                STATE.set_error("Geely-ADB-Toggle file not found", "Toggle APK file not found for installation via trusted certificate.")
                return

            if STATE.status == "error":
                return

            unlocked_ok = True
            is_early_parrot = True
            break
        elif "GT:REMOUNT" in out:
            STATE.log("🔄 Opening HU disk system partition for writing (remount)...", "info")
            run_adb(["remount"], timeout=15)
            time.sleep(2)
        elif "GT:REBOOT" in out:
            STATE.set_status("working", "Rebooting HU (screen will go dark, this is normal!). Waiting for boot...", 4)
            STATE.log("⚠️ ATTENTION: THE CAR SCREEN WILL NOW GO DARK AND REBOOT!", "warning")
            STATE.log("💡 This is an absolutely normal standard process: the vehicle system applies the system partitions.", "info")
            STATE.log("⏳ Please don't panic and don't touch anything! The multimedia screen will turn on by itself in 1.5 - 2 minutes.", "info")
            STATE.log("🔌 Don't touch the USB cable, do not switch off the car's power. The program will automatically continue configuration...", "info")

            # Read current boot session id prior to reboot to prevent premature resume
            _, prev_boot_id, _ = run_adb(["shell", "cat", "/proc/sys/kernel/random/boot_id"], timeout=5)
            prev_boot_id = prev_boot_id.strip()

            run_adb(["reboot"], timeout=10)
            reboot_ok = _wait_for_hu_reboot(prev_boot_id, timeout=110, settle=3)
            if not reboot_ok and not STATE.stop_worker:
                c_st, out_st, _ = run_adb(["get-state"], timeout=3)
                if c_st == 0 and out_st.strip() == "device":
                    STATE.log("⚠️ HU is online but booting slowly — checking/moving aside the conflicting layer (rescue)...", "warning")
                    ensure_root(timeout=15)
                    code_res, out_res, _ = run_adb(["shell", "sh", "/data/local/tmp/gt-unlock.sh", "rescue"], timeout=60)
                    for rline in out_res.splitlines():
                        if rline.strip() and not rline.strip().startswith("GT:"):
                            STATE.log(rline.strip())
                    if "GT:REBOOT" in out_res:
                        STATE.log("🔄 Conflicting layer moved aside, sending HU to another reboot...", "info")
                        _, prev_boot_id, _ = run_adb(["shell", "cat", "/proc/sys/kernel/random/boot_id"], timeout=5)
                        prev_boot_id = prev_boot_id.strip()
                        run_adb(["reboot"], timeout=10)
                        reboot_ok = _wait_for_hu_reboot(prev_boot_id, timeout=110, settle=3)

            if not reboot_ok:
                if STATE.stop_worker:
                    return
                STATE.set_error(
                    title="HU rebooted but USB connection could not be raised",
                    reason="After reboot the car screen turned on, but Windows/cable did not raise the USB connection. Do NOT redo Item [1] with the jumper!",
                    steps=[
                        "1. Plug the USB cable into the car connector itself.",
                        "2. If a GeelyTune tab is open — close it (or check 'ADB gadget' in Device Manager).",
                        "3. Press Enter to continue with Item [2] — the program will finish the remaining steps."
                    ],
                    raw="Reboot timeout exceeded (110s)"
                )
                return

            STATE.log("✅ The car screen turned on and booted successfully! Waiting for USB stabilization and continuing...", "success")
            if not reboot_ok or STATE.stop_worker:
                return
            if not ensure_root(timeout=60):
                STATE.log("⚠️ Connection or root privileges did not restore immediately after reboot. Restarting ADB service...", "warning")
                reclaim_adb_connection(retries=3, delay=1.0)
                if not ensure_root(timeout=30):
                    title, reason, steps = humanize_adb_error("no devices/emulators found", context="Connection to HU lost after reboot")
                    STATE.set_error(title, reason, steps, raw="ensure_root failed after GT:REBOOT")
                    return
            run_adb(["wait-for-device"], timeout=10)
        else:
            # Check if device was in the middle of unexpected reboot or USB drop
            code_st, out_st, _ = run_adb(["get-state"], timeout=2)
            if code_st != 0 or out_st.strip() != "device":
                STATE.set_status("working", "Connection to HU interrupted (reboot possible). Waiting...", 4)
                STATE.log("⚠️ Connection to the car screen temporarily lost. Waiting for recovery (up to 90 sec)...", "warning")
                reboot_start = time.time()
                recovered = False
                reclaim_tried = False
                while not STATE.stop_worker and (time.time() - reboot_start < 90):
                    if not reclaim_tried and (time.time() - reboot_start > 15):
                        reclaim_tried = True
                        reclaim_adb_connection(retries=2, delay=1.0)
                    c, b_out, _ = run_adb(["shell", "getprop", "sys.boot_completed"], timeout=5)
                    if c == 0 and b_out.strip() == "1":
                        recovered = True
                        STATE.log("✅ Car screen is online again! Continuing configuration...", "success")
                        time.sleep(2)
                        ensure_root(timeout=30)
                        break
                    time.sleep(3)
                if recovered:
                    continue

            err_input = out.strip() if out and out.strip() else "no devices/emulators found"
            title, reason, steps = humanize_adb_error(err_input, context="Unexpected unlock script response")
            STATE.set_error(title, reason, steps, raw=out or "empty output / device disconnected")
            return

    if not unlocked_ok:
        title, reason, steps = humanize_adb_error(out, context="Failed to complete restriction removal in 8 passes")
        STATE.set_error(title, reason, steps, raw=out)
        return

    # If installed via Parrot Trust, finish with dedicated guidance
    if is_early_parrot:
        final_parrot_locked = True
        final_verifier_active = False
        if STATE.last_test and isinstance(STATE.last_test, dict):
            STATE.last_test["parrot_locked"] = True
            STATE.last_test["parrot_status_desc"] = "hardcoded"
            STATE.last_test["verifier_active"] = False
            STATE.last_test["toggle_installed"] = True
            STATE.last_test["needs_unlock"] = False
            STATE.last_test["recommendation"] = "ready"
            STATE.last_test["message"] = "Switcher installed via trusted certificate!"
        STATE.set_status("success", "Geely-ADB-Toggle switcher successfully installed via trusted certificate!", 5)
        STATE.log("🏆 ALL UNLOCK STEPS COMPLETED! Geely-ADB-Toggle switcher is installed on the HU.", "success")
        STATE.log("💡 On branch 2.1.3 Parrot protection is hardcoded: to install other third-party APKs (Yandex, players) use item [T] in the menu — it will add a certificate and install the app in 1 click.", "info")
        return

    # Install Toggle APK if not already installed
    _, toggle_check, _ = run_adb(["shell", "pm", "list", "packages"], timeout=5)
    already_installed = any(pkg in (toggle_check or "") for pkg in ["com.yahooeu2k.ex5.adbtoggle", "com.geely.adbtoggle", "adbtoggle", "geelyadbtoggle"])
    toggle_ok = already_installed

    if already_installed:
        STATE.log("📱 Geely-ADB-Toggle switcher is already installed on the HU. Skipping reinstall.", "success")
    elif os.path.isfile(apk_file):
        STATE.log("📱 Installing Geely-ADB-Toggle app to the multimedia screen...", "cmd")
        STATE.log("💡 What it's for: this convenient toggle in the car menu will let you switch the USB port between a regular flash drive with music and a debug cable in one click.", "info")
        run_adb(["shell", "settings", "put", "global", "verifier_verify_adb_installs", "0"], timeout=5)
        code, out, err = run_adb(["install", "-r", "--user", "10", apk_file], timeout=60)
        if code == 0 and "Success" in out:
            toggle_ok = True
            STATE.log("✅ Geely-ADB-Toggle app successfully installed to the user profile!", "success")
        else:
            STATE.log(f"Install into profile 10 returned: {out} {err}. Trying standard install...", "warning")
            code2, out2, err2 = run_adb(["install", "-r", apk_file], timeout=60)
            combined2 = f"{out2} {err2}".strip()
            if "Success" in combined2:
                toggle_ok = True
                STATE.log("✅ Geely-ADB-Toggle app successfully installed!", "success")
            elif "NO_CERTIFICATES" in combined2.upper():
                STATE.log("⚠️ The system requires a trusted certificate for the switcher — automatically applying Parrot Trust...", "warning")
                worker_install_via_parrot_trust(apk_file, "Geely-ADB-Toggle-1.1.0")
                if STATE.status == "error":
                    return
                toggle_ok = True
            else:
                STATE.log(f"Warning during APK install: {combined2}", "warning")
    else:
        STATE.log("Toggle APK file not found in the core folder, skipping switcher installation", "warning")

    # Post-unlock verification
    STATE.log("🔍 Checking final vehicle system status...", "cmd")
    _, parrot_check, _ = run_adb(["shell", "getprop", "ro.vendor.ecarx.app_verify"], timeout=5)
    _, pm_check, _ = run_adb(["shell", "pm", "list", "packages", "-e"], timeout=5)
    final_parrot_locked = (parrot_check.strip().lower() == "true")
    final_verifier_active = "com.ecarx.xsfinstallverifier" in (pm_check or "")

    if not final_parrot_locked:
        STATE.log("🔓 Parrot certificates protection: DISABLED / NOT REQUIRED (APK installation allowed)", "success")
    if not final_verifier_active:
        STATE.log("🔓 System verifier AutoInstallVerifier: DISABLED", "success")

    # Update STATE.last_test so UI reflects unlocked status
    if STATE.last_test and isinstance(STATE.last_test, dict):
        STATE.last_test["parrot_locked"] = final_parrot_locked
        STATE.last_test["parrot_status_desc"] = "disabled" if parrot_check.strip().lower() == "false" else ("absent" if not parrot_check.strip() else "locked")
        STATE.last_test["verifier_active"] = final_verifier_active
        STATE.last_test["toggle_installed"] = toggle_ok
        STATE.last_test["needs_unlock"] = False
        STATE.last_test["recommendation"] = "ready"
        STATE.last_test["message"] = "HU fully unlocked!"
    else:
        STATE.last_test = {
            "ok": True,
            "connected": True,
            "serial": STATE.device_serial,
            "model": "Geely Head Unit",
            "firmware": (STATE.last_test.get("os_info") or "Android OS") if STATE.last_test else "Android OS",
            "os_info": (STATE.last_test.get("os_info") or "Android OS") if STATE.last_test else "Android OS",
            "root_ok": True,
            "parrot_locked": final_parrot_locked,
            "parrot_status_desc": "absent" if not parrot_check.strip() else "disabled",
            "verifier_active": final_verifier_active,
            "toggle_installed": toggle_ok,
            "needs_unlock": False,
            "recommendation": "ready",
            "message": "HU fully unlocked!"
        }

    STATE.set_status("success", "Congratulations! Unlocking is fully complete!", 5)
    STATE.log("🏆 ALL UNLOCK STEPS COMPLETED! Restrictions removed: install apps from https://ex5app.wingie.ru/ (by @wingus), your own APKs or GeelyTune tweaks.", "success")


# ==================== PARROT TRUST (FOR EARLY FIRMWARES < 2.1.4.5) ====================
def extract_apk_cert_pem(apk_path):
    """
    Extracts signing certificate from APK (APK Signature Scheme v2/v3 or v1 JAR)
    and formats it as X.509 PEM. Zero external dependencies.
    """
    import struct
    import base64
    import zipfile

    if not os.path.isfile(apk_path):
        return None

    try:
        with open(apk_path, "rb") as f:
            data = f.read()

        def lp(buf, off):
            n = struct.unpack_from("<I", buf, off)[0]
            return buf[off + 4:off + 4 + n], off + 4 + n

        # 1. Try APK Signature Scheme v2 / v3
        eocd = data.rfind(b"PK\x05\x06")
        if eocd >= 0:
            cd = struct.unpack_from("<I", data, eocd + 16)[0]
            if cd >= 24 and data[cd - 16:cd] == b"APK Sig Block 42":
                size = struct.unpack_from("<Q", data, cd - 24)[0]
                off, end = cd - size, cd - 24
                pairs = {}
                while off < end:
                    n = struct.unpack_from("<Q", data, off)[0]
                    pid = struct.unpack_from("<I", data, off + 8)[0]
                    pairs[pid] = data[off + 12:off + 8 + n]
                    off += 8 + n
                for pid in (0xF05368C0, 0x7109871A):
                    if pid in pairs:
                        signers, _ = lp(pairs[pid], 0)
                        signer, _ = lp(signers, 0)
                        signed, _ = lp(signer, 0)
                        _, o = lp(signed, 0)
                        certs, _ = lp(signed, o)
                        cert, _ = lp(certs, 0)
                        b64 = base64.b64encode(cert).decode("ascii")
                        lines = [b64[i:i + 64] for i in range(0, len(b64), 64)]
                        return "-----BEGIN CERTIFICATE-----\n" + "\n".join(lines) + "\n-----END CERTIFICATE-----\n"

        # 2. Fallback to v1 JAR signature (Windows PowerShell SignedCms)
        if STATE.os_name == "windows":
            with zipfile.ZipFile(apk_path) as z:
                sig_name = next((n for n in z.namelist() if n.startswith("META-INF/") and n.rsplit(".", 1)[-1].upper() in ("RSA", "DSA", "EC")), None)
                if sig_name:
                    sig_bytes = z.read(sig_name)
                    b64_sig = base64.b64encode(sig_bytes).decode("ascii")
                    ps_script = (
                        "Add-Type -AssemblyName System.Security; "
                        f"$bytes = [Convert]::FromBase64String('{b64_sig}'); "
                        "$cms = New-Object Security.Cryptography.Pkcs.SignedCms; "
                        "$cms.Decode($bytes); "
                        "[Convert]::ToBase64String($cms.Certificates[0].RawData)"
                    )
                    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], stdout=subprocess.PIPE, text=True, timeout=10)
                    if res.returncode == 0 and res.stdout.strip():
                        b64 = res.stdout.strip().replace("\r", "").replace("\n", "")
                        lines = [b64[i:i + 64] for i in range(0, len(b64), 64)]
                        return "-----BEGIN CERTIFICATE-----\n" + "\n".join(lines) + "\n-----END CERTIFICATE-----\n"
    except Exception as e:
        STATE.log(f"Warning while analyzing signature: {e}", "warning")

    return None


def worker_install_via_parrot_trust(apk_path, app_name=None):
    """
    Installs an APK on early firmware (pre-2.1.4.5) by extracting its certificate,
    pushing it into /system/etc/security/parrot/<name>.x509.pem, rebooting HU,
    and installing the package.
    """
    import re

    if not os.path.isfile(apk_path):
        STATE.set_error("APK file not found", f"Specified file not found: {apk_path}", ["Check the path to the file."])
        return

    base_apk = os.path.basename(apk_path)
    if not app_name:
        app_name = os.path.splitext(base_apk)[0]
    safe_name = re.sub(r"[^a-zA-Z0-9_.-]", "_", app_name)
    target_pem = f"/system/etc/security/parrot/{safe_name}.x509.pem"

    STATE.set_status("working", f"Installing {base_apk} via Parrot Trust...")
    STATE.log(f"📦 Analyzing application file: {base_apk}...", "cmd")

    pem = extract_apk_cert_pem(apk_path)
    if not pem:
        STATE.set_error("Certificate not extracted", "Failed to extract digital signature from the APK file.", ["Make sure the APK is correctly signed."])
        return

    # Check for public test key
    is_public = "android@android.com" in pem or "Android Open Source Project" in pem
    if is_public:
        STATE.log("ℹ️ App is signed with a public Android test key — adding certificate not required.", "info")
    else:
        STATE.log("🔑 Digital signature successfully extracted from APK!", "success")
        STATE.log(f"📂 Writing certificate to the HU trusted keys store: {target_pem}...", "cmd")

        ensure_root(timeout=15)
        code_rem, out_rem, err_rem = run_adb(["remount"], timeout=15)
        if "reboot" in (out_rem + err_rem).lower():
            STATE.set_status("working", "Rebooting HU for remount (screen will go dark, this is normal!)...")
            STATE.log("⚠️ ATTENTION: THE CAR SCREEN WILL NOW GO DARK AND REBOOT!", "warning")
            STATE.log("💡 This is a standard process: the vehicle system applies partition opening.", "info")
            STATE.log("⏳ Don't panic and don't touch anything! The multimedia screen will turn on by itself in 1.5 - 2 minutes.", "info")
            _, prev_boot_id, _ = run_adb(["shell", "cat", "/proc/sys/kernel/random/boot_id"], timeout=5)
            prev_boot_id = prev_boot_id.strip()
            run_adb(["reboot"], timeout=10)
            if not _wait_for_hu_reboot(prev_boot_id, timeout=150, settle=3):
                if not STATE.stop_worker:
                    STATE.set_error("HU reboot timeout", "HU did not connect within 2.5 minutes.", ["Check the car screen and USB cable (press brake if needed)."])
                return
            ensure_root(timeout=30)
            run_adb(["remount"], timeout=15)

        run_adb(["shell", "mkdir -p /system/etc/security/parrot"], timeout=5)

        import tempfile
        temp_dir = tempfile.gettempdir()
        temp_pem = os.path.join(temp_dir, f"{safe_name}.x509.pem")
        try:
            with open(temp_pem, "w", encoding="utf-8") as f:
                f.write(pem)
            code, out, err = run_adb(["push", temp_pem, target_pem], timeout=15)
        finally:
            if os.path.isfile(temp_pem):
                try:
                    os.remove(temp_pem)
                except Exception:
                    pass

        if code != 0:
            title, reason, steps = humanize_adb_error(err or out, context="Error writing certificate to HU system")
            STATE.set_error(title, reason, steps, raw=err or out)
            return

        run_adb(["shell", f"chown root:root {target_pem} && chmod 644 {target_pem} && restorecon {target_pem}"])
        STATE.set_status("working", "Rebooting HU to apply the certificate (screen will go dark, this is normal!)...")
        STATE.log("✅ Certificate added to the system!", "success")
        STATE.log("⚠️ ATTENTION: THE CAR SCREEN WILL NOW GO DARK AND REBOOT!", "warning")
        STATE.log("💡 This is a standard HU reboot to apply the added trusted key.", "info")
        STATE.log("⏳ Don't panic and don't touch anything! The multimedia screen will turn on by itself in 1.5 - 2 minutes.", "info")
        _, prev_boot_id, _ = run_adb(["shell", "cat", "/proc/sys/kernel/random/boot_id"], timeout=5)
        prev_boot_id = prev_boot_id.strip()
        run_adb(["reboot"], timeout=10)
        if not _wait_for_hu_reboot(prev_boot_id, timeout=150, settle=3):
            if not STATE.stop_worker:
                STATE.set_error("HU reboot timeout", "HU did not connect within 2.5 minutes.", ["Check the car screen and USB cable (press brake if needed)."])
            return

        ensure_root(timeout=30)
        run_adb(["wait-for-device"], timeout=5)

        # Waiting for adbd stabilization (as in the original trust.bat settle)
        STATE.log("⏳ Checking adbd service stability before installation...", "cmd")
        last_pid = None
        stable_count = 0
        for _ in range(20):
            if STATE.stop_worker:
                return
            _, pid_out, _ = run_adb(["shell", "pidof", "adbd"], timeout=5)
            pid = pid_out.strip()
            if pid and pid == last_pid:
                stable_count += 3
                if stable_count >= 15:
                    break
            else:
                last_pid = pid
                stable_count = 0
            time.sleep(3)

    # Install APK
    STATE.log(f"📱 Installing application {base_apk} to the system...", "cmd")
    run_adb(["shell", "settings", "put", "global", "verifier_verify_adb_installs", "0"], timeout=5)

    installed_ok = False
    for attempt in range(1, 5):
        if STATE.stop_worker:
            return
        code_inst, out_inst, err_inst = run_adb(["install", "-r", "--user", "10", apk_path], timeout=90)
        if "Success" in out_inst:
            installed_ok = True
            break
        elif "Failure [" in (out_inst + err_inst):
            c2, o2, _ = run_adb(["install", "-r", apk_path], timeout=90)
            if "Success" in o2:
                installed_ok = True
                break
            STATE.log(f"Attempt {attempt} returned: {out_inst} {err_inst}. Retrying...", "warning")
        time.sleep(3)

    if installed_ok:
        play_sound("success")
        STATE.set_status("success", f"Application {base_apk} successfully installed!")
        STATE.log(f"🎉 DONE: {base_apk} successfully installed on the early HU firmware!", "success")
    else:
        title, reason, steps = humanize_adb_error((out_inst or "") + " " + (err_inst or ""), context=f"Failed to install {base_apk}")
        STATE.set_error(title, reason, steps, raw=(out_inst or "") + " " + (err_inst or ""))