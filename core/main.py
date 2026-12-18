"""
Geely ADB Unlock Master - Native CLI / TUI Application Entry Point
Standalone executable launcher without browser or local web server requirements.
"""

import sys
import os
import time
import webbrowser

# Add current directory to path
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from engine import (
    STATE,
    locate_or_download_adb,
    kill_adb_processes,
    stop_adb_server,
    reclaim_adb_connection,
    check_devices,
    test_adb_connection,
    run_adb,
    worker_catch_factory_reset,
    worker_reboot_and_verify,
    worker_unlock_and_install,
    worker_install_via_parrot_trust
)

from tui import (
    init_terminal,
    clear_screen,
    get_terminal_width,
    print_banner,
    render_diagnostic_card,
    render_menu,
    render_recent_logs,
    run_interactive_task,
    render_help_screen,
    render_firmware_version_table,
    render_author_disclaimer,
    render_exit_screen,
    render_browser_session_screen,
    C_RESET,
    C_BOLD,
    C_CYAN,
    C_GREEN,
    C_YELLOW,
    C_RED,
    C_WHITE,
    C_GRAY
)

from sound import toggle_sound, play_sound
from store_proxy import start_store_proxy, QUEUE_MGR


def safe_input(prompt, default=""):
    try:
        return input(prompt)
    except EOFError:
        if platform.system() == "Windows":
            try:
                sys.stdin = open("CONIN$", "r", encoding="utf-8", errors="replace")
                return input(prompt)
            except Exception:
                pass
        return default
    except KeyboardInterrupt:
        return default


