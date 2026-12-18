## This code is a fork from https://github.com/leonkil318/ADB_Unlock - all credits to the original author, I simply converted Russian to English using Qwen4 LLM. The conversion may not be perfect but I hope it is logical and readable.


# Geely ADB Unlock Master (Universal Edition)


A cross-platform utility for enabling ADB debugging, disabling factory restrictions on installing third-party apps (Parrot certificates, AutoInstallVerifier), and preparing the head unit for installing GeelyTune tweaks on Geely vehicles (including Geely EX5 EM-i, Galaxy E5, Flyme Auto, Ecarx).

The program runs fully standalone: no Python installation, third-party libraries, or manual driver setup required.

---

## 📋 Firmware Compatibility Table

| Vehicle firmware | Install protection | ADB and Root specifics | What to use in the program |
| :--- | :--- | :--- | :--- |
| **Early (< 2.1.4)** | Built into `/system/etc/security/parrot` (no switch) | ADB opens standardly via jumper | Item **`[T] Parrot Trust`** (sign and install APK with certificate) |
| **2.1.4.5 / 2.1.4.6** | Controlled by parameter `ro.vendor.ecarx.app_verify=true` | Classic ADB, standard `adb root` | Item **`[1] Open ADB from scratch`** *(includes removing protection and installing the toggle)* |
| **2.2.0 / GMC (after update)** | Parrot protection removed by manufacturer | ADB is preserved, but `adb root` is blocked | Jumper **NOT needed**. Item **`[2] Remove protection after dealer update`** *(+ install toggle)* |
| **2.2.0 from factory (new cars at dealers)** | Parrot protection removed by manufacturer | Hardware jumper interception may be closed in the bootloader | One-time ADB activation (soft lock) required, then Item **`[2]`** |

---

## ⚡ Quick Start

### Running from a ready repository:
* **Windows:** run `START_Windows.bat` (uses the built-in standalone binary `core/geely_unlock.exe`).
* **macOS:** run `START_Mac.command` (or in terminal: `./START_Mac.command`).
* **Linux:** run `START_Linux.sh` (or in terminal: `./START_Linux.sh`).

---

## 🛠️ What the Program Does Under the Hood

### 1. Initial ADB Opening (Menu Item 1)
Applied to vehicles with a factory-closed ADB port (opens ADB immediately, removes protection and installs the ADB-Toggle app).
* **Jumper:** shorts the service contact in the head unit connector to ground (GND), signaling the processor to enter service mode.
* **Factory Reset:** on the car screen select *«Main application» ➔ «My vehicle» ➔ «Restore factory settings»*. During reboot a 13–20 second service window opens.
* **Fast-Catcher (0.2s):** the algorithm continuously polls the USB bus, instantly catches the device and sends the VHAL command:
  ```bash
  /system/bin/lshal debug android.hardware.automotive.vehicle@2.0::IVehicle/default --set 557872680 i 0 a 0
  ```
  The parameter `USB_SWITCH=0` locks permanent ADB mode in the unit's non-volatile memory. The jumper is removed — the port stays open forever.

### 2. Removing Restrictions and Installing the Toggle After a Dealer Update (Menu Item 2)
Applied when ADB is already active (after a dealer firmware update the ADB-Toggle toggle app is erased — this item reinstalls it and removes protection).
* **GeelyTune core 26-11-11.2:** uses the current `unlock-hu.sh` script.
* **Adaptive Root (`ensure_root`):** for versions 2.2.0 and GMC where standard `adb root` resets, a cyclic call of `setprop service.adb.root 1; setprop ctl.restart adbd` is applied.
* **Isolating old overlays (`park`):** in the `scratch` section it archives old incompatible layers from the previous firmware, preventing system hangs.
* **Disabling verifiers:** disables the `com.ecarx.xsfinstallverifier` service and system checks `package_verifier_enable`.
* **Removing Parrot:** for 2.1.4.5 sets `ro.vendor.ecarx.app_verify` to `false`; for 2.2.0 it skips the check since protection was removed by the factory.
* **Toggle app:** installs `Geely-ADB-Toggle-1.1.0.apk` on the car screen.

### 3. Parrot Trust Mode (Menu Item T)
A special mode for early firmware versions (< 2.1.4.5), where disabling Parrot globally is impossible.
* Extracts an open X.509 certificate from any provided `.apk` (with support for APK v1, v2 and v3 signing schemes).
* Places the certificate into the head unit's trusted store `/system/etc/security/parrot/`.
* Allows installing a specific app bypassing the factory block.

---

## ⏱️ Windows 10/11 Behavior and USB Auto-Healing

If after rebooting the head unit or opening a `GeelyTune` tab (WebUSB) the ADB connection is lost:
1. **Why this happens:**
   * When using a browser (`WebUSB`) and `adb.exe` simultaneously, or during a series of fast reboots / with a bad cable, Windows may move the device **`ADB gadget`** in Device Manager to an *«Disabled»* or *«Error»* state (due to exclusive access conflicts with `WinUSB` / PnP reset).
   * On firmware **T 1.0.0 (build 262972)** when installing `GeelyTune` in a browser it sometimes reports missing `root` for the Lower Panel / `GMB` — in that case just install `GeelyTune` itself first, then deliver the Lower Panel and `GMB` from inside GeelyTune on the car screen.
2. **What the program does automatically (`v3.1-beta`):**
   * **USB auto-healing (`reclaim_adb_connection` + `pnputil`):** when connection is lost on reboots (at 45th second) or after `adb root`, the program finds the disabled/browser-occupied `ADB gadget` in Windows and programmatically enables/restarts it without user involvement.
   * **Smart foolproofing:** directly from `[3] Diagnostics` and before `[4] GeelyTune` / `[5]` the program automatically removes protection (`[2]`) if `Parrot` is still active; on a reboot timeout it lets you continue immediately with `[2]` (no repeat reset or jumper `[1]`).
3. **User recommendations:**
   * Connect the USB-A ↔ USB-A cable directly (without USB hubs and adapters).
   * If you lack Administrator rights and the port still doesn't come up — plug the USB cable into the car connector itself, or enable `ADB gadget` in Device Manager.

---

## 🛡️ Security

* **System partition isolation:** the program performs no low-level writes to bootloaders (`bootloader`, `xbl`, `abl`, `gpt`).
* **`dm-verity` control:** on 2.2.0 firmware system files are not modified directly.
* **Watchdog timer (Rescue Mode):** if after rebooting the head unit fails to connect for more than 5 minutes, overlay rollback (`rescue`) is activated automatically, returning the head unit to a stable factory state.

---

## 📁 Directory Structure

```text
├── START_Windows.bat        # Launch point for Windows
├── START_Mac.command        # Launch point for macOS
├── START_Linux.sh           # Launch point for Linux
├── README.md                # Project documentation
├── core/                    # Internal components
│   ├── main.py              # TUI interface entry point
│   ├── engine.py            # Business logic engine (ADB, VHAL, Parrot)
│   ├── tui.py               # ANSI interface and terminal graphics
│   ├── sound.py             # Sound effects
│   ├── geely_unlock.exe     # Standalone executable for Windows
│   ├── unlock-hu.sh         # GeelyTune core script 26-11-11.2
│   ├── Geely-ADB-Toggle...  # Service toggle APK
│   └── bin/                 # Bundled adb binaries for Windows, macOS, Linux
└── .agents/                 # Knowledge base and engineering rules
```
