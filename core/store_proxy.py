"""
Local Reverse Proxy & Batch Queue Installer for EX5 Apps (https://ex5app.wingie.ru/)
Zero-dependency implementation using Python standard library (http.server, urllib, threading, zipfile).
Allows browsing all categories on ex5app.wingie.ru, checking multiple apps into a persistent queue,
and downloading + installing them sequentially via native ADB without WebUSB drops.
"""

import os
import re
import json
import time
import http.client
import tempfile
import threading
import urllib.request
import urllib.error
import urllib.parse
import zipfile
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn

import engine
from sound import play_sound

UPSTREAM_BASE = "https://ex5app.wingie.ru"

# Helpful English hints for apps with missing or vague descriptions on ex5app.wingie.ru
EXTRA_DESCRIPTIONS = {
    "6": "GSW utility for quickly enabling and holding ADB debugging right on the HU.",
    "14": "Test of GPS/GLONASS satellite reception, coordinate accuracy and antenna operation.",
    "19": "Speed, camera and limit broadcast to the cluster and HUD projection.",
    "25": "Popular music streaming service (VPN required outside Russia).",
    "29": "Online cinema with movies and series for the car screen.",
    "30": "GPS receiver from phone on the HU (if the car's built-in GPS catches poorly).",
    "31": "Installed on PHONE: shares precise GPS from the phone to the car screen.",
    "34": "Ad-free YouTube client with 4K support and background playback.",
    "41": "Yandex Browser (adapted version from 4PDA for the HU screen).",
    "43": "Hidden engineering app of vehicle settings (accessible from the main screen).",
    "51": "VPN client (AmneziaWG / OpenVPN) right on the HU for YouTube, Spotify etc.",
    "52": "Universal video/audio player from a flash drive (reads any formats, HDPI scaling).",
    "59": "Anti-radar and camera warnings, adapted for GeelyTune.",
    "61": "Music player with Yandex Music, VK, Deezer support and track downloads.",
    "66": "Utility for working with the hardware GPS module and geolocation accuracy on the HU.",
    "69": "Sound, equalizer and audio profile settings for stock Geely acoustics.",
    "70": "Navigation accuracy improvement (Fusion GPS) when satellite reception is poor.",
    "71": "Monitoring of EV/hybrid parameters (battery, consumption, telemetry).",
    "73": "Quick screenshots of the car multimedia screen with a single touch.",
    "74": "Convenient widget and event calendar for the HU desktop.",
    "75": "Telegram integration and notifications on the car screen.",
    "76": "Extended desktop with configurable widgets and icon grid.",
    "77": "Real range and remaining charge widget on the main screen.",
    "78": "Assistant and automatic comfort scenarios for the car.",
    "79": "Auto-scenario constructor at start/drive (by @dzero75).",
    "80": "Helper for stable Wi-Fi auto-connection and hotspot on the HU.",
    "82": "Convenient file manager for the HU (working with flash drives, memory and APKs).",
    "83": "Installed on PHONE: remote control of HU multimedia (pair with #84).",
    "84": "Remote control receiver on the HU from a smartphone (pair with #83).",
    "85": "Lightweight fast version of Yandex Music for the car screen.",
    "86": "Displaying navigation and notification icons on HUD projection and cluster.",
    "89": "Music player and playback widget from the CarLyx project.",
}