def run_full_wizard():
    """Runs the wizard for initial ADB unlock with factory reset."""
    # Guard against accidentally wiping existing ADB via Factory Reset
    code_chk, out_chk, _ = run_adb(["get-state"], timeout=2)
    if STATE.device_state == "connected" or (code_chk == 0 and out_chk.strip() == "device"):
        clear_screen()
        print_banner()
        print(f"\n{C_GREEN}{C_BOLD}[OK] ATTENTION: ADB PORT ON THE VEHICLE IS ALREADY OPEN AND RESPONDING!{C_RESET}\n")
        print(f"{C_RED}{C_BOLD}[!] DO NOT PERFORM A FACTORY RESET WITHOUT URGENT NEED!{C_RESET}")
        print(f"{C_WHITE}A reset is especially dangerous if 'Storage' (flash drive) mode was enabled — ADB will close forever.{C_RESET}")
        print(f"{C_YELLOW}Before any resets or updates make sure 'Debugging' is on in GT or 'USB: ADB' is on in the toggle.{C_RESET}\n")
        print("You do NOT need Item [1] (jumper and reset). Just run Item [2] right away:")
        print("it will remove install protection, disable the verifier and install the ADB-Toggle switcher.\n")
        print(f" {C_GREEN}{C_BOLD}[1]{C_RESET} Go to removing protection and installing the toggle (Item 2 — safe, no reset)")
        print(f" {C_YELLOW}[2]{C_RESET} Continue opening from scratch anyway (only if you know what you are doing)")
        print(f" {C_GRAY}[0]{C_RESET} Back to main menu\n")
        g_ans = safe_input(f"{C_CYAN}Choose action [1, 2, 0] > {C_RESET}", default="1").strip()
        if g_ans == "1":
            run_quick_unlock()
            return
        elif g_ans != "2":
            return

    clear_screen()
    print_banner()
    print(f"\n{C_CYAN}{C_BOLD}[*] SCENARIO: INITIAL ADB UNLOCK FROM SCRATCH{C_RESET}")
    render_firmware_version_table()
    print(f"\n{C_WHITE}READY TO CATCH:{C_RESET}")
    print(" 1. USB-A ↔ USB-A cable connects the laptop and the car's stock port.")
    print(" 2. Disconnect extra phones and tablets from the laptop to avoid confusion.")
    print(" 3. Jumper is inserted into the connector, HU screen is active.")
    print(" 4. For Windows 11: use a direct USB port without adapters and USB hubs.")
    print(" 5. After confirmation an adaptive fast service-window catch will start.")
    print(f" 6. On the car screen go to:")
    print(f"    {C_YELLOW}Main application ➔ My vehicle ➔ Restore factory settings{C_RESET}")
    print("    and agree with the warnings (personal multimedia profiles will be reset).\n")

    choice = safe_input(f"{C_CYAN}Ready to start catching the service window? [Enter - Yes, 0 - Cancel] > {C_RESET}", default="0").strip()
    if choice == "0":
        return

    # Step 2: Catch factory reset
    run_interactive_task(STATE, worker_catch_factory_reset, "Step 2: Waiting for HU settings reset and VHAL fixation")
    if STATE.status != "success":
        return

    # Step 3: Reboot HU (Jumper stays in place!)
    clear_screen()
    print_banner()
    print(f"\n{C_GREEN}{C_BOLD}[OK] VHAL FIXED (Set property received)! Permanent ADB is open.{C_RESET}\n")
    print(f"{C_YELLOW}{C_BOLD}⚠️  JUMPER WARNING: DO NOT TOUCH OR REMOVE THE JUMPER NOW!{C_RESET}")
    print(f"{C_WHITE}Leave the service jumper in the connector for the entire configuration time.{C_RESET}")
    print(f"We will remove the jumper {C_GREEN}ONLY AFTER INSTALLING GEELYTUNE AND TWEAKS{C_RESET}.")
    print("For safe removal:")
    print(" 1. Switch off the car's power via the HU menu ('Power off').")
    print(" 2. Wait exactly 1 minute until the screen fully goes dark and blocks are unpowered.")
    print(" 3. Carefully remove the jumper from the connector and reassemble the panel.\n")
    print("This way the process will go reliably, calmly and safely — no need to touch contacts of a running car.\n")
    print(" 1. Jumper: stays in place in the connector.")
    print(" 2. USB cable: stays connected to the HU and laptop.\n")
    print(f"{C_YELLOW}⚠️  ATTENTION: The car screen will now go dark and reboot (about 1.5 - 2 min).{C_RESET}")
    print(f"{C_YELLOW}Don't panic and don't touch anything — this is an absolutely normal standard process!{C_RESET}\n")

    ans = safe_input(f"{C_CYAN}Ready to reboot the HU and continue? [Enter - Yes, 0 - Cancel] > {C_RESET}", default="1").strip()
    if ans == "0":
        return
    run_interactive_task(STATE, worker_reboot_and_verify, "Step 3: Rebooting HU and checking permanent ADB")
    if STATE.status != "success":
        if "timeout" in str(getattr(STATE, "error_raw", "") or "").lower():
            retry = safe_input(f"\n{C_CYAN}Did you replug the USB cable in the car? [Enter - Continue with Item 2 (no jumper), 0 - Back to menu] > {C_RESET}", default="1").strip()
            if retry != "0":
                run_quick_unlock()
        return

    # Step 4: Unlock Parrot & Install Toggle
    run_interactive_task(STATE, worker_unlock_and_install, "Step 4: Removing Parrot, disabling verifier and installing the toggle")
    if STATE.status == "success":
        post_unlock_prompt()
    elif "timeout" in str(getattr(STATE, "error_raw", "") or "").lower():
        retry = safe_input(f"\n{C_CYAN}Did you replug the USB cable in the car? [Enter - Finish Item 2 now (no jumper), 0 - Back to menu] > {C_RESET}", default="1").strip()
        if retry != "0":
            run_quick_unlock()


def run_quick_unlock(auto_confirm=False, skip_post_prompt=False):
    """Runs quick unlock for cars with existing ADB after dealer 2.1.4.5+, 2.2.0 or GMC update."""
    if not auto_confirm:
        clear_screen()
        print_banner()
        print(f"\n{C_CYAN}{C_BOLD}[*] ITEM 2: REMOVING PROTECTION AFTER DEALER UPDATE (+ INSTALLING TOGGLE){C_RESET}\n")
        print(f"{C_GREEN}{C_BOLD}ℹ️ Official adaptation script after dealer update (2.1.4.5+, 2.2.0, GMC)!{C_RESET}")
        print(f"{C_WHITE}After a dealer update the previously installed ADB-Toggle switcher is erased — the program will bring it back.{C_RESET}\n")
        print(f"{C_RED}{C_BOLD}⚠️  ATTENTION: ITEM [2] DOES NOT OPEN A FACTORY-CLOSED ADB PORT!{C_RESET}")
        print(f"{C_YELLOW}This item is for vehicles where ADB IS ALREADY CONNECTED over the USB cable{C_RESET}")
        print("(for example, you opened it earlier, or updated at a dealer with the toggle on).\n")
        print(f"{C_GREEN}• Jumper and factory reset NOT REQUIRED!{C_RESET}")
        print("• The script will safely determine what hides under the factory T1.0.0 mask:")
        print("  - On branch 2.1.3: automatically applies a trusted Parrot Trust key for the switcher;")
        print("  - On branch 2.1.4.5: globally disables Parrot certificates protection in build.prop;")
        print("  - On branch 2.2.0 / GMC: isolates overlays in scratch (park) and opens system partitions;")
        print("  - On all versions: disables AutoInstallVerifier and reinstalls the Geely-ADB-Toggle switcher.\n")
        print(f"{C_GRAY}If ADB is still factory-closed on the vehicle — go back and choose [1] (Open ADB from scratch).{C_RESET}\n")

        # Guard: check if vehicle responds over ADB (reclaim automatically if browser held USB)
        if STATE.device_state != "connected":
            code, stdout, _ = run_adb(["get-state"], timeout=2)
            if code != 0 or stdout.strip() != "device":
                reclaim_adb_connection(retries=2, delay=0.8, force_usb_reset=True)
                code, stdout, _ = run_adb(["get-state"], timeout=2)
            if code != 0 or stdout.strip() != "device":
                print(f"{C_YELLOW}[!] Attention: the vehicle is not responding over ADB right now.{C_RESET}")
                print("If ADB is factory-closed, Item [2] won't work — choose in menu [1] Open ADB from scratch.")
                print("If ADB was already opened, check the USB-A cable connection tightness.\n")

        ans = safe_input(f"{C_CYAN}Start removing protection and installing the toggle? [Enter - Yes, 0 - Back] > {C_RESET}", default="0").strip()
        if ans == "0":
            return

    # Run quick unlock
    run_interactive_task(STATE, worker_unlock_and_install, "Removing install protection (Universal: for all versions)")
    if STATE.status == "success":
        if not skip_post_prompt:
            post_unlock_prompt()
    elif "timeout" in str(getattr(STATE, "error_raw", "") or "").lower():
        retry = safe_input(f"\n{C_CYAN}Did you replug the USB cable in the car? [Enter - Repeat Item 2 now, 0 - Back to menu] > {C_RESET}", default="1").strip()
        if retry != "0":
            run_quick_unlock(auto_confirm=True, skip_post_prompt=skip_post_prompt)