class _QueueManager:
    """Manages persistent queue execution, parallel APK downloads, and ADB disconnect recovery."""

    def __init__(self):
        self.lock = threading.Lock()
        self.status = "idle"  # idle, running, done, cancelled
        self.message = ""
        self.adb_paused = False
        self.cancel_requested = False
        self.items = []
        self.installed_packages = set()
        self.connected = False
        self.started_at = 0.0
        self.finished_at = 0.0
        self.size_cache = {}  # app_id -> int bytes
        self._last_adb_poll = 0.0

    def get_app_size(self, app_id):
        app_id = str(app_id)
        with self.lock:
            if app_id in self.size_cache:
                return self.size_cache[app_id]
        try:
            req = urllib.request.Request(f"{UPSTREAM_BASE}/apps/{app_id}/base.apk", method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
            resp = urllib.request.urlopen(req, timeout=8)
            sz = int(resp.headers.get("Content-Length") or 0)
            if sz > 0:
                with self.lock:
                    self.size_cache[app_id] = sz
            return sz
        except Exception:
            return 0

    def get_app_sizes(self, app_ids):
        ids = [str(i) for i in app_ids if str(i).isdigit()]
        if not ids:
            return {}
        results = {}
        missing = []
        with self.lock:
            for i in ids:
                if i in self.size_cache:
                    results[i] = self.size_cache[i]
                else:
                    missing.append(i)
        if missing:
            conn = None
            try:
                conn = http.client.HTTPSConnection("ex5app.wingie.ru", timeout=6)
                for i in missing:
                    sz = 0
                    for _ in range(2):
                        try:
                            conn.request("HEAD", f"/apps/{i}/base.apk", headers={"User-Agent": "Mozilla/5.0", "Connection": "keep-alive"})
                            resp = conn.getresponse()
                            resp.read()
                            sz = int(resp.getheader("Content-Length") or 0)
                            break
                        except Exception:
                            try:
                                conn.close()
                            except Exception:
                                pass
                            conn = http.client.HTTPSConnection("ex5app.wingie.ru", timeout=6)
                    if sz > 0:
                        with self.lock:
                            self.size_cache[i] = sz
                    results[i] = sz
            except Exception:
                pass
            finally:
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass
        return results

    def refresh_device_state(self, force=False):
        now = time.time()
        with self.lock:
            if not force and (now - self._last_adb_poll) < 4.0:
                return
            self._last_adb_poll = now
        code, out, _ = engine.run_adb(["get-state"], timeout=3)
        connected = (code == 0 and out.strip() == "device")
        pkgs = set()
        if connected:
            c2, p_out, _ = engine.run_adb(["shell", "pm", "list", "packages"], timeout=6)
            if c2 == 0 and p_out:
                for line in p_out.splitlines():
                    line = line.strip()
                    if line.startswith("package:"):
                        pkgs.add(line[8:].strip())
        with self.lock:
            self.connected = connected
            if pkgs:
                self.installed_packages = pkgs
        return connected, pkgs

    def get_snapshot(self):
        with self.lock:
            return {
                "status": self.status,
                "message": self.message,
                "adb_paused": self.adb_paused,
                "cancel_requested": self.cancel_requested,
                "connected": self.connected,
                "installed_packages": sorted(self.installed_packages),
                "items": [dict(it) for it in self.items],
                "elapsed_sec": int((self.finished_at or time.time()) - self.started_at) if self.started_at else 0,
            }

    def start_queue(self, raw_items):
        with self.lock:
            if self.status == "running":
                return False, "Queue is already running"
            if not raw_items:
                return False, "App list is empty"
            self.status = "running"
            self.cancel_requested = False
            self.adb_paused = False
            self.started_at = time.time()
            self.finished_at = 0.0
            self.message = "Preparing to download and install..."
            self.items = []
            for it in raw_items:
                self.items.append({
                    "id": str(it.get("id", "")),
                    "title": str(it.get("title", f"App #{it.get('id', '?')}")),
                    "package": str(it.get("package", "")),
                    "size_bytes": int(it.get("sizeBytes") or 0),
                    "state": "pending",  # pending, downloading, downloaded, waiting_adb, installing, done, error, skipped
                    "progress": 0,
                    "detail": "In queue",
                    "_tmp_path": None,
                })
        t = threading.Thread(target=self._run_worker, daemon=True)
        t.start()
        return True, "OK"

    def request_cancel(self):
        with self.lock:
            if self.status == "running":
                self.cancel_requested = True
                self.message = "Stopping after the current app finishes..."

    def _update_item(self, idx, **kwargs):
        with self.lock:
            if 0 <= idx < len(self.items):
                self.items[idx].update(kwargs)

    def _fetch_app_meta(self, app_id):
        """Fetches /apps/<id> HTML and parses embedded store-app-data JSON."""
        url = f"{UPSTREAM_BASE}/apps/{app_id}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        html = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", errors="replace")
        m = re.search(r'<script[^>]*id=["\']store-app-data["\'][^>]*>(.*?)</script>', html, re.S)
        if not m:
            return {"package": "", "apk_url": f"/apps/{app_id}/base.apk", "size": 0}
        data = json.loads(m.group(1))
        return data

    def _download_apk_verified(self, idx, app_id):
        """Downloads APK to temp .part file with Content-Length & ZIP verification and 3 retries."""
        meta = self._fetch_app_meta(app_id)
        apk_rel = meta.get("apk_url") or f"/apps/{app_id}/base.apk"
        apk_url = apk_rel if apk_rel.startswith("http") else (UPSTREAM_BASE + apk_rel)
        pkg_name = meta.get("package") or ""
        if pkg_name:
            self._update_item(idx, package=pkg_name)

        tmp_dir = tempfile.gettempdir()
        part_path = os.path.join(tmp_dir, f"geely_ex5app_{app_id}.apk.part")
        final_path = os.path.join(tmp_dir, f"geely_ex5app_{app_id}.apk")

        for attempt in range(1, 4):
            if self.cancel_requested:
                return None, "Cancelled by user"
            try:
                self._update_item(idx, state="downloading", progress=0, detail=f"Downloading (attempt {attempt}/3)...")
                req = urllib.request.Request(apk_url, headers={"User-Agent": "Mozilla/5.0"})
                resp = urllib.request.urlopen(req, timeout=25)
                expected = int(resp.headers.get("Content-Length") or meta.get("size") or 0)
                if expected > 0:
                    self._update_item(idx, size_bytes=expected)

                received = 0
                dl_t0 = time.perf_counter()
                last_ui = dl_t0
                with open(part_path, "wb") as f:
                    while True:
                        if self.cancel_requested:
                            return None, "Cancelled by user"
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        f.write(chunk)
                        received += len(chunk)
                        now_t = time.perf_counter()
                        if now_t - last_ui >= 0.4 or received == expected:
                            last_ui = now_t
                            dt = max(0.1, now_t - dl_t0)
                            kbs = (received / 1024.0) / dt
                            spd_str = f"{kbs / 1024.0:.1f} MB/s" if kbs >= 1024 else f"{int(kbs)} KB/s"
                            rec_mb = received / 1048576.0
                            if expected > 0:
                                exp_mb = expected / 1048576.0
                                pct = min(99, int(received * 100 / expected))
                                self._update_item(idx, progress=pct, detail=f"Downloading {pct}% • {rec_mb:.1f}/{exp_mb:.1f} MB • {spd_str}")
                            else:
                                self._update_item(idx, progress=50, detail=f"Downloading {rec_mb:.1f} MB • {spd_str}")

                if expected > 0 and received != expected:
                    raise IOError(f"Incomplete file: {received} of {expected} bytes")

                # Verify valid APK (ZIP structure) before touching the car
                if not zipfile.is_zipfile(part_path):
                    raise IOError("Downloaded file is corrupted (not a valid APK)")

                os.replace(part_path, final_path)
                self._update_item(idx, state="downloaded", progress=100, detail="Downloaded and verified, waiting for install", _tmp_path=final_path)
                return final_path, ""
            except Exception as e:
                if os.path.isfile(part_path):
                    try:
                        os.remove(part_path)
                    except Exception:
                        pass
                if attempt < 3:
                    self._update_item(idx, detail=f"Network failure ({e}), retry in 3 sec...")
                    time.sleep(3)
                else:
                    return None, f"Download error: {e}"
        return None, "Failed to download"

    def _wait_for_adb_online(self, idx):
        """Ensures HU is connected before installing; pauses cleanly if car sleeps or USB drops."""
        c, out, _ = engine.run_adb(["get-state"], timeout=3)
        if c == 0 and out.strip() == "device":
            with self.lock:
                self.adb_paused = False
            return True

        with self.lock:
            self.adb_paused = True
            self.message = "Connection to HU lost! Press the brake pedal or fix the USB cable..."
        self._update_item(idx, state="waiting_adb", detail="No connection to HU — press brake or fix the cable...")
        engine.reclaim_adb_connection(retries=2, delay=0.8)

        while not self.cancel_requested:
            c, out, _ = engine.run_adb(["get-state"], timeout=3)
            if c == 0 and out.strip() == "device":
                with self.lock:
                    self.adb_paused = False
                    self.message = "Connection to HU restored! Continuing installation..."
                return True
            time.sleep(2.5)
        return False

    def _run_worker(self):
        total = len(self.items)
        # Prepare HU verifiers once before queue
        if self._wait_for_adb_online(0):
            engine.run_adb(["shell", "settings put global verifier_verify_adb_installs 0"], timeout=5)
            engine.run_adb(["shell", "settings put global package_verifier_enable 0"], timeout=5)
            engine.run_adb(["shell", "setprop persist.flyme.appstore.verify false"], timeout=5)

        # Bounded 2-thread download pipeline ahead of sequential ADB install
        download_events = [threading.Event() for _ in range(total)]
        download_results = {}
        sem = threading.Semaphore(2)

        def dl_task(idx, app_id):
            with sem:
                if self.cancel_requested:
                    download_results[idx] = (None, "Cancelled")
                else:
                    download_results[idx] = self._download_apk_verified(idx, app_id)
                download_events[idx].set()

        dl_threads = []
        for i in range(total):
            t = threading.Thread(target=dl_task, args=(i, self.items[i]["id"]), daemon=True)
            t.start()
            dl_threads.append(t)

        for i in range(total):
            if self.cancel_requested:
                self._update_item(i, state="skipped", detail="Skipped (stopped by user)")
                continue

            with self.lock:
                self.message = f"[{i + 1}/{total}] Waiting for download: {self.items[i]['title']}..."
            download_events[i].wait()
            apk_path, err_msg = download_results.get(i, (None, "Unknown error"))

            if not apk_path:
                state_val = "skipped" if self.cancel_requested else "error"
                self._update_item(i, state=state_val, detail=err_msg)
                continue

            try:
                if not self._wait_for_adb_online(i):
                    self._update_item(i, state="skipped", detail="Cancelled (no connection to HU)")
                    continue

                with self.lock:
                    self.message = f"[{i + 1}/{total}] Installing on HU: {self.items[i]['title']}..."
                self._update_item(i, state="installing", progress=100, detail="Installing on head unit (adb install)...")

                c1, o1, e1 = engine.run_adb(["install", "-r", "--user", "10", apk_path], timeout=120)
                comb = f"{o1} {e1}".strip()
                if c1 == 0 and "Success" in comb:
                    self._update_item(i, state="done", detail="Installed successfully")
                else:
                    c2, o2, e2 = engine.run_adb(["install", "-r", apk_path], timeout=120)
                    comb2 = f"{o2} {e2}".strip()
                    if "Success" in comb2:
                        self._update_item(i, state="done", detail="Installed successfully")
                    elif "NO_CERTIFICATES" in (comb + comb2).upper():
                        self._update_item(i, detail="Early HU: installing via Parrot Trust...")
                        engine.worker_install_via_parrot_trust(apk_path, self.items[i]["title"])
                        if engine.STATE.status == "error":
                            self._update_item(i, state="error", detail=engine.STATE.status_message)
                        else:
                            self._update_item(i, state="done", detail="Installed (Parrot Trust)")
                    else:
                        short_err = (comb2 or comb or "ADB error").splitlines()[0][:120]
                        self._update_item(i, state="error", detail=short_err)
            finally:
                if apk_path and os.path.isfile(apk_path):
                    try:
                        os.remove(apk_path)
                    except Exception:
                        pass

        self.refresh_device_state()
        with self.lock:
            self.finished_at = time.time()
            done_cnt = sum(1 for it in self.items if it["state"] == "done")
            err_cnt = sum(1 for it in self.items if it["state"] == "error")
            if self.cancel_requested:
                self.status = "cancelled"
                self.message = f"Stopped. Installed: {done_cnt}, errors: {err_cnt}"
            else:
                self.status = "done"
                self.message = f"Done! Installed: {done_cnt} of {total}" + (f", errors: {err_cnt}" if err_cnt else "")
        play_sound("success")