def post_unlock_prompt():
    """Prompt after successful unlock to open ex5app store or GeelyTune."""
    clear_screen()
    print_banner()
    print(f"\n{C_GREEN}{C_BOLD}[OK] CONGRATULATIONS! SYSTEM UNLOCKING IS FULLY COMPLETE!{C_RESET}\n")
    print(" • Permanent ADB: fixed in the kernel and VHAL forever")
    print(" • Parrot certificates check / verifiers: disabled (APK installation allowed)")
    print(" • AutoInstallVerifier checker: disabled")
    print(" • Geely-ADB-Toggle app: ready to work on the car screen\n")
    print(f"{C_GRAY}💡 For firmware T 1.0.0 (262972): if the GeelyTune site says 'no root' for the Lower Panel / GMB —")
    print("   install only GeelyTune itself first, then deliver the rest from inside GeelyTune on the HU screen.{C_RESET}\n")
    print(f"{C_YELLOW}{C_BOLD}🔌 IMPORTANT JUMPER REMOVAL RULE:{C_RESET}")
    print(" • If you opened the port from scratch, the jumper is still in the connector.")
    print(f" • {C_GREEN}ONLY AFTER INSTALLING GEELYTUNE, ALL TWEAKS AND NEEDED PROGRAMS:{C_RESET}")
    print("   1. Switch off the car's power via the HU menu ('Power off').")
    print("   2. Wait exactly 1 minute (the screen must fully go dark and blocks unpowered).")
    print("   3. Carefully remove the service jumper from the connector and reassemble the panel.")
    print("   The ADB port is already fixed in the onboard computer's memory (VHAL) forever!\n")
    print(f"{C_CYAN}WHERE TO GO NEXT?{C_RESET}")
    print(f" {C_GREEN}[1]{C_RESET} Open web store {C_BOLD}EX5 Apps{C_RESET} (https://ex5app.wingie.ru/ — software by @wingus via browser)")
    print(f" {C_WHITE}[2]{C_RESET} Open web service {C_BOLD}GeelyTune{C_RESET} (https://geelytune.github.io — HU tweaks)")
    print(f" {C_GRAY}[0] Back to main menu{C_RESET}\n")

    ans = safe_input(f"{C_CYAN}Choose action [1, 2, 0] > {C_RESET}", default="1").strip()
    if ans == "1":
        print(f"\n{C_CYAN}Freeing the USB port (finishing background adb.exe processes)...{C_RESET}")
        stop_adb_server()
        print(f"{C_GREEN}[OK] ADB service stopped. Port fully free for the browser (WebUSB)!{C_RESET}")
        webbrowser.open("https://ex5app.wingie.ru/")
        print(f"{C_WHITE}In the opened tab press 'Connect' and install software right from the browser.{C_RESET}")
        time.sleep(2)
    elif ans == "2":
        print(f"\n{C_CYAN}Freeing the USB port (finishing background adb.exe processes)...{C_RESET}")
        stop_adb_server()
        print(f"{C_GREEN}[OK] ADB service stopped. Port fully free for the browser (WebUSB)!{C_RESET}")
        webbrowser.open("https://geelytune.github.io")
        print(f"{C_WHITE}In the opened tab press 'Connect' and choose your vehicle.{C_RESET}")
        time.sleep(2)


def run_parrot_trust_wizard():
    """Wizard for installing an APK on early firmware (pre-2.1.4.5) via Parrot Trust."""
    clear_screen()
    print_banner()
    print(f"\n{C_CYAN}{C_BOLD}[*] INSTALLING APK VIA PARROT TRUST (FOR EARLY FIRMWARES < 2.1.4.5){C_RESET}\n")
    print(f"{C_YELLOW}ATTENTION:{C_RESET}")
    print(" • This tool is needed ONLY for early firmware (before 2.1.4.5),")
    print("   where the Parrot check is hardcoded and has no global switch.")
    print(f" • {C_GREEN}If you have firmware 2.1.4.5+ or 2.2.0 — YOU DON'T NEED THIS!{C_RESET}")
    print("   (use item [2] in the menu, and any APK will install without restrictions).\n")

    # Look for any apk files in workspace or core
    found_apks = []
    root_dir = os.path.dirname(CURRENT_DIR)
    for search_dir in [root_dir, CURRENT_DIR]:
        if os.path.isdir(search_dir):
            for f in os.listdir(search_dir):
                if f.lower().endswith(".apk") and not f.startswith("."):
                    full_p = os.path.join(search_dir, f)
                    if full_p not in found_apks:
                        found_apks.append(full_p)

    if found_apks:
        print(f"{C_WHITE}APK files found in the project:{C_RESET}")
        for idx, apk in enumerate(found_apks, 1):
            print(f" [{idx}] {os.path.basename(apk)}")
        print()

    apk_input = safe_input(f"{C_CYAN}Enter path to APK file (or number from the list above, 0 - Cancel) > {C_RESET}").strip()
    if apk_input in ["0", "", "q"]:
        return

    selected_apk = None
    if apk_input.isdigit() and 1 <= int(apk_input) <= len(found_apks):
        selected_apk = found_apks[int(apk_input) - 1]
    elif os.path.isfile(apk_input.strip('"').strip("'")):
        selected_apk = os.path.abspath(apk_input.strip('"').strip("'"))
    else:
        print(f"\n{C_RED}[!] File not found: {apk_input}{C_RESET}")
        time.sleep(2)
        return

    print(f"\n{C_WHITE}Selected file: {C_CYAN}{selected_apk}{C_RESET}")
    ans = safe_input(f"{C_CYAN}Start installation via Parrot Trust? [Enter - Yes, 0 - Cancel] > {C_RESET}").strip()
    if ans == "0":
        return

    run_interactive_task(
        STATE,
        lambda: worker_install_via_parrot_trust(selected_apk),
        f"Installing {os.path.basename(selected_apk)} via Parrot Trust"
    )


def _ensure_unlocked_before_browser():
    """Automatically checks & unlocks Parrot/verifier before opening GeelyTune or EX5 Apps."""
    check_devices()
    if STATE.device_state == "connected" and STATE.last_test is None:
        test_adb_connection()
    lt = getattr(STATE, "last_test", None) or {}
    if STATE.device_state == "connected" and (lt.get("parrot_locked") or lt.get("verifier_active")):
        print(f"\n{C_YELLOW}{C_BOLD}[!] Signature check (Parrot / verifier) is still active on the HU — removing automatically before launch...{C_RESET}")
        time.sleep(1.5)
        run_quick_unlock(auto_confirm=True, skip_post_prompt=True)
        return STATE.status == "success"
    return True


def handle_browser_session(url, site_name, is_geelytune=False):
    """
    Handles launching a browser WebUSB tool, pausing ADB to free the USB port,
    and reliably reclaiming the ADB connection when the user returns.
    """
    if not _ensure_unlocked_before_browser():
        return
    play_sound("step")
    stop_adb_server()
    STATE.log(f"ADB service stopped. Preparing {site_name}: {url}", "success")
    render_browser_session_screen(url, site_name, is_geelytune=is_geelytune)

    site_label = "GeelyTune (GT)" if is_geelytune else site_name
    browser_opened_msg = ""
    while True:
        if browser_opened_msg:
            render_browser_session_screen(url, site_name, is_geelytune=is_geelytune)
            print(browser_opened_msg)
        print(f"  {C_GREEN}{C_BOLD}[1]{C_RESET} Go to site {site_label} (open in browser)")
        print(f"  {C_CYAN}{C_BOLD}[2]{C_RESET} Back to menu and reclaim ADB")
        act = safe_input(f"\n{C_CYAN}Choose action [1-2] > {C_RESET}", default="").strip()

        if act == "1":
            webbrowser.open(url)
            STATE.log(f"Opened site {site_name}: {url}", "info")
            browser_opened_msg = (
                f"{C_GREEN}[OK] Browser opened:{C_RESET} {url}\n"
                f"{C_GRAY}When you finish working on the site, close the tab (or press 'Disconnect') and choose [2].{C_RESET}\n"
            )
            continue

        if act not in ("2", "0"):
            continue

        print(f"\n{C_CYAN}[*] Finishing browser work and reclaiming ADB control back...{C_RESET}")

        if reclaim_adb_connection(retries=3, delay=0.7, force_usb_reset=True):
            play_sound("success")
            print(f"\n{C_GREEN}{C_BOLD}✅ [SUCCESS] Connection to HU successfully reclaimed! ADB is active.{C_RESET}")
            STATE.log("Connection to HU successfully reclaimed after browser.", "success")
            test_adb_connection()
            time.sleep(1.0)
        else:
            STATE.log("Exiting browser mode (if the HU is not online — when starting ADB items the port will be picked up automatically).", "info")
            time.sleep(0.8)
        break