QUEUE_MGR = _QueueManager()


_OVERLAY_HTML = r"""
<style>
  .store-tile { position: relative !important; transition: box-shadow 0.15s ease, border-color 0.15s ease; }
  .store-tile.gt-tile-selected { box-shadow: 0 0 0 2px #22c55e !important; border-color: #22c55e !important; }
  .store-tile .tile-title { padding-right: 34px !important; }
  .gt-q-check {
    position: absolute; top: 10px; right: 10px; z-index: 6;
    width: 26px; height: 26px; padding: 0; border-radius: 7px;
    border: 2px solid #64748b; background: rgba(15, 23, 42, 0.85); color: #cbd5e1;
    display: inline-flex; align-items: center; justify-content: center;
    font-size: 15px; font-weight: 800; line-height: 1; cursor: pointer;
    transition: all 0.15s ease;
  }
  .gt-q-check:hover { border-color: #22c55e; color: #4ade80; transform: scale(1.06); }
  .gt-q-check.gt-selected { background: #16a34a; border-color: #22c55e; color: #ffffff; }
  .gt-q-btn {
    display: inline-flex; align-items: center; gap: 6px;
    margin-top: 10px; padding: 8px 16px; border-radius: 10px;
    border: 1px solid #16a34a; background: #052e16; color: #4ade80;
    font-size: 14px; font-weight: 700; cursor: pointer;
    transition: all 0.15s ease;
  }
  .gt-q-btn.gt-selected { background: #16a34a; color: #fff; border-color: #22c55e; }
  .gt-q-btn:hover { filter: brightness(1.15); }
  .gt-extra-hint {
    display: block; margin-top: 6px; padding: 5px 8px; border-radius: 6px;
    background: rgba(14, 165, 233, 0.12); border-left: 3px solid #38bdf8;
    color: #0284c7; font-size: 11.5px; line-height: 1.35;
  }
  @media (prefers-color-scheme: dark) {
    .gt-extra-hint { color: #bae6fd; }
  }
  #gt-floating-bar {
    position: fixed; bottom: 16px; left: 50%; transform: translateX(-50%);
    z-index: 99990; display: flex; align-items: center; gap: 14px; flex-wrap: wrap;
    padding: 12px 18px; border-radius: 14px;
    background: #0f172a; color: #f8fafc; border: 1px solid #334155;
    box-shadow: 0 12px 32px rgba(0,0,0,0.45); font-family: system-ui, sans-serif; font-size: 14px;
  }
  .gt-bar-btn {
    padding: 8px 14px; border-radius: 8px; border: none; font-weight: 700; cursor: pointer; font-size: 13px;
  }
  .gt-btn-go { background: #16a34a; color: #fff; }
  .gt-btn-go:disabled { background: #334155; color: #94a3b8; cursor: not-allowed; }
  .gt-btn-clr { background: #1e293b; color: #cbd5e1; border: 1px solid #475569; }
  .gt-modal-bg {
    position: fixed; inset: 0; background: rgba(2,6,23,0.78); z-index: 99999;
    display: none; align-items: center; justify-content: center; padding: 16px;
    font-family: system-ui, sans-serif;
  }
  .gt-modal {
    width: 100%; max-width: 620px; max-height: 85vh; overflow-y: auto;
    background: #0f172a; color: #f1f5f9; border: 1px solid #334155;
    border-radius: 16px; padding: 22px; box-shadow: 0 20px 50px rgba(0,0,0,0.6);
  }
  .gt-list-row {
    display: flex; justify-content: space-between; align-items: center; gap: 10px;
    padding: 8px 10px; border-bottom: 1px solid #1e293b; font-size: 13px;
  }
</style>

<div id="gt-floating-bar">
  <a href="/" id="gt-back-store" class="gt-bar-btn gt-btn-clr" style="display:none;text-decoration:none;">← Back to store</a>
  <span id="gt-adb-dot">🔌 Checking HU...</span>
  <span id="gt-q-summary">Selected: <b>0</b></span>
  <button class="gt-bar-btn gt-btn-clr" id="gt-btn-clear">Clear</button>
  <button class="gt-bar-btn gt-btn-go" id="gt-btn-review" disabled>Install selected</button>
  <a href="https://ex5app.wingie.ru/" target="_blank" style="color:#94a3b8;font-size:12px;text-decoration:underline;">Original site ↗</a>
</div>

<div class="gt-modal-bg" id="gt-modal-bg">
  <div class="gt-modal" id="gt-modal-content"></div>
</div>

<script>
(function(){
  const LS_KEY = "geely_ex5_queue_v1";
  const EXTRA_HINTS = __EXTRA_HINTS_JSON__;

  const SIZE_KEY = "gt_ex5_sizes_v1";
  function loadQ(){ try { return JSON.parse(localStorage.getItem(LS_KEY) || "[]"); } catch(e){ return []; } }
  function saveQ(q){ localStorage.setItem(LS_KEY, JSON.stringify(q)); renderBar(); }
  function loadSizes(){ try { return JSON.parse(localStorage.getItem(SIZE_KEY) || "{}"); } catch(e){ return {}; } }
  function saveSizes(m){ try { localStorage.setItem(SIZE_KEY, JSON.stringify(m)); } catch(e){} }
  function inQ(id){ return loadQ().some(x => x.id === String(id)); }
  function applySizeBadge(a, sz){
    if (!sz || sz <= 0) return;
    const existing = a.querySelector(".gt-size-tag");
    const txt = (sz / 1048576).toFixed(1) + " MB";
    if (existing) { existing.textContent = txt; return; }
    const metaBox = a.querySelector(".tile-meta") || a.querySelector(".store-tile-text");
    if (metaBox) {
      const tag = document.createElement("span");
      tag.className = "gt-size-tag";
      tag.style.cssText = "margin-left:6px;color:#38bdf8;font-weight:700;white-space:nowrap;";
      tag.textContent = txt;
      metaBox.appendChild(tag);
    }
  }
  function toggleQ(item){
    let q = loadQ();
    if (q.some(x => x.id === item.id)) q = q.filter(x => x.id !== item.id);
    else q.push(item);
    saveQ(q);
  }

  function parseSizeBytes(txt){
    // NOTE: 'МБ/КБ' patterns kept intentionally — they match size labels rendered by the
    // upstream Russian-language ex5app.wingie.ru site and must not be translated.
    const m = (txt || "").match(/([\d.,]+)\s*(МБ|MB|КБ|KB)/i);
    if (!m) return 25 * 1048576;
    const val = parseFloat(m[1].replace(",", "."));
    return /КБ|KB/i.test(m[2]) ? Math.round(val * 1024) : Math.round(val * 1048576);
  }

  function renderBar(){
    const q = loadQ();
    const sumEl = document.getElementById("gt-q-summary");
    const btnGo = document.getElementById("gt-btn-review");
    let mb = Math.round(q.reduce((s, x) => s + (x.sizeBytes || 25*1048576), 0) / 1048576);
    sumEl.innerHTML = `Selected: <b>${q.length}</b> (~${mb} MB)`;
    btnGo.disabled = q.length === 0;
  }

  function decorateCards(){
    const sizes = loadSizes();
    const missingIds = [];
    const cardMap = {};
    // 1. Index page cards (<a class="store-tile" href="/apps/123">)
    document.querySelectorAll('a[href^="/apps/"]').forEach(a => {
      const m = a.getAttribute("href").match(/^\/apps\/(\d+)/);
      if (!m || a.dataset.gtBound) return;
      a.dataset.gtBound = "1";
      const id = m[1];
      if (!cardMap[id]) cardMap[id] = [];
      cardMap[id].push(a);
      const titleEl = a.querySelector(".tile-title, h2, h3, strong") || a;
      const title = (titleEl.textContent || `App #${id}`).trim().split("\n")[0].slice(0, 60);

      if (sizes[id] > 0) {
        applySizeBadge(a, sizes[id]);
      } else if (!missingIds.includes(id)) {
        missingIds.push(id);
      }

      const sel = inQ(id);
      if (sel) a.classList.add("gt-tile-selected");

      const chk = document.createElement("button");
      chk.type = "button";
      chk.title = "Add to install queue";
      chk.className = "gt-q-check" + (sel ? " gt-selected" : "");
      chk.textContent = sel ? "✓" : "";
      chk.addEventListener("click", (ev) => {
        ev.preventDefault(); ev.stopPropagation();
        const curSizes = loadSizes();
        toggleQ({ id, title, sizeBytes: curSizes[id] || 0 });
        const nowSel = inQ(id);
        chk.className = "gt-q-check" + (nowSel ? " gt-selected" : "");
        chk.textContent = nowSel ? "✓" : "";
        a.classList.toggle("gt-tile-selected", nowSel);
        if (nowSel && !(curSizes[id] > 0)) {
          fetch(`/api/app_size?id=${id}`).then(r => r.json()).then(d => {
            if (d.sizeBytes > 0) {
              const s = loadSizes(); s[id] = d.sizeBytes; saveSizes(s);
              let q = loadQ();
              const it = q.find(x => x.id === id);
              if (it) { it.sizeBytes = d.sizeBytes; saveQ(q); }
              applySizeBadge(a, d.sizeBytes);
            }
          }).catch(() => {});
        }
      });
      a.appendChild(chk);

      if (EXTRA_HINTS[id]) {
        const textBox = a.querySelector(".store-tile-text");
        if (textBox) {
          const hint = document.createElement("span");
          hint.className = "gt-extra-hint";
          hint.textContent = "💡 " + EXTRA_HINTS[id];
          textBox.appendChild(hint);
        }
      }
    });

    if (missingIds.length > 0) {
      const chunkSize = 12;
      if (window._gtSizeAbort) { try { window._gtSizeAbort.abort(); } catch(e){} }
      const ac = new AbortController();
      window._gtSizeAbort = ac;
      window.addEventListener("beforeunload", () => { try { ac.abort(); } catch(e){} }, { once: true });
      setTimeout(async () => {
        for (let i = 0; i < missingIds.length; i += chunkSize) {
          if (ac.signal.aborted) break;
          const chunk = missingIds.slice(i, i + chunkSize);
          try {
            const r = await fetch(`/api/app_sizes?ids=${chunk.join(",")}`, { signal: ac.signal });
            const d = await r.json();
            if (d && d.sizes) {
              const s = loadSizes();
              let q = loadQ();
              let qChanged = false;
              for (const [id, sz] of Object.entries(d.sizes)) {
                if (sz > 0) {
                  s[id] = sz;
                  (cardMap[id] || []).forEach(el => applySizeBadge(el, sz));
                  const it = q.find(x => x.id === id);
                  if (it && !it.sizeBytes) { it.sizeBytes = sz; qChanged = true; }
                }
              }
              saveSizes(s);
              if (qChanged) saveQ(q);
            }
          } catch(e) {
            if (ac.signal.aborted) break;
          }
        }
      }, 350);
    }

    // 2. Detail page (/apps/123)
    const dm = location.pathname.match(/^\/apps\/(\d+)$/);
    if (dm && !document.getElementById("gt-detail-q-btn")) {
      const id = dm[1];
      const dataEl = document.getElementById("store-app-data");
      let meta = {};
      try { if (dataEl) meta = JSON.parse(dataEl.textContent); } catch(e){}
      const title = meta.title || document.title.split("·")[0].trim();
      const sizeBytes = meta.size || parseSizeBytes(document.body.innerText);

      const target = document.querySelector("h1") || document.body;
      const actRow = document.createElement("div");
      actRow.id = "gt-detail-actions";
      actRow.style.cssText = "display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:10px 0;";

      const btn = document.createElement("button");
      btn.id = "gt-detail-q-btn";
      btn.type = "button";
      btn.className = "gt-q-btn" + (inQ(id) ? " gt-selected" : "");
      btn.textContent = inQ(id) ? "✓ In install queue" : "+ Add to install queue";
      btn.addEventListener("click", () => {
        toggleQ({ id, title, package: meta.package || "", sizeBytes });
        btn.className = "gt-q-btn" + (inQ(id) ? " gt-selected" : "");
        btn.textContent = inQ(id) ? "✓ In install queue" : "+ Add to install queue";
      });
      actRow.appendChild(btn);

      const dlBtn = document.createElement("a");
      dlBtn.id = "gt-detail-dl-btn";
      dlBtn.href = `/api/download_apk?id=${id}&name=${encodeURIComponent(title)}`;
      dlBtn.setAttribute("download", "");
      dlBtn.textContent = "⬇ Download APK to PC";
      dlBtn.style.cssText = "display:inline-flex;align-items:center;gap:6px;padding:8px 14px;border-radius:10px;background:#1e293b;color:#38bdf8;border:1px solid #38bdf8;font-weight:700;font-size:13px;text-decoration:none;cursor:pointer;";
      actRow.appendChild(dlBtn);

      target.insertAdjacentElement("afterend", actRow);

      if (EXTRA_HINTS[id]) {
        const hint = document.createElement("div");
        hint.className = "gt-extra-hint";
        hint.textContent = "💡 Build tip: " + EXTRA_HINTS[id];
        actRow.insertAdjacentElement("afterend", hint);
      }
    }
  }

  let latestStatus = { connected: false, installed_packages: [], status: "idle" };
  async function pollStatus(){
    try {
      const r = await fetch("/api/status");
      latestStatus = await r.json();
      const dot = document.getElementById("gt-adb-dot");
      dot.innerHTML = latestStatus.connected
        ? '<span style="color:#4ade80;font-weight:700;">● HU online (ADB)</span>'
        : '<span style="color:#f87171;font-weight:700;">● HU not connected</span>';

      if (latestStatus.status === "running" || (document.getElementById("gt-modal-bg").style.display === "flex" && window._gtInProgress)) {
        renderProgressModal(latestStatus);
      }
      syncCardsFromQueue();
    } catch(e){}
  }

  function showConfirmModal(){
    const q = loadQ();
    if (!q.length) return;
    window._gtInProgress = false;
    const totalBytes = q.reduce((s, x) => s + (x.sizeBytes || 25*1048576), 0);
    const totalMb = Math.max(1, Math.round(totalBytes / 1048576));
    const estMin = Math.max(1, Math.ceil((totalBytes / (240 * 1024) + q.length * 10) / 60));

    const rows = q.map((x, i) => {
      const szTxt = x.sizeBytes > 0 ? `${(x.sizeBytes / 1048576).toFixed(1)} MB` : "~25 MB";
      return `
      <div class="gt-list-row">
        <span><b>${i+1}.</b> ${x.title} <span style="color:#38bdf8;font-size:12px;">(${szTxt})</span></span>
        <button onclick="window._gtRemove('${x.id}')" style="background:none;border:none;color:#f87171;cursor:pointer;">✕</button>
      </div>`;
    }).join("");

    const warnConn = latestStatus.connected ? "" :
      `<div style="margin:10px 0;padding:10px;border-radius:8px;background:#450a0a;color:#fca5a5;font-size:13px;">
        ⚠️ The HU is not responding over ADB right now! Check the USB cable connection before starting.
      </div>`;

    document.getElementById("gt-modal-content").innerHTML = `
      <h2 style="margin:0 0 8px 0;font-size:18px;">Batch installation confirmation (${q.length} apps)</h2>
      <div style="color:#94a3b8;font-size:13px;margin-bottom:10px;">
        Approx. size: <b>~${totalMb} MB</b> • Estimated time: <b>~${estMin} min</b>
      </div>
      ${warnConn}
      <div style="max-height:260px;overflow-y:auto;border:1px solid #1e293b;border-radius:8px;margin-bottom:14px;">${rows}</div>
      <div style="padding:10px;border-radius:8px;background:#052e16;color:#86efac;font-size:13px;margin-bottom:14px;">
        💡 You can safely press 'Start installation' and go do your own things — the program will download APKs from ex5app.wingie.ru, verify integrity and install everything one by one over a single ADB. On USB drop installation pauses and continues after connection returns.
      </div>
      <div style="display:flex;gap:10px;justify-content:flex-end;">
        <button class="gt-bar-btn gt-btn-clr" id="gt-m-cancel">Back to selection</button>
        <button class="gt-bar-btn gt-btn-go" id="gt-m-start">Start installation</button>
      </div>`;
    document.getElementById("gt-modal-bg").style.display = "flex";
    document.getElementById("gt-m-cancel").onclick = () => { document.getElementById("gt-modal-bg").style.display = "none"; };
    document.getElementById("gt-m-start").onclick = startInstall;
  }

  window._gtRemove = function(id){
    saveQ(loadQ().filter(x => x.id !== id));
    decorateCards();
    if (loadQ().length === 0) document.getElementById("gt-modal-bg").style.display = "none";
    else showConfirmModal();
  };

  async function startInstall(){
    const q = loadQ();
    window._gtInProgress = true;
    const r = await fetch("/api/queue/start", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ items: q })
    });
    const res = await r.json();
    if (!res.ok) { alert(res.error || "Launch error"); return; }
    saveQ([]);
    pollStatus();
  }

  function renderProgressModal(st){
    const icons = { pending:"⏳", downloading:"⬇️", downloaded:"📦", waiting_adb:"⚠️", installing:"⚙️", done:"✅", error:"❌", skipped:"⏭️" };
    const items = st.items || [];
    const doneCnt = items.filter(x => x.state === "done" || x.state === "error" || x.state === "skipped").length;
    const overallPct = items.length ? Math.round((doneCnt * 100) / items.length) : 0;

    const rows = items.map((it, i) => {
      const pct = it.state === "done" ? 100 : (it.progress || 0);
      const barCol = it.state === "done" ? "#16a34a" : (it.state === "error" ? "#dc2626" : (it.state === "installing" ? "#0ea5e9" : "#22c55e"));
      return `
      <div style="padding:8px 10px;border-bottom:1px solid #1e293b;font-size:13px;">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;">
          <span>${icons[it.state] || "•"} <b>${i+1}. ${it.title}</b></span>
          <span style="color:#cbd5e1;font-size:12px;">${it.detail}</span>
        </div>
        <div style="margin-top:5px;height:5px;border-radius:3px;background:#1e293b;overflow:hidden;">
          <div style="width:${pct}%;height:100%;background:${barCol};transition:width 0.3s;"></div>
        </div>
      </div>`;
    }).join("");

    const isRun = st.status === "running";
    document.getElementById("gt-modal-content").innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
        <h2 style="margin:0;font-size:18px;">${isRun ? "Installing apps..." : "Installation complete"}</h2>
        <span style="color:#4ade80;font-weight:700;font-size:13px;">${doneCnt} / ${items.length}</span>
      </div>
      <div style="height:8px;border-radius:4px;background:#1e293b;overflow:hidden;margin-bottom:10px;">
        <div style="width:${overallPct}%;height:100%;background:#16a34a;transition:width 0.3s;"></div>
      </div>
      <div style="margin-bottom:10px;padding:10px;border-radius:8px;background:${st.adb_paused ? '#451a03' : '#1e293b'};color:${st.adb_paused ? '#fde68a' : '#e2e8f0'};font-size:13px;">
        ${st.message || ""}
      </div>
      <div style="max-height:300px;overflow-y:auto;border:1px solid #1e293b;border-radius:8px;margin-bottom:14px;">${rows}</div>
      <div style="display:flex;gap:10px;justify-content:flex-end;">
        ${isRun
          ? '<button class="gt-bar-btn gt-btn-clr" id="gt-m-stop">Stop after current</button>'
          : '<button class="gt-bar-btn gt-btn-go" id="gt-m-close">Close</button>'}
      </div>`;
    document.getElementById("gt-modal-bg").style.display = "flex";
    const stopBtn = document.getElementById("gt-m-stop");
    if (stopBtn) stopBtn.onclick = () => fetch("/api/queue/cancel", { method: "POST" });
    const clsBtn = document.getElementById("gt-m-close");
    if (clsBtn) clsBtn.onclick = () => { window._gtInProgress = false; document.getElementById("gt-modal-bg").style.display = "none"; };
  }

  document.getElementById("gt-btn-clear").onclick = () => {
    saveQ([]);
    document.querySelectorAll(".gt-q-check").forEach(b => { b.classList.remove("gt-selected"); b.textContent = ""; });
    document.querySelectorAll(".gt-tile-selected").forEach(t => t.classList.remove("gt-tile-selected"));
    document.querySelectorAll(".gt-q-btn").forEach(b => { b.classList.remove("gt-selected"); b.textContent = "+ Add to install queue"; });
  };
  document.getElementById("gt-btn-review").onclick = showConfirmModal;

  // Show "← Back to store" button on /console, /filemanager, and app detail pages
  if (location.pathname !== "/") {
    const backBar = document.getElementById("gt-back-store");
    if (backBar) backBar.style.display = "inline-block";
    const navFileMgr = document.querySelector('a[href="/filemanager"]');
    if (navFileMgr && navFileMgr.parentElement && !document.getElementById("gt-nav-back")) {
      const topBack = document.createElement("a");
      topBack.id = "gt-nav-back";
      topBack.href = "/";
      topBack.textContent = "← Store";
      topBack.className = navFileMgr.className;
      topBack.style.cssText = "margin-right:6px;background:#16a34a;color:#fff;border-color:#22c55e;font-weight:700;text-decoration:none;";
      navFileMgr.parentElement.insertBefore(topBack, navFileMgr);
    }
  }

  function syncCardsFromQueue(){
    document.querySelectorAll('a[href^="/apps/"]').forEach(a => {
      const m = a.getAttribute("href").match(/^\/apps\/(\d+)/);
      if (!m) return;
      const sel = inQ(m[1]);
      a.classList.toggle("gt-tile-selected", sel);
      const chk = a.querySelector(".gt-q-check");
      if (chk) {
        chk.className = "gt-q-check" + (sel ? " gt-selected" : "");
        chk.textContent = sel ? "✓" : "";
      }
    });
    const dm = location.pathname.match(/^\/apps\/(\d+)/);
    if (dm) {
      const btn = document.getElementById("gt-detail-q-btn");
      if (btn) {
        const sel = inQ(dm[1]);
        btn.className = "gt-q-btn" + (sel ? " gt-selected" : "");
        btn.textContent = sel ? "✓ In install queue" : "+ Add to install queue";
      }
    }
    renderBar();
  }

  function _onPageResume(){
    syncCardsFromQueue();
    setTimeout(syncCardsFromQueue, 60);
    setTimeout(syncCardsFromQueue, 250);
  }
  window.addEventListener("pageshow", _onPageResume);
  window.addEventListener("popstate", _onPageResume);
  window.addEventListener("focus", _onPageResume);
  window.addEventListener("storage", _onPageResume);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) _onPageResume(); });

  decorateCards();
  renderBar();
  pollStatus();
  setInterval(pollStatus, 1200);
})();
</script>
"""


_UPSTREAM_SEM = threading.Semaphore(6)
_STATIC_CACHE = {}
_STATIC_LOCK = threading.Lock()
_HTML_CACHE = {}  # path -> (ts, ctype, raw_bytes)
_HTML_TTL = 600.0


def _build_overlay():
    return _OVERLAY_HTML.replace("__EXTRA_HINTS_JSON__", json.dumps(EXTRA_DESCRIPTIONS, ensure_ascii=False))


def _transform_html(raw_bytes):
    html = raw_bytes.decode("utf-8", errors="replace")
    html = html.replace("https://ex5app.wingie.ru/", "/").replace("https://ex5app.wingie.ru", "")
    html = re.sub(r'(<img\b[^>]*?\bsrc=")(/[^"]+")', r'\1https://ex5app.wingie.ru\2', html)
    overlay = _build_overlay()
    if "</body>" in html:
        html = html.replace("</body>", overlay + "\n</body>", 1)
    else:
        html += overlay
    return html.encode("utf-8")


_PREWARM_STATE = {"started": False, "done": False, "pct": 0, "msg": "Warming up Geely EX5..."}
_PREWARM_LOCK = threading.Lock()

_SPLASH_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>EX5 Apps — Store warm-up</title>
<style>
  *{box-sizing:border-box;margin:0;padding:0;}
  body{min-height:100vh;display:flex;align-items:center;justify-content:center;background:radial-gradient(circle at 50% 25%,#1e293b,#090d16 75%);color:#f8fafc;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;overflow:hidden;}
  .card{width:min(540px,92vw);background:rgba(15,23,42,.88);border:1px solid #334155;border-radius:20px;padding:28px 30px;box-shadow:0 24px 60px rgba(0,0,0,.65);text-align:center;}
  .title{font-size:21px;font-weight:800;letter-spacing:.3px;margin-bottom:6px;background:linear-gradient(90deg,#38bdf8,#4ade80);-webkit-background-clip:text;-webkit-text-fill-color:transparent;}
  .sub{font-size:13px;color:#94a3b8;margin-bottom:22px;}
  .road-wrap{position:relative;height:96px;border-radius:14px;background:linear-gradient(180deg,#0b1120 0%,#111827 65%,#1e293b 66%,#0f172a 100%);overflow:hidden;border:1px solid #1e293b;margin-bottom:20px;}
  .stars{position:absolute;inset:0;height:60px;background-image:radial-gradient(1.5px 1.5px at 40px 18px,#e2e8f0,transparent),radial-gradient(1px 1px at 140px 32px,#93c5fd,transparent),radial-gradient(1.5px 1.5px at 260px 14px,#f8fafc,transparent),radial-gradient(1px 1px at 390px 26px,#38bdf8,transparent),radial-gradient(1.5px 1.5px at 470px 16px,#e2e8f0,transparent);}
  .stripes{position:absolute;bottom:14px;left:0;width:200%;height:4px;background:repeating-linear-gradient(90deg,#facc15 0 28px,transparent 28px 58px);opacity:.7;animation:road 0.55s linear infinite;}
  @keyframes road{from{transform:translateX(0)}to{transform:translateX(-58px)}}
  .car{position:absolute;bottom:20px;left:50%;transform:translateX(-50%);width:186px;height:66px;animation:bounce 0.45s ease-in-out infinite alternate;}
  @keyframes bounce{from{transform:translateX(-50%) translateY(0)}to{transform:translateX(-50%) translateY(-2.5px)}}
  .beam{position:absolute;right:-74px;top:27px;width:82px;height:24px;background:linear-gradient(90deg,rgba(224,242,254,.55),rgba(56,189,248,0));clip-path:polygon(0 38%,100% 0,100% 100%,0 62%);}
  .wheel{transform-box:fill-box;transform-origin:center;animation:spin .35s linear infinite;}
  @keyframes spin{to{transform:rotate(360deg)}}
  .puff{position:absolute;bottom:26px;left:calc(50% - 88px);width:12px;height:12px;border-radius:50%;background:rgba(148,163,184,.45);animation:puff .7s ease-out infinite;}
  @keyframes puff{0%{transform:translate(0,0) scale(.6);opacity:.7}100%{transform:translate(-38px,-12px) scale(1.8);opacity:0}}
  .bar-bg{height:12px;border-radius:999px;background:#1e293b;overflow:hidden;border:1px solid #334155;margin-bottom:12px;}
  .bar-fill{height:100%;width:6%;background:linear-gradient(90deg,#2563eb,#38bdf8,#22c55e);border-radius:999px;transition:width .25s ease;}
  .meta{display:flex;justify-content:space-between;align-items:center;font-size:13px;color:#cbd5e1;}
  .pct{font-weight:800;color:#38bdf8;font-variant-numeric:tabular-nums;}
</style>
</head>
<body>
<div class="card">
  <div class="title">Geely EX5 Apps — Turbo store warm-up</div>
  <div class="sub">Preloading all sections and APK sizes so navigation in the store flies</div>
  <div class="road-wrap">
    <div class="stars"></div>
    <div class="stripes"></div>
    <div class="puff"></div>
    <div class="car">
      <div class="beam"></div>
      <svg viewBox="0 0 186 66" width="186" height="66">
        <defs>
          <linearGradient id="ex5body" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="#38bdf8"/>
            <stop offset="55%" stop-color="#0284c7"/>
            <stop offset="100%" stop-color="#0369a1"/>
          </linearGradient>
        </defs>
        <!-- Geely EX5 sleek crossover SUV silhouette + rear roof spoiler -->
        <path d="M12 44 L14 31 L20 26 L13 23 L26 21 Q38 12 62 11 L104 11 Q124 12 142 23 L168 27 Q177 29 178 37 L176 46 L160 46 A14 14 0 0 0 132 46 L56 46 A14 14 0 0 0 28 46 L12 46 Z" fill="url(#ex5body)" stroke="#bae6fd" stroke-width="1.4"/>
        <!-- Lower SUV cladding & wheel arches -->
        <path d="M12 43 L28 43 M56 43 L132 43 M160 43 L176 43" stroke="#0f172a" stroke-width="3" stroke-linecap="round"/>
        <!-- Panoramic glasshouse & C-pillar kink -->
        <path d="M38 23 Q48 14 66 14 L103 14 Q118 14 134 24 L42 25 Z" fill="#0f172a" opacity=".9"/>
        <line x1="82" y1="14" x2="80" y2="24" stroke="#1e293b" stroke-width="2"/>
        <!-- Flush door handles & sculpted side crease -->
        <line x1="60" y1="30" x2="68" y2="30" stroke="#e0f2fe" stroke-width="1.5" stroke-linecap="round"/>
        <line x1="94" y1="30" x2="102" y2="30" stroke="#e0f2fe" stroke-width="1.5" stroke-linecap="round"/>
        <path d="M36 35 Q92 33 158 31" fill="none" stroke="#7dd3fc" stroke-width="1" opacity=".6"/>
        <!-- Signature sharp EX5 LED DRL headlight & full-width taillight bar -->
        <path d="M161 28 L175 30 L172 33 L159 31 Z" fill="#e0f2fe"/>
        <rect x="13" y="27" width="12" height="3.5" rx="1.5" fill="#ef4444"/>
        <!-- Sporty two-tone alloy wheels -->
        <g class="wheel"><circle cx="42" cy="47" r="11.5" fill="#0f172a" stroke="#94a3b8" stroke-width="2.5"/><circle cx="42" cy="47" r="6" fill="#1e293b" stroke="#cbd5e1" stroke-width="1.2"/><circle cx="42" cy="47" r="2.2" fill="#e2e8f0"/><line x1="42" y1="38" x2="42" y2="56" stroke="#94a3b8" stroke-width="1.5"/><line x1="33" y1="47" x2="51" y2="47" stroke="#94a3b8" stroke-width="1.5"/></g>
        <g class="wheel"><circle cx="146" cy="47" r="11.5" fill="#0f172a" stroke="#94a3b8" stroke-width="2.5"/><circle cx="146" cy="47" r="6" fill="#1e293b" stroke="#cbd5e1" stroke-width="1.2"/><circle cx="146" cy="47" r="2.2" fill="#e2e8f0"/><line x1="146" y1="38" x2="146" y2="56" stroke="#94a3b8" stroke-width="1.5"/><line x1="137" y1="47" x2="155" y2="47" stroke="#94a3b8" stroke-width="1.5"/></g>
      </svg>
    </div>
  </div>
  <div class="bar-bg"><div class="bar-fill" id="bar"></div></div>
  <div class="meta"><span id="msg">Warming up Geely EX5...</span><span class="pct" id="pct">0%</span></div>
</div>
<script>
(async function poll(){
  try{
    const r = await fetch("/api/prewarm/status");
    const d = await r.json();
    document.getElementById("bar").style.width = Math.max(5, d.pct || 0) + "%";
    document.getElementById("pct").textContent = (d.pct || 0) + "%";
    if (d.msg) document.getElementById("msg").textContent = d.msg;
    if (d.done) {
      setTimeout(() => location.replace("/"), 320);
      return;
    }
  }catch(e){}
  setTimeout(poll, 220);
})();
</script>
</body>
</html>"""


def start_prewarm_async():
    with _PREWARM_LOCK:
        if _PREWARM_STATE["started"]:
            return
        _PREWARM_STATE["started"] = True
        _PREWARM_STATE["done"] = False
        _PREWARM_STATE["pct"] = 2
        _PREWARM_STATE["msg"] = "Connecting to the EX5 Apps store..."

    def _run():
        def _cb(cur, tot, msg):
            pct = int((cur / tot) * 100) if tot > 0 else 0
            with _PREWARM_LOCK:
                _PREWARM_STATE["pct"] = max(2, min(100, pct))
                _PREWARM_STATE["msg"] = msg
        try:
            prewarm_store(_cb)
        finally:
            with _PREWARM_LOCK:
                _PREWARM_STATE["pct"] = 100
                _PREWARM_STATE["msg"] = "Done! Opening the store..."
                _PREWARM_STATE["done"] = True

    threading.Thread(target=_run, daemon=True).start()


def prewarm_store(progress_cb=None):
    """Pre-fetches root, CSS, all category pages, and all APK sizes over one keep-alive connection."""
    def _notify(cur, tot, msg):
        if progress_cb:
            try:
                progress_cb(cur, tot, msg)
            except Exception:
                pass

    _notify(0, 100, "Connecting to the EX5 Apps store...")
    conn = None
    try:
        conn = http.client.HTTPSConnection("ex5app.wingie.ru", timeout=10)

        def _req(method, path):
            nonlocal conn
            for _ in range(2):
                try:
                    conn.request(method, path, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "identity", "Connection": "keep-alive"})
                    resp = conn.getresponse()
                    data = resp.read()
                    return resp.status, resp.getheader("Content-Type", "application/octet-stream"), resp.getheader("Content-Length"), data
                except Exception:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = http.client.HTTPSConnection("ex5app.wingie.ru", timeout=10)
            return 0, "", None, b""

        status, _, _, root_raw = _req("GET", "/")
        if status != 200 or not root_raw:
            return
        root_html = root_raw.decode("utf-8", errors="replace")
        with _STATIC_LOCK:
            _HTML_CACHE["/"] = (time.time(), "text/html; charset=utf-8", _transform_html(root_raw))

        css_links = re.findall(r'href="(/static/[^"]+\.css[^"]*)"', root_html)
        cats = []
        for c in re.findall(r'href="(/(?:\?group=[^"]+))"', root_html):
            if c not in cats:
                cats.append(c)
        app_ids = []
        for aid in re.findall(r'href="/apps/(\d+)"', root_html):
            if aid not in app_ids:
                app_ids.append(aid)

        total_steps = len(css_links) + len(cats) + len(app_ids) + 1
        step = 1

        for css_path in css_links:
            _notify(step, total_steps, "Loading store styles...")
            st, ct, _, cdata = _req("GET", css_path)
            if st == 200 and cdata:
                with _STATIC_LOCK:
                    _STATIC_CACHE[css_path] = (ct, cdata)
            step += 1

        for cat_path in cats:
            gname = cat_path.split("group=")[-1]
            _notify(step, total_steps, f"Warming up section {gname}...")
            st, _, _, cdata = _req("GET", cat_path)
            if st == 200 and cdata:
                with _STATIC_LOCK:
                    _HTML_CACHE[cat_path] = (time.time(), "text/html; charset=utf-8", _transform_html(cdata))
            step += 1

        for idx, aid in enumerate(app_ids, 1):
            if idx == 1 or idx % 5 == 0 or idx == len(app_ids):
                _notify(step, total_steps, f"Weighing apps ({idx}/{len(app_ids)})...")
            with QUEUE_MGR.lock:
                already = aid in QUEUE_MGR.size_cache
            if not already:
                st, _, clen, _ = _req("HEAD", f"/apps/{aid}/base.apk")
                sz = int(clen or 0) if st in (200, 302) else 0
                if sz > 0:
                    with QUEUE_MGR.lock:
                        QUEUE_MGR.size_cache[aid] = sz
            step += 1

        _notify(total_steps, total_steps, "Store warmed up to 100%! Opening browser...")
    except Exception:
        pass
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


class _StoreProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass  # Keep terminal TUI clean

    def _safe_send(self, code, ctype, raw, cache_ctrl="no-store"):
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", cache_ctrl)
            self.end_headers()
            self.wfile.write(raw)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass
        except OSError as e:
            if getattr(e, "winerror", None) not in (10053, 10054):
                raise

    def _send_json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._safe_send(code, "application/json; charset=utf-8", body, "no-store")

    def _fetch_upstream(self, target_url):
        last_err = None
        for attempt in range(2):
            try:
                with _UPSTREAM_SEM:
                    req = urllib.request.Request(
                        target_url,
                        headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "identity"},
                    )
                    resp = urllib.request.urlopen(req, timeout=20)
                    ctype = resp.headers.get("Content-Type", "application/octet-stream")
                    raw = resp.read()
                    return resp.status, ctype, raw
            except urllib.error.HTTPError:
                raise
            except Exception as e:
                last_err = e
                if attempt == 0:
                    time.sleep(0.15)
        raise last_err

    def do_GET(self):
        if self.path.startswith("/?gt_splash=1"):
            start_prewarm_async()
            self._safe_send(200, "text/html; charset=utf-8", _SPLASH_HTML.encode("utf-8"), "no-store")
            return

        if self.path == "/api/prewarm/status":
            start_prewarm_async()
            with _PREWARM_LOCK:
                snap = dict(_PREWARM_STATE)
            self._send_json(200, snap)
            return

        if self.path == "/api/status":
            QUEUE_MGR.refresh_device_state()
            self._send_json(200, QUEUE_MGR.get_snapshot())
            return

        if self.path.startswith("/api/download_apk?"):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            app_id = (qs.get("id") or [""])[0]
            raw_name = (qs.get("name") or [f"app_{app_id}"])[0]
            if not app_id.isdigit():
                self._send_json(400, {"error": "Invalid app id"})
                return
            safe_ascii = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name).strip("_") or f"app_{app_id}"
            fname_ascii = f"{safe_ascii}_{app_id}.apk"
            fname_utf8 = urllib.parse.quote(f"{raw_name}_{app_id}.apk".replace("/", "_").replace("\\", "_"))
            apk_url = f"{UPSTREAM_BASE}/apps/{app_id}/base.apk"
            try:
                req = urllib.request.Request(apk_url, headers={"User-Agent": "Mozilla/5.0"})
                resp = urllib.request.urlopen(req, timeout=30)
                clen = resp.headers.get("Content-Length")
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.android.package-archive")
                self.send_header("Content-Disposition", f"attachment; filename=\"{fname_ascii}\"; filename*=UTF-8''{fname_utf8}")
                if clen:
                    self.send_header("Content-Length", clen)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                pass
            except Exception as e:
                self._safe_send(502, "text/plain; charset=utf-8", f"Download error: {e}".encode("utf-8"))
            return

        if self.path.startswith("/api/app_size?"):
            m = re.search(r"id=(\d+)", self.path)
            if m:
                sz = QUEUE_MGR.get_app_size(m.group(1))
                self._send_json(200, {"id": m.group(1), "sizeBytes": sz})
            else:
                self._send_json(400, {"sizeBytes": 0})
            return

        if self.path.startswith("/api/app_sizes?"):
            m = re.search(r"ids=([0-9,]+)", self.path)
            if m:
                ids = m.group(1).split(",")[:30]
                sizes = QUEUE_MGR.get_app_sizes(ids)
                self._send_json(200, {"sizes": sizes})
            else:
                self._send_json(400, {"sizes": {}})
            return

        is_static = self.path.startswith(("/static/", "/icons/", "/favicon")) or "/icon" in self.path
        if is_static:
            with _STATIC_LOCK:
                cached = _STATIC_CACHE.get(self.path)
            if cached is not None:
                ctype, raw = cached
                self._safe_send(200, ctype, raw, "public, max-age=3600")
                return

        is_cacheable_page = (self.path == "/" or self.path.startswith("/?") or self.path.startswith("/apps/")) and not self.path.endswith(".apk")
        if is_cacheable_page:
            with _STATIC_LOCK:
                h_cached = _HTML_CACHE.get(self.path)
            if h_cached is not None and (time.time() - h_cached[0]) < _HTML_TTL:
                _, ctype, raw = h_cached
                self._safe_send(200, ctype, raw, "no-store")
                return

        target_url = UPSTREAM_BASE + self.path
        try:
            status, ctype, raw = self._fetch_upstream(target_url)

            if "text/html" in ctype.lower():
                raw = _transform_html(raw)
                ctype = "text/html; charset=utf-8"
                if is_cacheable_page and status == 200:
                    with _STATIC_LOCK:
                        _HTML_CACHE[self.path] = (time.time(), ctype, raw)
            elif is_static and status == 200 and raw:
                with _STATIC_LOCK:
                    _STATIC_CACHE[self.path] = (ctype, raw)

            self._safe_send(status, ctype, raw, "public, max-age=3600" if is_static else "no-store")
        except urllib.error.HTTPError as e:
            self._safe_send(e.code, "text/plain; charset=utf-8", f"Upstream HTTP {e.code}".encode("utf-8"))
        except Exception as e:
            self._safe_send(502, "text/plain; charset=utf-8", f"Proxy error: {e}".encode("utf-8"))

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception:
            data = {}

        if self.path == "/api/queue/start":
            ok, msg = QUEUE_MGR.start_queue(data.get("items") or [])
            self._send_json(200 if ok else 400, {"ok": ok, "error": "" if ok else msg})
        elif self.path == "/api/queue/cancel":
            QUEUE_MGR.request_cancel()
            self._send_json(200, {"ok": True})
        else:
            self._send_json(404, {"ok": False, "error": "Not found"})


class _ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        import sys
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (10053, 10054):
            return
        super().handle_error(request, client_address)


def start_store_proxy():
    """Starts the local EX5 Apps proxy server on 127.0.0.1 and returns (server, url)."""
    QUEUE_MGR.refresh_device_state()
    srv = _ThreadingHTTPServer(("127.0.0.1", 0), _StoreProxyHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}/"