def handle_ex5apps_proxy_session():
    """Launches EX5 Apps with local batch queue overlay (no WebUSB drops) or classic direct mode."""
    if not _ensure_unlocked_before_browser():
        return
    play_sound("step")
    clear_screen()
    print_banner()
    print(f"\n{C_GREEN}{C_BOLD}[*] EX5 APPS STORE (@wingus) — CONVENIENT BATCH INSTALLATION{C_RESET}\n")
    print(f"{C_WHITE}In normal browser mode WebUSB resets when switching between apps.{C_RESET}")
    print(f"{C_GREEN}Smart overlay solves this problem:{C_RESET}")
    print(" • Browse any sections and check '+ Add to queue' as many programs as you like.")
    print(" • Before starting you'll see the whole list, time estimate and can leave the laptop in the car.")
    print(" • The program itself downloads APKs from ex5app.wingie.ru, verifies integrity and installs them one by one via ADB.")
    print(" • On cable drop or HU sleep installation pauses and continues automatically.\n")
    print(f"  {C_GREEN}{C_BOLD}[1]{C_RESET} Open EX5 Apps with queue and checkboxes (recommended)")
    print(f"  {C_WHITE}[2]{C_RESET} Open regular site ex5app.wingie.ru directly (WebUSB mode)")
    print(f"  {C_GRAY}[0]{C_RESET} Back to main menu\n")

    act = safe_input(f"{C_CYAN}Choose mode [1, 2, 0] > {C_RESET}", default="1").strip()
    if act == "0":
        return
    if act == "2":
        handle_browser_session("https://ex5app.wingie.ru/", "EX5 Apps app catalog (@wingus)", is_geelytune=False)
        return

    try:
        srv, proxy_url = start_store_proxy()
    except Exception as e:
        print(f"\n{C_RED}[!] Failed to start local store server: {e}{C_RESET}")
        time.sleep(2)
        return

    webbrowser.open(proxy_url + "?gt_splash=1")
    STATE.log(f"Smart EX5 Apps installer launched: {proxy_url}", "success")

    clear_screen()
    print_banner()
    print(f"\n{C_GREEN}{C_BOLD}[OK] EX5 APPS STORE WITH QUEUE IS OPEN IN THE BROWSER!{C_RESET}")
    print(f"{C_CYAN}Address:{C_RESET} {proxy_url}\n")
    print(f"{C_WHITE}HOW TO USE:{C_RESET}")
    print(" 1. In the browser mark needed apps with '+ Add to queue' (in any sections).")
    print(" 2. On the bottom panel press 'Install selected' ➔ check the list ➔ 'Start installation'.")
    print(" 3. Wait for completion (live progress per app is shown in the browser).\n")
    print(f"{C_GRAY}Don't close this console window while downloading and installing.{C_RESET}\n")

    while True:
        cmd = safe_input(f"{C_CYAN}Press Enter or [0] when you finish installation in the store > {C_RESET}", default="0").strip()
        snap = QUEUE_MGR.get_snapshot()
        if snap.get("status") == "running":
            print(f"{C_YELLOW}[!] Attention: queue installation is still running ({snap.get('message')}).{C_RESET}")
            conf = safe_input(f"{C_CYAN}Stop the queue and exit to menu? [1 - Wait for completion, 0 - Stop and exit] > {C_RESET}", default="1").strip()
            if conf == "0":
                QUEUE_MGR.request_cancel()
                time.sleep(0.5)
                break
            continue
        break

    try:
        srv.shutdown()
        srv.server_close()
    except Exception:
        pass
    test_adb_connection()


def wait_for_cable_and_unlock():
    """Live USB wait + checklist for cars that already had ADB opened earlier (never runs Factory Reset)."""
    clear_screen()
    print_banner()
    print(f"\n{C_YELLOW}{C_BOLD}[*] SEARCHING FOR VEHICLE OVER USB (FOR ALREADY OPENED ADB){C_RESET}\n")
    print(f"{C_WHITE}Factory reset and jumper are NOT needed here. Check 2 things:{C_RESET}")
    print("  1. Unplug and firmly plug in the USB cable into the car connector itself.")
    print(f"  2. Make sure {C_BOLD}ADB-Toggle / GeelyTune{C_RESET} has {C_GREEN}'Debugging / ADB'{C_RESET} enabled, NOT 'Storage / Flash drive'.\n")
    print(f"{C_CYAN}Waiting for the HU to appear (press Ctrl+C to return to menu)...{C_RESET}\n")

    try:
        if reclaim_adb_connection(retries=1, delay=0.5, force_usb_reset=True):
            play_sound("success")
            print(f"{C_GREEN}[OK] Vehicle found! Starting check and configuration...{C_RESET}")
            time.sleep(0.8)
            run_interactive_task(STATE, test_adb_connection, "Connection diagnostics and HU status check")
            lt = getattr(STATE, "last_test", None) or {}
            if STATE.status == "success" and STATE.device_state == "connected" and lt.get("needs_unlock"):
                run_quick_unlock(auto_confirm=True)
            return

        for sec in range(60):
            code, out, _ = run_adb(["get-state"], timeout=2)
            if code == 0 and out.strip() == "device":
                play_sound("success")
                print(f"\n{C_GREEN}{C_BOLD}[OK] Vehicle is online! Checking status...{C_RESET}")
                time.sleep(0.8)
                run_interactive_task(STATE, test_adb_connection, "Connection diagnostics and HU status check")
                lt = getattr(STATE, "last_test", None) or {}
                if STATE.status == "success" and STATE.device_state == "connected" and lt.get("needs_unlock"):
                    run_quick_unlock(auto_confirm=True)
                return
            sys.stdout.write(f"\r  Waiting for USB connection... ({sec + 1}/60 sec) ")
            sys.stdout.flush()
            time.sleep(1.0)
        print(f"\n\n{C_YELLOW}[!] Device did not appear in 60 sec. If ADB was never opened on the car — choose Item [1].{C_RESET}")
        time.sleep(2.5)
    except KeyboardInterrupt:
        print(f"\n{C_GRAY}Search cancelled, returning to menu.{C_RESET}")
        time.sleep(0.6)


def main():
    init_terminal()
    clear_screen()
    W = get_terminal_width()
    print_banner(W)
    render_author_disclaimer(W)
    print()
    ans = safe_input(f"{C_CYAN}Do you accept the terms and are ready to continue? [Enter - Accept and go to Help, 0 - Exit] > {C_RESET}", default="1").strip()
    if ans == "0":
        render_exit_screen(seconds=2)
        sys.exit(0)

    # Transition to help screen first, as requested
    clear_screen()
    render_help_screen()

    clear_screen()
    print_banner()
    print(f"\n{C_CYAN}Initializing modules and checking ADB...{C_RESET}")

    locate_or_download_adb()
    check_devices()

    # Automatic quick test on startup if device is visible
    if STATE.device_state == "connected":
        test_adb_connection()

    classic_mode = False
    while True:
        check_devices()
        if STATE.device_state == "connected" and STATE.last_test is None:
            test_adb_connection()

        t_snap = STATE.last_test or {}
        connected = t_snap.get("connected", STATE.device_state == "connected")
        needs_unlock = t_snap.get("needs_unlock", True)

        clear_screen()
        print_banner()
        render_diagnostic_card(STATE)
        render_menu(STATE, classic_mode=classic_mode)
        render_recent_logs(STATE, count=4)

        if classic_mode:
            prompt_str = f"\n{C_CYAN}{C_BOLD}Choose item [0-8, T, M - Smart menu] > {C_RESET}"
        elif connected and needs_unlock:
            prompt_str = f"\n{C_GREEN}{C_BOLD}Press Enter (finish everything automatically) or choose [2-5, M, 0] > {C_RESET}"
        elif connected:
            prompt_str = f"\n{C_GREEN}{C_BOLD}Press Enter (GeelyTune) or choose [2 - Store, 3, M, 0] > {C_RESET}"
        else:
            prompt_str = f"\n{C_CYAN}{C_BOLD}Choose your situation [1 - First time, 2 - Already opened, 3, M, 0] > {C_RESET}"

        choice = safe_input(prompt_str, default="").strip()
        clow = choice.lower()

        if clow in ["m"]:
            play_sound("step")
            classic_mode = not classic_mode
            continue

        if clow in ["t", "trust"]:
            play_sound("step")
            run_parrot_trust_wizard()
            continue
        elif clow in ["7", "s"]:
            enabled = toggle_sound()
            status_str = "ON" if enabled else "OFF"
            STATE.log(f"Sound effects: {status_str}", "info")
            continue
        elif clow in ["8", "?", "help", "h"]:
            play_sound("step")
            render_help_screen()
            continue
        elif clow in ["0", "q", "exit", "quit"]:
            conf = safe_input(f"\n{C_YELLOW}Confirm exiting the program [0 - Exit, Enter / 1 - Stay in menu] > {C_RESET}", default="1").strip()
            if conf in ["0", "y", "yes"]:
                play_sound("step")
                stop_adb_server()
                render_exit_screen(seconds=3)
                break
            continue

        if classic_mode:
            if choice == "1":
                play_sound("step"); run_full_wizard()
            elif choice == "2":
                play_sound("step"); run_quick_unlock()
            elif choice == "3":
                play_sound("step")
                run_interactive_task(STATE, test_adb_connection, "Connection diagnostics and HU status check")
                lt = getattr(STATE, "last_test", None) or {}
                if STATE.status == "success" and STATE.device_state == "connected" and lt.get("needs_unlock"):
                    print(f"\n{C_YELLOW}{C_BOLD}[!] Diagnostics found active protection — starting restriction removal automatically...{C_RESET}")
                    time.sleep(1.2)
                    run_quick_unlock(auto_confirm=True)
            elif choice == "4":
                handle_browser_session("https://geelytune.github.io", "GeelyTune (HU tweaks and assistant)", is_geelytune=True)
            elif choice == "5":
                handle_ex5apps_proxy_session()
            elif choice == "6":
                play_sound("step")
                run_interactive_task(STATE, kill_adb_processes, "Restarting ADB service")
                try: check_devices()
                except Exception as e: STATE.log(f"Device check error: {e}", "warning")
            else:
                time.sleep(0.2)
        elif connected and needs_unlock:
            if choice in ["", "1"]:
                play_sound("step"); run_quick_unlock(auto_confirm=True)
            elif choice == "2":
                play_sound("step")
                run_interactive_task(STATE, test_adb_connection, "Connection diagnostics and HU status check")
            elif choice in ["3", "6"]:
                play_sound("step")
                run_interactive_task(STATE, lambda: reclaim_adb_connection(retries=2, delay=0.7, force_usb_reset=True), "Restarting ADB service")
            elif choice == "4":
                handle_browser_session("https://geelytune.github.io", "GeelyTune (HU tweaks and assistant)", is_geelytune=True)
            elif choice == "5":
                handle_ex5apps_proxy_session()
            else:
                time.sleep(0.2)
        elif connected:
            if choice in ["", "1", "4"]:
                handle_browser_session("https://geelytune.github.io", "GeelyTune (HU tweaks and assistant)", is_geelytune=True)
            elif choice in ["2", "5"]:
                handle_ex5apps_proxy_session()
            elif choice == "3":
                play_sound("step")
                run_interactive_task(STATE, test_adb_connection, "Connection diagnostics and HU status check")
            elif choice == "6":
                play_sound("step")
                run_interactive_task(STATE, kill_adb_processes, "Restarting ADB service")
            else:
                time.sleep(0.2)
        else:
            if choice == "1":
                play_sound("step"); run_full_wizard()
            elif choice == "2":
                play_sound("step"); wait_for_cable_and_unlock()
            elif choice in ["3", "6"]:
                play_sound("step")
                run_interactive_task(STATE, lambda: reclaim_adb_connection(retries=2, delay=0.7, force_usb_reset=True), "Searching for vehicle and restarting ADB")
                check_devices()
            elif choice == "5":
                handle_ex5apps_proxy_session()
            else:
                time.sleep(0.2)



if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        print(f"\n\033[91m[!] CRITICAL APPLICATION ERROR:\033[0m {e}")
        traceback.print_exc()
        print("\nPress Enter to exit...")
        try:
            input()
        except Exception:
            pass