#!/usr/bin/env python3
"""
DualBoot Setup TUI
Aplikasi terminal (TUI) tanpa dependency eksternal untuk menyiapkan
dual boot Linux + Windows secara aman dengan bantuan flashdisk Ventoy.
"""

from __future__ import annotations

import curses
import datetime
import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple


CONFIG_DIR = Path.home() / ".config" / "dualboot-tui"
STATE_FILE = CONFIG_DIR / "state.json"
DEFAULT_EXPORT_DIR = Path(__file__).resolve().parent / "generated"


DEFAULT_CHECKLIST = [
    {"id": "backup", "done": False, "text": "Backup data penting sebelum mengubah ukuran partisi"},
    {"id": "win_iso", "done": False, "text": "Download ISO resmi Windows & salin ke flashdisk Ventoy"},
    {"id": "wifi_drv", "done": False, "text": "Siapkan internet cadangan (tethering HP / kabel LAN / driver Wi-Fi)"},
    {"id": "efi_clean", "done": False, "text": "Bersihkan sisa menu boot lama (opsional tapi disarankan)"},
    {"id": "live_resize", "done": False, "text": "Boot ke Live USB & kecilkan partisi Linux (sisakan ruang kosong)"},
    {"id": "install_win", "done": False, "text": "Install Windows di ruang kosong (Unallocated Space)"},
    {"id": "boot_order", "done": False, "text": "Kembalikan urutan boot utama ke bootloader Linux di BIOS"},
    {"id": "fast_startup", "done": False, "text": "Matikan Fast Startup di Windows & samakan jam Windows-Linux"},
    {"id": "limine_check", "done": False, "text": "Pastikan kedua OS (Linux & Windows) bisa masuk dengan normal"},
]


def run_cmd(cmd: List[str], timeout: int = 8) -> Tuple[int, str]:
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return res.returncode, (res.stdout + res.stderr).strip()
    except Exception as exc:
        return 1, str(exc)


def read_text(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return ""


@dataclass
class EfiEntry:
    num: str
    active: bool
    label: str
    raw_line: str
    is_current: bool = False
    is_stale_hint: bool = False
    selected: bool = False


@dataclass
class SystemInfo:
    vendor: str = "Unknown"
    product: str = "Unknown"
    bios_version: str = "Unknown"
    bios_date: str = "Unknown"
    cpu_model: str = "Unknown"
    ram_total_gib: float = 0.0
    uefi_bits: str = "Legacy/Unknown"
    tpm_version: str = "Tidak terdeteksi"
    secure_boot: str = "Unknown"
    wifi_adapter: str = "Tidak terdeteksi"
    nvme_disk: str = "/dev/nvme0n1"
    disk_total_gib: float = 0.0
    efi_part: str = ""
    efi_size_gib: float = 0.0
    efi_used_mib: float = 0.0
    root_part: str = ""
    root_size_gib: float = 0.0
    root_used_gib: float = 0.0
    root_fstype: str = ""
    root_uuid: str = ""
    root_part_num: int = 2
    root_start_bytes: int = 0
    efivarfs_use_pct: str = "N/A"
    efivarfs_detail: str = "N/A"
    bootloader: str = "Unknown"
    ventoy_mounts: List[str] = field(default_factory=list)
    ventoy_free_gib: float = 0.0
    ventoy_total_gib: float = 0.0
    ventoy_isos: List[Tuple[str, float]] = field(default_factory=list)
    has_win_iso: bool = False
    has_linux_iso: bool = False
    has_win_installed: bool = False
    win_ntfs_part: str = ""
    win_ntfs_size_gib: float = 0.0
    rtc_local_tz: bool = False
    rtc_synced_with_local: bool = True
    rtc_time_str: str = ""
    local_time_str: str = ""
    boot_order_first: str = ""
    boot_current: str = ""
    efi_entries: List[EfiEntry] = field(default_factory=list)


def human_bytes_to_gib(b: float) -> float:
    return b / (1024 ** 3)


def gather_system_info() -> SystemInfo:
    info = SystemInfo()
    info.vendor = read_text("/sys/class/dmi/id/sys_vendor") or "Unknown"
    info.product = read_text("/sys/class/dmi/id/product_name") or "Unknown"
    info.bios_version = read_text("/sys/class/dmi/id/bios_version") or "Unknown"
    info.bios_date = read_text("/sys/class/dmi/id/bios_date") or "Unknown"

    # CPU
    rc, out = run_cmd(["lscpu"])
    if rc == 0:
        for line in out.splitlines():
            if line.startswith("Model name:"):
                info.cpu_model = line.split(":", 1)[1].strip()
                break

    # RAM
    meminfo = read_text("/proc/meminfo")
    m = re.search(r"MemTotal:\s+(\d+)\s+kB", meminfo)
    if m:
        info.ram_total_gib = int(m.group(1)) / (1024 ** 2)

    # UEFI
    efi_dir = Path("/sys/firmware/efi")
    if efi_dir.exists():
        bits = read_text("/sys/firmware/efi/fw_platform_size")
        info.uefi_bits = f"UEFI ({bits}-bit)" if bits else "UEFI"
    else:
        info.uefi_bits = "Legacy BIOS"

    # TPM
    tpm_ver = read_text("/sys/class/tpm/tpm0/tpm_version_major")
    if tpm_ver:
        info.tpm_version = f"TPM {tpm_ver}.0"

    # Secure Boot
    sb_files = list(Path("/sys/firmware/efi/efivars").glob("SecureBoot-*"))
    if sb_files:
        try:
            data = sb_files[0].read_bytes()
            if len(data) >= 5:
                info.secure_boot = "Enabled" if data[4] == 1 else "Disabled"
        except Exception:
            info.secure_boot = "Tidak bisa dibaca"

    # efivarfs usage
    rc, out = run_cmd(["df", "-h", "/sys/firmware/efi/efivars"])
    if rc == 0:
        lines = out.splitlines()
        if len(lines) >= 2:
            parts = lines[1].split()
            if len(parts) >= 5:
                info.efivarfs_detail = f"{parts[2]} / {parts[1]}"
                info.efivarfs_use_pct = parts[4]

    # Wi-Fi adapter
    rc, out = run_cmd(["lspci"])
    if rc == 0:
        for line in out.splitlines():
            if "Network controller" in line or "Wireless" in line:
                info.wifi_adapter = line.split(":", 2)[-1].strip()
                break

    # Block devices (lsblk -b -J)
    rc, out = run_cmd(["lsblk", "-b", "-J", "-o", "NAME,PATH,SIZE,TYPE,FSTYPE,UUID,MOUNTPOINT,LABEL"])
    if rc == 0:
        try:
            data = json.loads(out)
            for dev in data.get("blockdevices", []):
                dtype = dev.get("type")
                dpath = dev.get("path", "")
                dsize = float(dev.get("size") or 0)
                children = dev.get("children") or []

                # Detect NVMe or primary disk containing /
                has_root = any(c.get("mountpoint") == "/" for c in children)
                if has_root or (dpath.startswith("/dev/nvme") and info.disk_total_gib == 0):
                    info.nvme_disk = dpath
                    info.disk_total_gib = human_bytes_to_gib(dsize)
                    for idx, ch in enumerate(children, start=1):
                        mp = ch.get("mountpoint") or ""
                        cpath = ch.get("path", "")
                        csize = float(ch.get("size") or 0)
                        if mp in ("/boot", "/boot/efi", "/efi"):
                            info.efi_part = cpath
                            info.efi_size_gib = human_bytes_to_gib(csize)
                            try:
                                u = shutil.disk_usage(mp)
                                info.efi_used_mib = u.used / (1024 ** 2)
                            except Exception:
                                pass
                        elif mp == "/":
                            info.root_part = cpath
                            info.root_size_gib = human_bytes_to_gib(csize)
                            info.root_fstype = ch.get("fstype") or ""
                            info.root_uuid = ch.get("uuid") or ""
                            m_num = re.search(r"(\d+)$", cpath)
                            if m_num:
                                info.root_part_num = int(m_num.group(1))
                            name = os.path.basename(cpath)
                            parent_name = os.path.basename(dpath)
                            start_sec = read_text(f"/sys/block/{parent_name}/{name}/start")
                            if start_sec.isdigit():
                                info.root_start_bytes = int(start_sec) * 512
                            try:
                                u = shutil.disk_usage("/")
                                info.root_used_gib = human_bytes_to_gib(u.used)
                            except Exception:
                                pass
                        elif (ch.get("fstype") or "").lower() == "ntfs" and csize >= 20 * (1024 ** 3):
                            info.has_win_installed = True
                            info.win_ntfs_part = cpath
                            info.win_ntfs_size_gib = human_bytes_to_gib(csize)

                # Detect Ventoy USB
                for ch in children:
                    label = (ch.get("label") or "").lower()
                    mp = ch.get("mountpoint") or ""
                    if "ventoy" in label and mp:
                        info.ventoy_mounts.append(mp)
        except Exception:
            pass

    # Fallback Ventoy mount check
    if not info.ventoy_mounts:
        for base in [Path("/run/media"), Path("/media"), Path("/mnt")]:
            if base.exists():
                for p in base.rglob("*"):
                    if p.is_dir() and p.name.lower() == "ventoy":
                        info.ventoy_mounts.append(str(p))

    if info.ventoy_mounts:
        vpath = Path(info.ventoy_mounts[0])
        try:
            usage = shutil.disk_usage(vpath)
            info.ventoy_total_gib = human_bytes_to_gib(usage.total)
            info.ventoy_free_gib = human_bytes_to_gib(usage.free)
            scan_dirs = [vpath]
            vst = vpath.stat()
            seen_dirs: set[Tuple[int, int]] = {(vst.st_dev, vst.st_ino)}
            for sub in ("Windows", "ISO", "iso", "windows"):
                sp = vpath / sub
                if sp.is_dir():
                    try:
                        st = sp.stat()
                        key = (st.st_dev, st.st_ino)
                    except OSError:
                        continue
                    if key not in seen_dirs:
                        seen_dirs.add(key)
                        scan_dirs.append(sp)
            for sdir in scan_dirs:
                for item in sorted(sdir.iterdir()):
                    if item.is_file() and item.suffix.lower() == ".iso":
                        sz = human_bytes_to_gib(item.stat().st_size)
                        rel = str(item.relative_to(vpath))
                        info.ventoy_isos.append((rel, sz))
                        lname = item.name.lower()
                        if any(k in lname for k in ("win11", "win10", "windows", "en-us_windows", "id-id_windows")):
                            info.has_win_iso = True
                        if any(k in lname for k in ("cachyos", "arch", "fedora", "gparted", "ubuntu", "linux")):
                            info.has_linux_iso = True
        except Exception:
            pass

    # Bootloader & efibootmgr
    if shutil.which("efibootmgr"):
        rc, out = run_cmd(["efibootmgr", "-v"])
        if rc == 0:
            cur_m = re.search(r"BootCurrent:\s*([0-9A-Fa-f]{4})", out)
            if cur_m:
                info.boot_current = cur_m.group(1).upper()
            ord_m = re.search(r"BootOrder:\s*([0-9A-Fa-f]{4})", out)
            if ord_m:
                info.boot_order_first = ord_m.group(1).upper()
            seen_labels: dict[str, int] = {}
            for line in out.splitlines():
                em = re.match(r"Boot([0-9A-Fa-f]{4})(\*?)\s+([^\t]+)\t?(.*)$", line)
                if not em:
                    continue
                bnum = em.group(1).upper()
                active = em.group(2) == "*"
                label = em.group(3).strip()
                rest = em.group(4).strip()
                is_cur = bnum == info.boot_current
                if is_cur:
                    info.bootloader = label
                if "windows boot manager" in label.lower() and "bootmgfw.efi" in rest.lower():
                    info.has_win_installed = True
                seen_labels[label] = seen_labels.get(label, 0) + 1
                stale_hint = (not is_cur) and (
                    rest.startswith("VenHw(99e275e7-75a0-4b37-a2e6-c5385e6c00cb)")
                    or seen_labels[label] > 1
                )
                info.efi_entries.append(
                    EfiEntry(
                        num=bnum,
                        active=active,
                        label=label,
                        raw_line=line,
                        is_current=is_cur,
                        is_stale_hint=stale_hint,
                    )
                )

    # Check RTC sync status via timedatectl
    if shutil.which("timedatectl"):
        rc, out = run_cmd(["timedatectl", "status"])
        if rc == 0:
            lm = re.search(r"Local time:\s+\S+\s+\S+\s+(\d{2}:\d{2}:\d{2})", out)
            rm = re.search(r"RTC time:\s+\S+\s+\S+\s+(\d{2}:\d{2}:\d{2})", out)
            tm = re.search(r"RTC in local TZ:\s+(yes|no)", out)
            if lm:
                info.local_time_str = lm.group(1)
            if rm:
                info.rtc_time_str = rm.group(1)
            if tm:
                info.rtc_local_tz = tm.group(1) == "yes"
            if info.rtc_local_tz and lm and rm:
                try:
                    lh, lmi, _ = [int(x) for x in info.local_time_str.split(":")]
                    rh, rmi, _ = [int(x) for x in info.rtc_time_str.split(":")]
                    diff = abs((lh * 60 + lmi) - (rh * 60 + rmi))
                    diff = min(diff, 1440 - diff)
                    info.rtc_synced_with_local = diff <= 2
                except Exception:
                    pass

    return info


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"checklist": DEFAULT_CHECKLIST, "linux_target_gib": 200}


def save_state(state: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def build_resize_script(info: SystemInfo, linux_gib: int) -> str:
    win_gib = max(0, int(round(info.root_size_gib - linux_gib)))
    fs_shrink_gib = max(20, linux_gib - 1)
    part_end_mib = int((info.root_start_bytes // (1024 * 1024)) + (linux_gib * 1024))
    return f"""#!/usr/bin/env bash
# ==============================================================================
# DualBoot Resize Plan (JALANKAN HANYA DARI LIVE USB, BUKAN DARI CACHYOS UTAMA!)
# Dibuat pada: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
# Target UUID : {info.root_uuid or 'N/A'}
# Disk/Part   : {info.root_part} (di {info.nvme_disk}, partisi #{info.root_part_num}, {info.root_fstype})
# Ukuran Baru : Linux ~{linux_gib} GiB (shrink ext4 ke {fs_shrink_gib}G dulu sebagai buffer aman)
# Sisa Ruang  : Unallocated untuk Windows ~{win_gib} GiB
# ==============================================================================
set -euo pipefail

EXPECTED_UUID="{info.root_uuid}"
FALLBACK_PART="{info.root_part}"
FS_SHRINK_SIZE="{fs_shrink_gib}G"
PART_END="{part_end_mib}MiB"

echo "=== [1/5] Resolusi & cek keamanan target partisi ==="
PART=""
if [[ -n "$EXPECTED_UUID" ]] && command -v blkid >/dev/null 2>&1; then
  PART="$(blkid -U "$EXPECTED_UUID" 2>/dev/null || true)"
fi
if [[ -z "$PART" ]]; then
  PART="$FALLBACK_PART"
fi

if [[ ! -b "$PART" ]]; then
  echo "ERROR: Block device $PART tidak ditemukan!"
  exit 1
fi

FSTYPE="$(lsblk -no FSTYPE "$PART" | head -n1 | tr -d '[:space:]')"
if [[ "$FSTYPE" != "ext4" ]]; then
  echo "ERROR: Filesystem $PART adalah '$FSTYPE', bukan 'ext4'! Dibatalkan demi keamanan."
  exit 1
fi

if findmnt -rn "$PART" >/dev/null 2>&1; then
  echo "ERROR: $PART masih ter-mount! Boot ke Live USB terlebih dahulu."
  exit 1
fi

PKNAME="$(lsblk -no PKNAME "$PART" | head -n1 | tr -d '[:space:]')"
DISK="/dev/$PKNAME"
PART_NUM="$(cat "/sys/class/block/$(basename "$PART")/partition")"

echo "=== [2/5] Ringkasan yang akan dilakukan ==="
echo "  UUID        : ${{EXPECTED_UUID:-N/A}}"
echo "  Disk        : $DISK"
echo "  Partisi     : $PART (#$PART_NUM, $FSTYPE)"
echo "  Langkah 1   : e2fsck -f -y $PART"
echo "  Langkah 2   : shrink ext4 ke $FS_SHRINK_SIZE (buffer 1 GiB agar tidak terpotong)"
echo "  Langkah 3   : parted $DISK unit MiB resizepart $PART_NUM $PART_END"
echo "  Langkah 4   : resize2fs $PART (expand otomatis pas sesuai batas partisi)"
echo "  Sisa Ruang  : ~{win_gib} GiB (Unallocated untuk Windows)"
echo
read -r -p "Sudah backup data penting? Ketik 'YA_RESIZE' untuk lanjut: " ans
if [[ "$ans" != "YA_RESIZE" ]]; then
  echo "Dibatalkan."
  exit 0
fi

echo "=== [3/5] Cek filesystem (e2fsck) & shrink ext4 dengan buffer ==="
sudo e2fsck -f -y "$PART"
sudo resize2fs "$PART" "$FS_SHRINK_SIZE"

echo "=== [4/5] Shrink tabel partisi (parted resizepart) ==="
echo "Jika parted menampilkan peringatan shrinking, ketik: Yes"
sudo parted "$DISK" unit MiB resizepart "$PART_NUM" "$PART_END"

echo "=== [5/5] Expand ext4 agar pas penuh mengikuti batas partisi ==="
sudo resize2fs "$PART"

echo
echo "SELESAI! Cek hasil dengan: lsblk -o NAME,SIZE,FSTYPE,PARTTYPENAME"
sync

USB_BOOT="$(efibootmgr -v 2>/dev/null | grep -iE 'USB\\(|ventoy|sandisk|kingston|removable' | grep -oE '^Boot[0-9A-Fa-f]{4}' | head -n1 | sed 's/Boot//' || true)"
if [[ -n "$USB_BOOT" ]]; then
  echo
  read -r -p "Langsung restart ke Ventoy (BootNext=Boot$USB_BOOT) tanpa pencet F2/F11? [y/N]: " rb
  if [[ "$rb" =~ ^[Yy]$ ]]; then
    sudo efibootmgr -n "$USB_BOOT"
    sudo reboot
  fi
fi
echo "Setelah ini reboot ke Ventoy dan pilih ISO Windows untuk install di Unallocated Space."
"""


def build_efi_cleanup_script(entries: List[EfiEntry]) -> str:
    lines = [
        "#!/usr/bin/env bash",
        "# Cleanup entri EFI/NVRAM lama (dibuat oleh DualBoot Setup TUI)",
        f"# Waktu: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "set -euo pipefail",
        "",
        "echo 'Entri EFI yang akan dihapus:'",
    ]
    for e in entries:
        lines.append(f"echo '  Boot{e.num}  {e.label}'")
    lines += [
        "",
        "read -r -p \"Ketik 'HAPUS' untuk menghapus entri di atas: \" ans",
        '[[ "$ans" == "HAPUS" ]] || { echo "Dibatalkan."; exit 0; }',
        "",
    ]
    for e in entries:
        lines.append(f"sudo efibootmgr -b {e.num} -B || echo '  [SKIP] Boot{e.num} sudah tidak ada / gagal'  # {e.label}")
    lines += ["", "echo 'Selesai! Status efibootmgr terbaru:'", "efibootmgr"]
    return "\n".join(lines) + "\n"


def sanitize_win_username(raw: str) -> str:
    cleaned = re.sub(r'[\\/\[\]:|<>+=;,?*@"\x00-\x1f]', "", raw).strip(" .")
    return cleaned[:20] or "User"


def sanitize_computer_name(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9-]", "", raw).strip("-")
    if not cleaned or cleaned.isdigit():
        return "MY-WIN11"
    return cleaned[:15]


TIMEZONE_CHOICES = [
    ("SE Asia Standard Time", "WIB (UTC+07:00 — Jakarta/Bangkok)"),
    ("Singapore Standard Time", "WITA (UTC+08:00 — Makassar/Bali)"),
    ("Tokyo Standard Time", "WIT (UTC+09:00 — Jayapura)"),
]


def _make_component(parent: ET.Element, name: str) -> ET.Element:
    return ET.SubElement(
        parent,
        "component",
        {
            "name": name,
            "processorArchitecture": "amd64",
            "publicKeyToken": "31bf3856ad364e35",
            "language": "neutral",
            "versionScope": "nonSxS",
        },
    )


def build_autounattend_xml(
    username: str,
    computer_name: str,
    password: str = "",
    timezone: str = "SE Asia Standard Time",
    rtc_mode: str = "local_rtc",
    locale: str = "en-US",
) -> str:
    safe_user = sanitize_win_username(username)
    safe_host = sanitize_computer_name(computer_name)
    if safe_host.lower() == safe_user.lower():
        safe_host = sanitize_computer_name(f"{safe_host[:12]}-PC")

    root = ET.Element("unattend", {"xmlns": "urn:schemas-microsoft-com:unattend"})
    wcm_ns = "http://schemas.microsoft.com/WMIConfig/2002/State"
    wcm_action = f"{{{wcm_ns}}}action"
    ET.register_namespace("wcm", wcm_ns)
    ET.register_namespace("xsi", "http://www.w3.org/2001/XMLSchema-instance")

    # Pass 1: windowsPE (intentionally NO DiskConfiguration so Linux is never wiped!)
    pe = ET.SubElement(root, "settings", {"pass": "windowsPE"})
    pe_intl = _make_component(pe, "Microsoft-Windows-International-Core-WinPE")
    ui_lang = ET.SubElement(pe_intl, "SetupUILanguage")
    ET.SubElement(ui_lang, "UILanguage").text = "en-US"
    for tag, val in [
        ("InputLocale", "en-US"),
        ("SystemLocale", "en-US"),
        ("UILanguage", "en-US"),
        ("UserLocale", locale),
    ]:
        ET.SubElement(pe_intl, tag).text = val

    pe_setup = _make_component(pe, "Microsoft-Windows-Setup")
    udata = ET.SubElement(pe_setup, "UserData")
    ET.SubElement(udata, "AcceptEula").text = "true"
    pk = ET.SubElement(udata, "ProductKey")
    ET.SubElement(pk, "WillShowUI").text = "OnError"

    # Skip hardware gate checks in WinPE (helpful when Secure Boot is disabled)
    pe_cmds = ET.SubElement(pe_setup, "RunSynchronous")
    for idx, flag_name in enumerate(
        ["BypassTPMCheck", "BypassSecureBootCheck", "BypassRAMCheck", "BypassStorageCheck", "BypassCPUCheck"],
        start=1,
    ):
        cmd_el = ET.SubElement(pe_cmds, "RunSynchronousCommand", {wcm_action: "add"})
        ET.SubElement(cmd_el, "Order").text = str(idx)
        ET.SubElement(cmd_el, "Path").text = (
            f'reg add "HKLM\\SYSTEM\\Setup\\LabConfig" /v {flag_name} /t REG_DWORD /d 1 /f'
        )

    # Pass 2: specialize (hostname, timezone, bypass mandatory internet check)
    spec = ET.SubElement(root, "settings", {"pass": "specialize"})
    spec_shell = _make_component(spec, "Microsoft-Windows-Shell-Setup")
    ET.SubElement(spec_shell, "ComputerName").text = safe_host
    ET.SubElement(spec_shell, "TimeZone").text = timezone

    spec_deploy = _make_component(spec, "Microsoft-Windows-Deployment")
    spec_cmds = ET.SubElement(spec_deploy, "RunSynchronous")
    nro_cmd = ET.SubElement(spec_cmds, "RunSynchronousCommand", {wcm_action: "add"})
    ET.SubElement(nro_cmd, "Order").text = "1"
    ET.SubElement(nro_cmd, "Path").text = (
        'reg add "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\OOBE" /v BypassNRO /t REG_DWORD /d 1 /f'
    )

    # Pass 3: oobeSystem (skip region/MSA/Wi-Fi, create custom local admin account, dual-boot tweaks)
    oobe_pass = ET.SubElement(root, "settings", {"pass": "oobeSystem"})
    oobe_intl = _make_component(oobe_pass, "Microsoft-Windows-International-Core")
    for tag, val in [
        ("InputLocale", "en-US"),
        ("SystemLocale", "en-US"),
        ("UILanguage", "en-US"),
        ("UserLocale", locale),
    ]:
        ET.SubElement(oobe_intl, tag).text = val
    oobe_shell = _make_component(oobe_pass, "Microsoft-Windows-Shell-Setup")
    oobe_el = ET.SubElement(oobe_shell, "OOBE")
    for tag, val in [
        ("HideEULAPage", "true"),
        ("HideLocalAccountScreen", "true"),
        ("HideOEMRegistrationScreen", "true"),
        ("HideOnlineAccountScreens", "true"),
        ("HideWirelessSetupInOOBE", "true"),
        ("ProtectYourPC", "3"),
    ]:
        ET.SubElement(oobe_el, tag).text = val

    ua = ET.SubElement(oobe_shell, "UserAccounts")
    las = ET.SubElement(ua, "LocalAccounts")
    la = ET.SubElement(las, "LocalAccount", {wcm_action: "add"})
    ET.SubElement(la, "Name").text = safe_user
    ET.SubElement(la, "DisplayName").text = safe_user
    ET.SubElement(la, "Group").text = "Administrators"
    pw_el = ET.SubElement(la, "Password")
    ET.SubElement(pw_el, "Value").text = password
    ET.SubElement(pw_el, "PlainText").text = "true"

    if not password:
        auto = ET.SubElement(oobe_shell, "AutoLogon")
        ET.SubElement(auto, "Enabled").text = "true"
        ET.SubElement(auto, "LogonCount").text = "1"
        ET.SubElement(auto, "Username").text = safe_user
        apw = ET.SubElement(auto, "Password")
        ET.SubElement(apw, "Value").text = ""
        ET.SubElement(apw, "PlainText").text = "true"

    first_cmds = [
        (
            "Disable Fast Startup for dual-boot safety",
            'reg add "HKLM\\SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Power" /v HiberbootEnabled /t REG_DWORD /d 0 /f',
        ),
        (
            "Prevent local password expiration",
            "net accounts /maxpwage:unlimited",
        ),
    ]
    if rtc_mode == "win_utc":
        first_cmds.append(
            (
                "Use UTC hardware clock (matches Linux)",
                'reg add "HKLM\\SYSTEM\\CurrentControlSet\\Control\\TimeZoneInformation" /v RealTimeIsUniversal /t REG_DWORD /d 1 /f',
            )
        )

    flc = ET.SubElement(oobe_shell, "FirstLogonCommands")
    for idx, (desc, cmd_line) in enumerate(first_cmds, start=1):
        sc = ET.SubElement(flc, "SynchronousCommand", {wcm_action: "add"})
        ET.SubElement(sc, "Order").text = str(idx)
        ET.SubElement(sc, "Description").text = desc
        ET.SubElement(sc, "CommandLine").text = f"cmd.exe /c {cmd_line}"

    ET.indent(root, space="  ")
    xml_body = ET.tostring(root, encoding="unicode")
    return '<?xml version="1.0" encoding="utf-8"?>\r\n' + xml_body.replace("\n", "\r\n") + "\r\n"


def is_windows_iso_name(name: str) -> bool:
    lname = name.lower()
    return any(k in lname for k in ("win11", "win10", "windows", "en-us_windows", "id-id_windows"))


def scan_folder_for_isos(folder: Path, max_depth: int = 2) -> List[Tuple[Path, float, bool]]:
    found: List[Tuple[Path, float, bool]] = []
    if not folder.exists() or not folder.is_dir():
        return found
    base_parts = len(folder.parts)
    for root, dirs, files in os.walk(folder):
        cur_path = Path(root)
        depth = len(cur_path.parts) - base_parts
        if depth >= max_depth:
            dirs[:] = []
        # Skip hidden dirs to keep scanning fast
        dirs[:] = [d for d in sorted(dirs) if not d.startswith(".")]
        for fname in sorted(files):
            if fname.lower().endswith(".iso"):
                fpath = cur_path / fname
                try:
                    sz = human_bytes_to_gib(fpath.stat().st_size)
                    found.append((fpath, sz, is_windows_iso_name(fname)))
                except OSError:
                    continue
    # Put detected Windows ISOs first, then largest files first
    found.sort(key=lambda t: (not t[2], -t[1], str(t[0]).lower()))
    return found


def scan_system_for_isos(exclude_mounts: List[str]) -> Tuple[List[Tuple[Path, float, bool]], List[Tuple[Path, float]]]:
    """Auto-scan common user folders & external mounts (excluding Ventoy) for .iso files and active .iso downloads."""
    home = Path.home()
    roots: List[Tuple[Path, int]] = [
        (home / "Downloads", 3),
        (home / "Desktop", 2),
        (home / "Documents", 2),
        (home / "Videos", 2),
        (home, 2),
    ]
    exclude_resolved: List[Path] = []
    for em in exclude_mounts:
        try:
            exclude_resolved.append(Path(em).resolve())
        except OSError:
            pass

    for media_base in (Path("/run/media"), Path("/media"), Path("/mnt")):
        if not media_base.exists():
            continue
        try:
            for child in media_base.iterdir():
                if not child.is_dir():
                    continue
                if media_base.name == "media" and child.parent == Path("/run/media"):
                    for mnt in child.iterdir():
                        if mnt.is_dir():
                            roots.append((mnt, 2))
                else:
                    roots.append((child, 2))
        except OSError:
            continue

    seen_iso: set[Path] = set()
    seen_part: set[Path] = set()
    isos: List[Tuple[Path, float, bool]] = []
    partials: List[Tuple[Path, float]] = []

    def is_excluded(p: Path) -> bool:
        try:
            rp = p.resolve()
        except OSError:
            return True
        return any(rp == ex or ex in rp.parents for ex in exclude_resolved)

    for root_dir, max_depth in roots:
        if not root_dir.exists() or not root_dir.is_dir() or is_excluded(root_dir):
            continue
        base_parts = len(root_dir.parts)
        for root, dirs, files in os.walk(root_dir):
            cur = Path(root)
            if is_excluded(cur):
                dirs[:] = []
                continue
            depth = len(cur.parts) - base_parts
            if depth >= max_depth:
                dirs[:] = []
            dirs[:] = [
                d for d in sorted(dirs)
                if not d.startswith(".") and d not in ("node_modules", "__pycache__", "proc", "sys", "dev")
            ]
            for fname in sorted(files):
                low = fname.lower()
                fpath = cur / fname
                try:
                    if low.endswith(".iso"):
                        rp = fpath.resolve()
                        if rp in seen_iso:
                            continue
                        seen_iso.add(rp)
                        sz = human_bytes_to_gib(fpath.stat().st_size)
                        isos.append((fpath, sz, is_windows_iso_name(fname)))
                    elif any(low.endswith(sfx) for sfx in (".iso.part", ".iso.crdownload", ".iso.aria2")):
                        rp = fpath.resolve()
                        if rp in seen_part:
                            continue
                        seen_part.add(rp)
                        sz = human_bytes_to_gib(fpath.stat().st_size)
                        partials.append((fpath, sz))
                except OSError:
                    continue

    isos.sort(key=lambda t: (not t[2], t[1] < 0.1, -t[1], str(t[0]).lower()))
    partials.sort(key=lambda t: (-t[1], str(t[0]).lower()))
    return isos, partials


def build_ventoy_config(info: SystemInfo, existing_path: Optional[Path] = None) -> dict:
    cfg: dict = {}
    if existing_path and existing_path.exists():
        try:
            loaded = json.loads(existing_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = loaded
        except Exception:
            cfg = {}

    rules: List[dict] = []
    # Keep existing rules that do not point to our template
    for r in cfg.get("auto_install", []):
        if isinstance(r, dict) and r.get("template") != "/ventoy/autounattend.xml":
            rules.append(r)

    # Dedicated folder rule keeps Linux ISOs in / completely untouched
    rules.append({"parent": "/Windows", "template": "/ventoy/autounattend.xml"})

    # Also match any Windows ISO already present on Ventoy outside /Windows/
    for rel_name, _ in info.ventoy_isos:
        rel_posix = rel_name.replace("\\", "/")
        if rel_posix.lower().startswith("windows/"):
            continue
        if is_windows_iso_name(Path(rel_posix).name):
            rules.append({"image": f"/{rel_posix}", "template": "/ventoy/autounattend.xml"})

    cfg["auto_install"] = rules
    return cfg


def write_ventoy_autounattend(
    info: SystemInfo,
    state: dict,
    export_dir: Path,
    install_to_ventoy: bool = False,
) -> Tuple[List[str], Optional[str]]:
    export_dir.mkdir(parents=True, exist_ok=True)
    ai = state.get("autounattend", {})
    custom = state.get("setup_config", {})
    xml_text = build_autounattend_xml(
        username=ai.get("username", os.environ.get("USER", "User")),
        computer_name=ai.get("computer_name", "MY-WIN11"),
        password=ai.get("password", ""),
        timezone=ai.get("timezone", "SE Asia Standard Time"),
        rtc_mode=custom.get("rtc_mode", "local_rtc"),
        locale=ai.get("locale", "en-US"),
    )

    created: List[str] = []
    xml_out = export_dir / "autounattend.xml"
    xml_out.write_bytes(xml_text.encode("utf-8"))
    created.append(str(xml_out))

    existing_vj = None
    if install_to_ventoy and info.ventoy_mounts:
        cand = Path(info.ventoy_mounts[0]) / "ventoy" / "ventoy.json"
        if cand.exists():
            existing_vj = cand

    vj_data = build_ventoy_config(info, existing_vj)
    vj_out = export_dir / "ventoy.json"
    vj_out.write_text(json.dumps(vj_data, indent=2) + "\n", encoding="utf-8")
    created.append(str(vj_out))

    installed_dir: Optional[str] = None
    if install_to_ventoy and info.ventoy_mounts:
        vroot = Path(info.ventoy_mounts[0])
        vcfg_dir = vroot / "ventoy"
        win_dir = vroot / "Windows"
        try:
            vcfg_dir.mkdir(parents=True, exist_ok=True)
            win_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(xml_out, vcfg_dir / "autounattend.xml")
            shutil.copy2(vj_out, vcfg_dir / "ventoy.json")
            installed_dir = str(vcfg_dir)
        except Exception:
            installed_dir = None

    return created, installed_dir


def run_preflight_checks(info: SystemInfo) -> List[Tuple[str, str, str]]:
    """Return list of (status, label, detail) where status in OK/WARN/FAIL/SKIP."""
    results: List[Tuple[str, str, str]] = []

    if not info.ventoy_mounts:
        results.append(("FAIL", "Ventoy USB", "Flashdisk Ventoy tidak terdeteksi / belum ter-mount."))
        return results
    vroot = Path(info.ventoy_mounts[0])
    results.append(("OK", "Ventoy USB", f"{vroot} (kosong {info.ventoy_free_gib:.1f} GiB)"))

    # 1. Linux Live ISO
    if info.has_linux_iso:
        results.append(("OK", "ISO Linux Live", "Tersedia di Ventoy (untuk boot & shrink partisi)."))
    else:
        results.append(("FAIL", "ISO Linux Live", "Belum ada ISO Linux Live (CachyOS/Arch/GParted) di Ventoy."))

    # 2. Windows ISO on Ventoy + size + bsdtar structure check
    win_iso_paths: List[Path] = []
    for rel_name, sz in info.ventoy_isos:
        p = vroot / rel_name
        if is_windows_iso_name(p.name):
            win_iso_paths.append(p)

    if not win_iso_paths:
        results.append(("FAIL", "ISO Windows di Ventoy", "Belum ada. Pakai menu 'Cari & Salin ISO Windows' setelah download selesai."))
        results.append(("SKIP", "Struktur ISO Windows", "Menunggu ISO Windows tersedia di Ventoy."))
    else:
        win_iso = win_iso_paths[0]
        try:
            sz_gib = human_bytes_to_gib(win_iso.stat().st_size)
        except OSError:
            sz_gib = 0.0
        if sz_gib >= 2.0:
            results.append(("OK", "ISO Windows di Ventoy", f"{win_iso.relative_to(vroot)} ({sz_gib:.2f} GiB)"))
        else:
            results.append(("FAIL", "ISO Windows di Ventoy", f"{win_iso.name} terlalu kecil ({sz_gib:.2f} GiB) — kemungkinan korup/belum selesai!"))

        if sz_gib >= 2.0:
            has_iso9660 = False
            has_eltorito = False
            has_udf = False
            try:
                with open(win_iso, "rb") as fiso:
                    fiso.seek(0x8000)
                    has_iso9660 = fiso.read(6) == b"\x01CD001"
                    fiso.seek(0x8800)
                    el_hdr = fiso.read(40)
                    has_eltorito = el_hdr.startswith(b"\x00CD001") and b"EL TORITO" in el_hdr
                    fiso.seek(0x9800)
                    udf_area = fiso.read(0x2000)
                    has_udf = (b"BEA01" in udf_area) and (b"NSR02" in udf_area or b"NSR03" in udf_area)
            except OSError:
                pass

            if shutil.which("7z"):
                rc7, out7 = run_cmd(["7z", "l", str(win_iso)], timeout=25)
                low7 = out7.lower() if rc7 == 0 else ""
                if rc7 == 0 and "bootx64.efi" in low7 and ("install.wim" in low7 or "install.esd" in low7):
                    results.append(("OK", "Struktur ISO Windows", "bootx64.efi & sources/install.(wim|esd) lengkap (7z)!"))
                elif rc7 == 0:
                    results.append(("FAIL", "Struktur ISO Windows", "File boot/install tidak ditemukan di dalam ISO (7z)."))
                else:
                    results.append(("FAIL", "Struktur ISO Windows", f"7z gagal membaca ISO: {out7[:80]}"))
            elif shutil.which("bsdtar"):
                rc, out = run_cmd(["bsdtar", "-tf", str(win_iso)], timeout=25)
                low = out.lower() if rc == 0 else ""
                has_efi = "efi/boot/bootx64.efi" in low
                has_wim = "sources/install.wim" in low or "sources/install.esd" in low
                if rc == 0 and has_efi and has_wim:
                    results.append(("OK", "Struktur ISO Windows", "bootx64.efi & sources/install.(wim|esd) lengkap!"))
                elif rc == 0 and has_iso9660 and has_eltorito and has_udf and "readme.txt" in low:
                    results.append(("OK", "Struktur ISO Windows", "Format resmi UDF + El-Torito bootable valid (ISO Windows 10/11)!"))
                elif rc == 0 and has_eltorito and has_udf:
                    results.append(("OK", "Struktur ISO Windows", "Header bootable UDF + El-Torito terdeteksi valid."))
                elif rc == 0:
                    missing = []
                    if not has_efi:
                        missing.append("efi/boot/bootx64.efi")
                    if not has_wim:
                        missing.append("sources/install.wim/esd")
                    results.append(("FAIL", "Struktur ISO Windows", f"File hilang di ISO: {', '.join(missing)}"))
                else:
                    results.append(("FAIL", "Struktur ISO Windows", f"bsdtar gagal membaca ISO: {out[:80]}"))
            elif has_eltorito and has_udf:
                results.append(("OK", "Struktur ISO Windows", "Header bootable UDF + El-Torito terdeteksi valid."))
            else:
                results.append(("SKIP", "Struktur ISO Windows", "bsdtar/7z tidak tersedia."))
        else:
            results.append(("SKIP", "Struktur ISO Windows", "ISO belum lengkap."))

    # 3. ventoy.json validation
    vj_path = vroot / "ventoy" / "ventoy.json"
    if not vj_path.exists():
        results.append(("WARN", "ventoy.json", "Belum dipasang (opsional; jalankan 'Auto-Install Windows')."))
    else:
        try:
            vj = json.loads(vj_path.read_text(encoding="utf-8"))
            rules = vj.get("auto_install", []) if isinstance(vj, dict) else []
            has_win_rule = any(
                isinstance(r, dict)
                and (r.get("parent") == "/Windows" or (isinstance(r.get("image"), str) and is_windows_iso_name(Path(r["image"]).name)))
                for r in rules
            )
            bad_root_rule = any(isinstance(r, dict) and r.get("parent") == "/" for r in rules)
            if bad_root_rule:
                results.append(("WARN", "ventoy.json", "Ada rule parent '/' — bisa ikut memunculkan prompt di ISO Linux."))
            elif has_win_rule:
                results.append(("OK", "ventoy.json", f"Valid JSON ({len(rules)} rule auto_install aman)."))
            else:
                results.append(("WARN", "ventoy.json", "Valid JSON, tapi belum ada rule untuk /Windows atau ISO Windows."))
        except Exception as exc:
            results.append(("FAIL", "ventoy.json", f"JSON rusak: {exc}"))

    # 4. autounattend.xml validation
    xml_path = vroot / "ventoy" / "autounattend.xml"
    if not xml_path.exists():
        results.append(("WARN", "autounattend.xml", "Belum dipasang (opsional; jalankan 'Auto-Install Windows')."))
    else:
        try:
            raw_xml = xml_path.read_text(encoding="utf-8")
            ET.fromstring(raw_xml)
            if "DiskConfiguration" in raw_xml:
                results.append(("FAIL", "autounattend.xml", "BAHAYA: mengandung DiskConfiguration! Hapus agar Linux aman."))
            else:
                checks = []
                if "BypassNRO" not in raw_xml:
                    checks.append("BypassNRO")
                if "HideOnlineAccountScreens" not in raw_xml:
                    checks.append("HideOnlineAccountScreens")
                if "HiberbootEnabled" not in raw_xml:
                    checks.append("HiberbootEnabled")
                if checks:
                    results.append(("WARN", "autounattend.xml", f"XML valid, tanpa tag: {', '.join(checks)}"))
                else:
                    results.append(("OK", "autounattend.xml", "XML valid, bebas wipe disk, BypassNRO & anti-FastStartup OK."))
        except Exception as exc:
            results.append(("FAIL", "autounattend.xml", f"XML rusak: {exc}"))

    # 5. resize_from_liveusb.sh check
    rs_path = vroot / "dualboot-setup" / "resize_from_liveusb.sh"
    if not rs_path.exists():
        results.append(("FAIL", "resize_from_liveusb.sh", "Belum ada di Ventoy/dualboot-setup/. Jalankan Setup Wizard dulu."))
    else:
        rc, out = run_cmd(["bash", "-n", str(rs_path)])
        raw_sh = rs_path.read_text(encoding="utf-8", errors="ignore")
        if rc != 0:
            results.append(("FAIL", "resize_from_liveusb.sh", f"Sintaks bash error: {out[:80]}"))
        elif info.root_uuid and info.root_uuid in raw_sh:
            results.append(("OK", "resize_from_liveusb.sh", "Ada di Ventoy, lolos bash -n, & UUID root cocok!"))
        else:
            results.append(("WARN", "resize_from_liveusb.sh", "Lolos bash -n, tapi belum memakai UUID root terbaru (export ulang)."))

    # 6. efivarfs usage
    pct_match = re.search(r"(\d+)%", info.efivarfs_use_pct)
    if pct_match and int(pct_match.group(1)) >= 85:
        results.append(("WARN", "efivarfs (NVRAM)", f"Hampir penuh ({info.efivarfs_use_pct}) — rapikan dulu dengan clean_efi_entries.sh."))
    else:
        results.append(("OK", "efivarfs (NVRAM)", f"Ruang aman ({info.efivarfs_detail}, {info.efivarfs_use_pct})."))

    return results


def build_post_install_script(rtc_mode: str = "local_rtc") -> str:
    if rtc_mode == "win_utc":
        return """#!/usr/bin/env bash
# Mode RTC pilihan Anda: UTC di Linux + Registry Windows (RealTimeIsUniversal=1)
set -euo pipefail
echo "Mengatur Linux memakai UTC (rekomendasi paling rapi)..."
sudo timedatectl set-local-rtc 0 --adjust-system-clock
timedatectl status
echo
echo "Langkah di Windows: double-click file windows_utc_fix.reg lalu reboot."
"""
    return """#!/usr/bin/env bash
# Sinkronisasi jam RTC agar Windows & Linux tidak selisih 7 jam
set -euo pipefail
echo "Mengatur Linux memakai local RTC & menyalin jam sistem ke motherboard..."
sudo timedatectl set-local-rtc 1 --adjust-system-clock
if command -v hwclock >/dev/null 2>&1; then
  sudo hwclock --systohc --localtime
fi
timedatectl status
echo
echo "Pastikan 'RTC time' sudah sama dengan 'Local time'."
"""


def build_windows_utc_reg() -> str:
    lines = [
        "Windows Registry Editor Version 5.00",
        "",
        "[HKEY_LOCAL_MACHINE\\SYSTEM\\CurrentControlSet\\Control\\TimeZoneInformation]",
        '"RealTimeIsUniversal"=dword:00000001',
        "",
    ]
    return "\r\n".join(lines)


def build_setup_summary(info: SystemInfo, state: dict, export_dir: Path, copied_to_ventoy: Optional[str]) -> str:
    custom = state.get("setup_config", {})
    win_ver = custom.get("windows_version", "Windows 11")
    net_plan = custom.get("network_plan", "Siapkan driver Wi-Fi / LAN")
    boot_pref = custom.get("default_boot", "Limine (Linux default)")
    rtc_mode = custom.get("rtc_mode", "local_rtc")
    clean_efi = custom.get("clean_efi", True)
    linux_gib = int(state.get("linux_target_gib", 200))
    win_gib = max(0, int(round(info.root_size_gib - linux_gib)))
    rtc_label = (
        "Linux pakai Local RTC (timedatectl set-local-rtc 1)"
        if rtc_mode == "local_rtc"
        else "Linux tetap UTC + import windows_utc_fix.reg di Windows"
    )
    stale_cnt = sum(1 for e in info.efi_entries if e.is_stale_hint and not e.is_current)

    lines = [
        "# Ringkasan Rencana Dual Boot (Custom Setup)",
        "",
        f"- **Dibuat pada:** {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- **Perangkat:** {info.vendor} {info.product} (BIOS {info.bios_version})",
        f"- **Target OS:** Linux ({info.bootloader}) + {win_ver}",
        f"- **Pembagian SSD ({info.nvme_disk}):** EFI {info.efi_size_gib:.1f} GiB │ Linux **~{linux_gib} GiB** │ Windows (Kosong) **~{win_gib} GiB**",
        f"- **OS Utama Saat Boot:** {boot_pref}",
        f"- **Penyamakan Jam:** {rtc_label}",
        f"- **Internet Saat Setup Win:** {net_plan}",
        f"- **Bersihkan Menu Boot Lama:** {'Ya (' + str(stale_cnt) + ' kandidat)' if clean_efi else 'Tidak'}",
        f"- **Folder Simpan Skrip:** `{export_dir}`",
    ]
    if copied_to_ventoy:
        lines.append(f"- **Salinan di Ventoy:** `{copied_to_ventoy}`")

    lines += [
        "",
        "## Urutan Langkah",
        "1. **Backup** data penting terlebih dahulu.",
    ]
    if not info.has_win_iso:
        lines.append(f"2. Download **ISO resmi {win_ver}** lalu salin ke flashdisk Ventoy (`{info.ventoy_mounts[0] if info.ventoy_mounts else '/run/media/...'}`).")
    else:
        lines.append(f"2. ISO {win_ver} sudah terdeteksi di Ventoy — siap dipakai.")
    if clean_efi and stale_cnt > 0:
        lines.append("3. (Opsional) Jalankan `./clean_efi_entries.sh` untuk membersihkan sisa menu boot lama.")
    lines += [
        "4. Boot ke **Live USB Linux** lewat Ventoy.",
        "5. Jalankan `sudo bash resize_from_liveusb.sh` (akan mengecek keamanan & minta ketik `YA_RESIZE`).",
        f"6. Reboot ke **Ventoy** → pilih ISO **{win_ver}** → install di **Unallocated Space (~{win_gib} GiB)**.",
        f"7. Setelah selesai, atur urutan boot di BIOS agar **{boot_pref}** ada di urutan pertama.",
        "8. Matikan **Fast Startup** di Windows (`Control Panel → Power Options`), lalu jalankan `fix_rtc_linux.sh`.",
        "",
        "> Catatan Wi-Fi: jika saat install Windows Wi-Fi belum muncul, gunakan kabel LAN, USB tethering HP, atau siapkan driver Wi-Fi offline.",
    ]
    return "\n".join(lines) + "\n"


def build_liveboot_guide_txt(info: SystemInfo, state: dict) -> str:
    custom = state.get("setup_config", {})
    win_ver = custom.get("windows_version", "Windows 11")
    boot_pref = custom.get("default_boot", f"{info.bootloader} (Linux utama)")
    rtc_mode = custom.get("rtc_mode", "local_rtc")
    linux_gib = int(state.get("linux_target_gib", max(80, int(info.root_size_gib // 2))))
    win_gib = max(0, int(round(info.root_size_gib - linux_gib)))
    ai = state.get("autounattend", {})
    win_user = ai.get("username", "(belum diatur)")
    win_host = ai.get("computer_name", "(belum diatur)")
    app_dir = Path(__file__).resolve().parent
    export_dir = Path(custom.get("export_dir", DEFAULT_EXPORT_DIR)).expanduser()

    lines = [
        "======================================================================",
        f"  PANDUAN COPY-PASTE DUAL BOOT (LINUX + {win_ver.upper()})",
        "  File ini sengaja diberi nama 00_... supaya muncul paling atas.",
        "======================================================================",
        f"Perangkat      : {info.vendor} {info.product}",
        f"Target SSD     : {info.nvme_disk} (UUID root: {info.root_uuid or 'N/A'})",
        f"Pembagian SSD  : Linux ~{linux_gib} GiB | Windows (Ruang Kosong) ~{win_gib} GiB",
        f"OS Utama       : {boot_pref}",
        f"Akun Windows   : User={win_user} | Nama PC={win_host}",
        f"Penyamakan Jam : {'Ikut jam Windows (Local RTC)' if rtc_mode == 'local_rtc' else 'UTC + Registry Windows'}",
        "",
        "----------------------------------------------------------------------",
        "TAHAP 1: SEBELUM RESTART (DI LINUX UTAMA)",
        "----------------------------------------------------------------------",
        "1) Pastikan isi flashdisk Ventoy:",
        "   - dualboot-setup/   (skrip resize & panduan ini)",
        "   - Windows/          (taruh file ISO Windows di sini)",
        "   - ventoy/           (opsional: setting auto-install Windows)",
        "",
        "2) Jalankan menu 'Cek Siap Restart' di DualBoot Setup TUI:",
        f"   cd {app_dir}",
        "   python3 dualboot_tui.py",
        "",
        "3) Simpan semua sisa data ke flashdisk sebelum restart (WAJIB untuk exFAT!):",
        "   sync",
        "",
        "----------------------------------------------------------------------",
        "TAHAP 2: SAAT MASUK LIVE USB LINUX (LEWAT VENTOY)",
        "----------------------------------------------------------------------",
        "Pilih ISO Linux Live di Ventoy (mis. CachyOS / Arch / Fedora).",
        "Setelah masuk desktop Live USB, buka Terminal lalu jalankan satu-satu:",
        "",
        "# 1. Cari folder flashdisk Ventoy (otomatis mount jika belum terbuka)",
        'MP="$(lsblk -no MOUNTPOINT /dev/disk/by-label/Ventoy | head -n1)"',
        'if [ -z "$MP" ]; then sudo mkdir -p /mnt/ventoy && sudo mount /dev/disk/by-label/Ventoy /mnt/ventoy && MP=/mnt/ventoy; fi',
        'echo "Ventoy ada di: $MP"',
        'ls -la "$MP/dualboot-setup"',
        "",
        "# 2. (Opsional) Baca panduan ini lagi dari terminal",
        'cat "$MP/00_PANDUAN_LIVEBOOT.txt"',
        "",
        "# 3. Kecilkan partisi Linux secara aman",
        "#    -> ketik YA_RESIZE, lalu ketik Yes jika ditanya parted",
        'sudo bash "$MP/dualboot-setup/resize_from_liveusb.sh"',
        "",
        f"# 4. Pastikan muncul ruang kosong (Free Space) ~{win_gib} GiB",
        f"sudo parted {info.nvme_disk} print free",
        "",
        "# 5. Jika sudah sesuai, simpan perubahan lalu restart:",
        "sync",
        "reboot",
        "",
        "----------------------------------------------------------------------",
        f"TAHAP 3: INSTALL {win_ver.upper()} (LEWAT VENTOY)",
        "----------------------------------------------------------------------",
        "1) Boot lagi ke flashdisk Ventoy -> buka folder Windows -> pilih ISO.",
        "2) PENTING! Saat memilih lokasi install Windows:",
        f"   - PILIH 'Unallocated Space' (~{win_gib} GiB) -> klik Next.",
        f"   - JANGAN hapus / format partisi Linux (~{linux_gib} GiB) atau EFI!",
        "3) Jika Wi-Fi belum muncul saat setup, pakai USB tethering HP atau LAN.",
        "",
        "----------------------------------------------------------------------",
        "TAHAP 4: SETELAH WINDOWS SELESAI TERINSTAL",
        "----------------------------------------------------------------------",
        "1) Kembalikan menu pilih OS (bootloader Linux):",
        "   - Masuk BIOS (F2 / Del / Esc saat menyalakan laptop) -> Boot Priority",
        f"   - Pindahkan '{boot_pref}' ke urutan #1 -> Save & Exit.",
        "",
        "   (Untuk mengecek daftar boot dari Linux:)",
        "   efibootmgr",
        "",
        "2) Matikan Fast Startup di Windows (jika belum pakai auto-install):",
        "   Control Panel -> Power Options -> Choose what the power buttons do",
        "   -> Hapus centang 'Turn on fast startup'",
        "",
        "3) Samakan jam Windows & Linux (jika belum dilakukan):",
        f"   bash {export_dir}/fix_rtc_linux.sh",
        "",
        "======================================================================",
    ]
    return "\n".join(lines) + "\n"


def export_bundle(
    info: SystemInfo,
    state: dict,
    export_dir: Path = DEFAULT_EXPORT_DIR,
    copy_to_ventoy: bool = False,
) -> Tuple[List[str], Optional[str]]:
    export_dir.mkdir(parents=True, exist_ok=True)
    created: List[str] = []
    custom = state.get("setup_config", {})
    rtc_mode = custom.get("rtc_mode", "local_rtc")

    linux_gib = int(state.get("linux_target_gib", 200))
    resize_path = export_dir / "resize_from_liveusb.sh"
    resize_path.write_text(build_resize_script(info, linux_gib), encoding="utf-8")
    resize_path.chmod(0o755)
    created.append(str(resize_path))

    rtc_path = export_dir / "fix_rtc_linux.sh"
    rtc_path.write_text(build_post_install_script(rtc_mode), encoding="utf-8")
    rtc_path.chmod(0o755)
    created.append(str(rtc_path))

    if rtc_mode == "win_utc":
        reg_path = export_dir / "windows_utc_fix.reg"
        reg_path.write_bytes(build_windows_utc_reg().encode("utf-8"))
        created.append(str(reg_path))

    clean_efi_flag = bool(custom.get("clean_efi", False))
    selected_efi = [e for e in info.efi_entries if e.selected and not e.is_current]
    if not selected_efi and clean_efi_flag:
        selected_efi = [e for e in info.efi_entries if e.is_stale_hint and not e.is_current]
    if selected_efi:
        efi_path = export_dir / "clean_efi_entries.sh"
        efi_path.write_text(build_efi_cleanup_script(selected_efi), encoding="utf-8")
        efi_path.chmod(0o755)
        created.append(str(efi_path))

    checklist_lines = ["# Checklist Dual Boot Linux + Windows", ""]
    for item in state.get("checklist", DEFAULT_CHECKLIST):
        mark = "x" if item.get("done") else " "
        checklist_lines.append(f"- [{mark}] {item.get('text')}")
    cl_path = export_dir / "CHECKLIST.md"
    cl_path.write_text("\n".join(checklist_lines) + "\n", encoding="utf-8")
    created.append(str(cl_path))

    guide_path = export_dir / "00_PANDUAN_LIVEBOOT.txt"
    guide_path.write_text(build_liveboot_guide_txt(info, state), encoding="utf-8")
    created.append(str(guide_path))

    copied_dir: Optional[str] = None
    if copy_to_ventoy and info.ventoy_mounts:
        vroot = Path(info.ventoy_mounts[0])
        vdir = vroot / "dualboot-setup"
        try:
            vdir.mkdir(parents=True, exist_ok=True)
            for f in created:
                shutil.copy2(f, vdir / Path(f).name)
            # Also put 00_PANDUAN_LIVEBOOT.txt right at the root of Ventoy!
            shutil.copy2(guide_path, vroot / "00_PANDUAN_LIVEBOOT.txt")
            copied_dir = str(vdir)
        except Exception:
            copied_dir = None

    summary_path = export_dir / "SETUP_SUMMARY.md"
    summary_path.write_text(build_setup_summary(info, state, export_dir, copied_dir), encoding="utf-8")
    created.append(str(summary_path))
    if copied_dir:
        try:
            shutil.copy2(summary_path, Path(copied_dir) / summary_path.name)
        except Exception:
            pass

    return created, copied_dir


class DualBootTUI:
    def __init__(self, stdscr: "curses._CursesWindow") -> None:
        self.stdscr = stdscr
        self.info = gather_system_info()
        self.state = load_state()
        if "linux_target_gib" not in self.state:
            default_linux = max(int(self.info.root_used_gib) + 40, int(self.info.root_size_gib // 2))
            self.state["linux_target_gib"] = min(default_linux, max(80, int(self.info.root_size_gib) - 64))

        self.menu_items = [
            ("Mode Otomatis (1 Alur)", "Kerjakan persiapan atau finishing otomatis sesuai kondisi"),
            ("Finishing Setelah Windows", "Samakan jam, tambah menu Limine, & hapus sisa ISO Downloads"),
            ("Cek Kondisi & Siap Restart", "Dashboard kesiapan, bar SSD/Ventoy, & sync USB"),
            ("Menu Lanjutan", "Akses alat satuan (resize, XML, ISO, boot lama, skrip)"),
            ("Pindai Ulang", "Baca ulang kondisi laptop, Windows, & flashdisk"),
            ("Keluar", "Tutup WINUX DualBoot TUI"),
        ]
        self.advanced_items = [
            ("Atur Dual Boot (Wizard)", "Panduan tanya-jawab 6 langkah lengkap"),
            ("Otomatisasi Install Windows", "Atur nama akun, nama PC, & lewati login Microsoft"),
            ("Salin ISO Windows ke Ventoy", "Pindai otomatis & jelajahi folder tanpa mengetik"),
            ("Atur Pembagian Ruang SSD", "Geser ukuran Linux vs Windows & buat skrip resize"),
            ("Bersihkan Menu Boot Lama", "Tandai sisa menu boot lama yang menumpuk di BIOS"),
            ("Cek Spesifikasi Laptop", "Lihat detail UEFI, TPM 2.0, Secure Boot, Wi-Fi, & NVRAM"),
            ("Cek Flashdisk Ventoy", "Lihat sisa ruang & daftar ISO di flashdisk"),
            ("Daftar Langkah Setup", "Tandai langkah yang sudah kamu selesaikan"),
            ("Simpan Semua Skrip", "Ekspor skrip + panduan 00_PANDUAN_LIVEBOOT.txt"),
            ("Restart ke Ventoy (BootNext)", "Langsung reboot ke flashdisk tanpa tekan F2/F11/F12"),
        ]
        self.selected = 0
        self.status_msg = "Tekan 1 atau Enter pada 'Mode Otomatis (1 Alur)' untuk mulai paling gampang."
        self.init_colors()

    def init_colors(self) -> None:
        curses.curs_set(0)
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_CYAN, -1)     # Accent / border
        curses.init_pair(2, curses.COLOR_GREEN, -1)    # OK
        curses.init_pair(3, curses.COLOR_YELLOW, -1)   # WARN
        curses.init_pair(4, curses.COLOR_RED, -1)      # FAIL / Danger
        curses.init_pair(5, curses.COLOR_BLACK, curses.COLOR_CYAN)  # Highlight bar
        curses.init_pair(6, curses.COLOR_MAGENTA, -1)  # Secondary accent

    def safe_addstr(self, y: int, x: int, text: str, attr: int = 0) -> None:
        h, w = self.stdscr.getmaxyx()
        if y < 0 or y >= h or x >= w:
            return
        max_len = w - x - 1
        if max_len <= 0:
            return
        try:
            self.stdscr.addstr(y, x, text[:max_len], attr)
        except curses.error:
            pass

    def draw_header_footer(self, title: str, footer_hint: str) -> None:
        h, w = self.stdscr.getmaxyx()
        self.stdscr.erase()
        line = "─" * max(0, w - 2)
        self.safe_addstr(0, 0, "┌" + line + "┐", curses.color_pair(1))
        header_text = f"  ⚡ WINUX DualBoot  │  {title}  "
        self.safe_addstr(1, 0, "│", curses.color_pair(1))
        self.safe_addstr(1, 1, header_text.ljust(max(0, w - 2)), curses.A_BOLD | curses.color_pair(1))
        self.safe_addstr(1, w - 1, "│", curses.color_pair(1))
        self.safe_addstr(2, 0, "├" + line + "┤", curses.color_pair(1))

        self.safe_addstr(h - 3, 0, "├" + line + "┤", curses.color_pair(1))
        self.safe_addstr(h - 2, 0, "│", curses.color_pair(1))
        self.safe_addstr(h - 2, 2, footer_hint, curses.A_DIM)
        self.safe_addstr(h - 2, w - 1, "│", curses.color_pair(1))
        self.safe_addstr(h - 1, 0, "└" + line + "┘", curses.color_pair(1))

    def draw_bar(self, y: int, x: int, width: int, segments: List[Tuple[float, int]]) -> None:
        total = sum(max(0.0, v) for v, _ in segments)
        if total <= 0 or width <= 2:
            return
        cur_x = x
        rem = width
        for idx, (val, cpair) in enumerate(segments):
            if idx == len(segments) - 1:
                seg_w = max(0, rem)
            else:
                seg_w = max(0, int(round((val / total) * width)))
                seg_w = min(seg_w, rem)
            if seg_w > 0:
                self.safe_addstr(y, cur_x, "█" * seg_w, curses.color_pair(cpair))
                cur_x += seg_w
                rem -= seg_w

    def draw_main(self) -> None:
        self.draw_header_footer("Auto Dual-Boot Manager", "1-6 atau ↑/↓: Pilih   Enter: Buka   r: Pindai Ulang   q: Keluar")
        h, w = self.stdscr.getmaxyx()

        # Compact phase badge
        if self.info.has_win_installed:
            phase_txt = "[FASE: WINDOWS TERPASANG]"
            phase_col = curses.color_pair(2) | curses.A_BOLD
        elif self.info.has_win_iso and self.info.ventoy_mounts:
            phase_txt = "[FASE: SIAP RESIZE & INSTALL]"
            phase_col = curses.color_pair(1) | curses.A_BOLD
        else:
            phase_txt = "[FASE: PERSIAPAN]"
            phase_col = curses.color_pair(3) | curses.A_BOLD

        self.safe_addstr(4, 3, f"{self.info.vendor} {self.info.product}  ", curses.A_BOLD)
        self.safe_addstr(4, 3 + len(f"{self.info.vendor} {self.info.product}  "), phase_txt, phase_col)
        rtc_badge = (
            "Jam OK" if (not self.info.rtc_local_tz or self.info.rtc_synced_with_local) else "Jam RTC selisih!"
        )
        self.safe_addstr(5, 3, f"{self.info.uefi_bits} │ {self.info.tpm_version} │ Boot: {self.info.bootloader} │ {rtc_badge}")

        # Visual SSD bar
        bar_w = max(18, min(48, w - 34))
        self.safe_addstr(7, 3, "SSD    : ", curses.A_BOLD)
        if self.info.has_win_installed:
            self.draw_bar(7, 12, bar_w, [(self.info.efi_size_gib, 3), (self.info.root_size_gib, 2), (self.info.win_ntfs_size_gib, 1)])
            self.safe_addstr(7, 14 + bar_w, f"Linux {self.info.root_size_gib:.0f}G │ Win {self.info.win_ntfs_size_gib:.0f}G")
        else:
            self.draw_bar(7, 12, bar_w, [(self.info.efi_size_gib, 3), (self.info.root_used_gib, 2), (max(1.0, self.info.root_size_gib - self.info.root_used_gib), 6)])
            self.safe_addstr(7, 14 + bar_w, f"Linux {self.info.root_used_gib:.0f}/{self.info.root_size_gib:.0f}G")

        # Visual Ventoy bar
        self.safe_addstr(8, 3, "Ventoy : ", curses.A_BOLD)
        if self.info.ventoy_mounts:
            used_v = max(0.0, self.info.ventoy_total_gib - self.info.ventoy_free_gib)
            self.draw_bar(8, 12, bar_w, [(used_v, 1), (self.info.ventoy_free_gib, 2)])
            iso_tag = "ISO WIN ADA" if self.info.has_win_iso else "BELUM ADA ISO WIN"
            self.safe_addstr(8, 14 + bar_w, f"Kosong {self.info.ventoy_free_gib:.1f}G │ {iso_tag}")
        else:
            self.safe_addstr(8, 12, "Tidak terdeteksi (colokkan flashdisk Ventoy)", curses.color_pair(3))

        self.safe_addstr(10, 3, "PILIH AKSI:", curses.color_pair(1) | curses.A_BOLD)

        for idx, (label, desc) in enumerate(self.menu_items):
            y = 12 + idx
            if y >= h - 5:
                break
            num = idx + 1
            if idx == self.selected:
                bar = f" ▸ [{num}] {label:<26} {desc}"
                self.safe_addstr(y, 2, bar.ljust(max(0, w - 5)), curses.color_pair(5) | curses.A_BOLD)
            else:
                self.safe_addstr(y, 2, f"   [{num}] {label:<26}", curses.A_BOLD)
                self.safe_addstr(y, 36, desc, curses.A_DIM)

        self.safe_addstr(h - 4, 3, f"Status: {self.status_msg}", curses.color_pair(2))
        self.stdscr.refresh()

    def run_external_interactive(self, cmd: List[str], banner: str = "") -> int:
        curses.def_prog_mode()
        curses.endwin()
        try:
            if banner:
                print(f"\n\033[1;36m=== {banner} ===\033[0m\n")
            res = subprocess.run(cmd, check=False)
            input("\nTekan Enter untuk kembali ke WINUX TUI...")
            return res.returncode
        finally:
            curses.reset_prog_mode()
            self.stdscr.refresh()

    def find_leftover_win_installers(self) -> List[Tuple[Path, float]]:
        dl = Path.home() / "Downloads"
        leftovers: List[Tuple[Path, float]] = []
        if not dl.is_dir():
            return leftovers
        for p in sorted(dl.iterdir()):
            if not p.is_file():
                continue
            low = p.name.lower()
            if (low.endswith(".iso") and is_windows_iso_name(p.name)) or "windows11installationassistant" in low or "mediacreationtool" in low:
                try:
                    leftovers.append((p, human_bytes_to_gib(p.stat().st_size)))
                except OSError:
                    continue
        return leftovers

    def screen_post_install(self) -> None:
        while True:
            self.info = gather_system_info()
            leftovers = self.find_leftover_win_installers()
            leftover_gib = sum(sz for _, sz in leftovers)
            rtc_ok = (not self.info.rtc_local_tz) or self.info.rtc_synced_with_local
            boot_ok = (not self.info.boot_current) or (self.info.boot_order_first == self.info.boot_current)

            opts: List[Tuple[str, str]] = [
                (
                    f"[{'OK' if rtc_ok else 'PERLU'}] Samakan jam motherboard (hwclock)",
                    f"Lokal: {self.info.local_time_str or '?'} │ RTC: {self.info.rtc_time_str or '?'} — jalankan sudo hwclock --systohc --localtime",
                ),
                (
                    "[AKSI] Tambah Windows ke menu boot Limine",
                    "Jalankan sudo limine-scan (ketik nomor Windows Boot Manager)" if shutil.which("limine-scan") else "limine-scan tidak ditemukan",
                ),
                (
                    f"[{'BERSIH' if not leftovers else f'HEMAT {leftover_gib:.1f}G'}] Hapus sisa file ISO Windows di ~/Downloads",
                    f"{len(leftovers)} file ditemukan" if leftovers else "Tidak ada sisa installer Windows di ~/Downloads",
                ),
                (
                    f"[{'OK' if boot_ok else 'CEK'}] Cek urutan boot UEFI",
                    f"Boot #1: Boot{self.info.boot_order_first or '?'} │ Aktif: Boot{self.info.boot_current or '?'} ({self.info.bootloader})",
                ),
                ("Jalankan SEMUA langkah finishing otomatis", "Samakan jam → buka limine-scan → tanya hapus sisa ISO"),
            ]
            sel = self.prompt_choice(
                "Finishing Setelah Install Windows",
                "Rapikan sisa pengaturan dual boot dalam 1 layar:",
                opts,
                4,
            )
            if sel is None:
                return
            if sel in (0, 4):
                self.run_external_interactive(
                    ["bash", "-c", "sudo timedatectl set-local-rtc 1 --adjust-system-clock && sudo hwclock --systohc --localtime && timedatectl status"],
                    "Menyamakan jam motherboard (RTC) ke waktu lokal",
                )
            if sel in (1, 4):
                if shutil.which("limine-scan"):
                    self.run_external_interactive(["sudo", "limine-scan"], "Menambahkan Windows ke menu boot Limine (ketik nomor Windows lalu Enter)")
            if sel in (2, 4) and leftovers:
                names = ", ".join(p.name for p, _ in leftovers)
                confirm = self.prompt_choice(
                    "Hapus Sisa Installer Windows?",
                    f"Hemat {leftover_gib:.2f} GiB di ~/Downloads ({names}):",
                    [("Ya, hapus file sisa di ~/Downloads", "File di Ventoy tidak tersentuh"), ("Tidak, biarkan dulu", "Lewati")],
                    0,
                )
                if confirm == 0:
                    for p, _ in leftovers:
                        try:
                            p.unlink()
                        except OSError:
                            pass
                    self.status_msg = f"Hemat {leftover_gib:.2f} GiB — sisa installer Windows dihapus."
            if sel == 3:
                self.run_external_interactive(["efibootmgr", "-v"], "Urutan Boot UEFI saat ini")

    def copy_iso_with_progress(self, src_path: Path, dest_path: Path, move_mode: bool = False) -> bool:
        try:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            total_bytes = src_path.stat().st_size
            copied = 0
            chunk_size = 4 * 1024 * 1024
            _, w = self.stdscr.getmaxyx()
            bar_w = max(20, min(60, w - 12))
            with open(src_path, "rb") as fsrc, open(dest_path, "wb") as fdst:
                while True:
                    chunk = fsrc.read(chunk_size)
                    if not chunk:
                        break
                    fdst.write(chunk)
                    copied += len(chunk)
                    pct = (copied / max(1, total_bytes)) * 100.0
                    filled = int(bar_w * (copied / max(1, total_bytes)))
                    self.draw_header_footer("Menyalin ISO ke Ventoy...", "Harap tunggu — jangan cabut flashdisk!")
                    self.safe_addstr(5, 3, f"File   : {src_path.name}", curses.A_BOLD)
                    self.safe_addstr(6, 3, f"Tujuan : {dest_path}")
                    self.safe_addstr(8, 3, "[" + "█" * filled + "░" * (bar_w - filled) + f"] {pct:5.1f}%", curses.color_pair(2) | curses.A_BOLD)
                    self.safe_addstr(9, 3, f"{human_bytes_to_gib(copied):.2f} / {human_bytes_to_gib(total_bytes):.2f} GiB")
                    self.stdscr.refresh()
            if move_mode:
                src_path.unlink()
            return True
        except Exception as exc:
            self.draw_header_footer("Gagal Menyalin ISO", "Tekan tombol apa saja untuk kembali")
            self.safe_addstr(5, 3, f"[FAIL] Error: {exc}", curses.color_pair(4) | curses.A_BOLD)
            self.stdscr.refresh()
            self.stdscr.getch()
            return False

    def find_usb_boot_entry(self) -> Optional[EfiEntry]:
        for e in self.info.efi_entries:
            if e.is_current:
                continue
            low_raw = e.raw_line.lower()
            low_lbl = e.label.lower()
            if "usb(" in low_raw or "ventoy" in low_lbl or "sandisk" in low_lbl:
                return e
        return None

    def offer_bootnext_ventoy(self, headline: str = "Restart Langsung ke Ventoy?") -> None:
        usb_entry = self.find_usb_boot_entry()
        if not usb_entry:
            self.draw_header_footer("Boot Entry USB Tidak Ditemukan", "Tekan tombol apa saja untuk kembali")
            self.safe_addstr(5, 3, "[WARN] Tidak ditemukan entri USB/Ventoy di efibootmgr.", curses.color_pair(3) | curses.A_BOLD)
            self.safe_addstr(7, 3, "Colokkan flashdisk Ventoy lalu tekan 'r' atau restart manual lewat BIOS (F2/F11/F12).")
            self.stdscr.refresh()
            self.stdscr.getch()
            return
        ans = self.prompt_choice(
            headline,
            f"Otomatis restart sekali ke {usb_entry.label} (Boot{usb_entry.num}) tanpa pencet F2/F11:",
            [
                ("Ya, sync & restart ke Ventoy sekarang", f"Jalankan sync + sudo efibootmgr -n {usb_entry.num} && sudo reboot"),
                ("Nanti saja, kembali ke menu", "Tetap di Linux dulu"),
            ],
            1,
        )
        if ans == 0:
            self.run_external_interactive(
                ["bash", "-c", f"sync && sudo efibootmgr -n {usb_entry.num} && echo 'Restarting ke Ventoy...' && sudo reboot"],
                f"Mengatur BootNext ke {usb_entry.label} (Boot{usb_entry.num})",
            )

    def screen_one_flow_auto(self) -> None:
        self.info = gather_system_info()
        # Smart auto-routing: if Windows is already installed, jump straight to finishing!
        if self.info.has_win_installed:
            self.screen_post_install()
            return

        cfg = dict(self.state.get("setup_config", {}))
        ai = dict(self.state.get("autounattend", {}))
        min_linux = max(50, int(self.info.root_used_gib) + 25)
        max_linux = max(min_linux, int(self.info.root_size_gib) - 64)
        half = max(min_linux, min(max_linux, int(self.info.root_size_gib // 2)))
        focus_win = max(min_linux, min(max_linux, int(self.info.root_size_gib * 0.35)))
        focus_linux = max(min_linux, min(max_linux, int(self.info.root_size_gib * 0.65)))

        # Quick Question 1/3: Disk split
        s_opts = [
            (f"Seimbang 50/50 (~{half}G Linux / ~{int(round(self.info.root_size_gib - half))}G Win)", "Cocok untuk kebanyakan orang"),
            (f"Lega Windows (~{focus_win}G Linux / ~{int(round(self.info.root_size_gib - focus_win))}G Win)", "Cocok kalau sering gaming / app besar di Windows"),
            (f"Lega Linux (~{focus_linux}G Linux / ~{int(round(self.info.root_size_gib - focus_linux))}G Win)", "Cocok kalau sehari-hari fokus di Linux"),
            ("Ketik angka sendiri...", f"Rentang aman Linux: {min_linux}–{max_linux} GiB"),
        ]
        rs = self.prompt_choice("Mode Otomatis [1/3] — Bagi Ruang SSD", "Pilih pembagian ruang SSD:", s_opts, 0)
        if rs is None:
            return
        if rs == 0:
            linux_gib = half
        elif rs == 1:
            linux_gib = focus_win
        elif rs == 2:
            linux_gib = focus_linux
        else:
            txt = self.prompt_text("Mode Otomatis [1/3] — Angka Sendiri", f"Ukuran Linux (GiB, {min_linux}-{max_linux}):", str(half))
            if txt is None:
                return
            try:
                linux_gib = max(min_linux, min(max_linux, int(float(txt))))
            except ValueError:
                linux_gib = half

        # Quick Question 2/3: Windows Username (Enter = default!)
        default_user = sanitize_win_username(ai.get("username") or os.environ.get("USER", "User"))
        default_host = sanitize_computer_name(ai.get("computer_name") or (f"{self.info.vendor}-WIN11" if self.info.vendor != "Unknown" else "MY-WIN11"))
        raw_user = self.prompt_text("Mode Otomatis [2/3] — Nama Akun Windows", "Ketik nama akun Windows (Enter = pakai default):", default_user)
        if raw_user is None:
            return
        username = sanitize_win_username(raw_user)

        # Quick Question 3/3: Clock sync
        rt = self.prompt_choice(
            "Mode Otomatis [3/3] — Samakan Jam Windows & Linux",
            "Supaya jam tidak loncat 7 jam saat pindah OS:",
            [
                ("Ikut jam Windows (Paling simpel)", "Otomatis dibuatkan skrip + hwclock langsung sinkron"),
                ("UTC + Registry Windows", "Otomatis dimasukkan ke autounattend.xml & file .reg"),
            ],
            0,
        )
        if rt is None:
            return
        rtc_mode = "local_rtc" if rt == 0 else "win_utc"

        # Save all preferences cleanly
        boot_label = self.info.bootloader if self.info.bootloader and self.info.bootloader != "Unknown" else "Bootloader Linux"
        cfg.update(
            {
                "windows_version": "Windows 11",
                "default_boot": f"{boot_label} (Linux utama)",
                "rtc_mode": rtc_mode,
                "network_plan": "Otomatis dilewati saat setup (autounattend.xml)",
                "clean_efi": sum(1 for e in self.info.efi_entries if e.is_stale_hint and not e.is_current) > 0,
                "export_dir": str(DEFAULT_EXPORT_DIR),
            }
        )
        ai.update(
            {
                "username": username,
                "computer_name": sanitize_computer_name(default_host if default_host.lower() != username.lower() else f"{username[:10]}-PC"),
                "password": "",
                "timezone": "SE Asia Standard Time",
                "locale": "en-US",
            }
        )
        self.state["linux_target_gib"] = linux_gib
        self.state["setup_config"] = cfg
        self.state["autounattend"] = ai
        save_state(self.state)

        # Automated execution pipeline!
        self.draw_header_footer("Mode Otomatis Sedang Berjalan...", "Menyiapkan semua file ke laptop & Ventoy")
        self.safe_addstr(5, 3, "[1/4] Membuat skrip resize, panduan 00_PANDUAN_LIVEBOOT.txt, & checklist...", curses.color_pair(1))
        self.stdscr.refresh()
        has_ventoy = bool(self.info.ventoy_mounts)
        export_bundle(self.info, self.state, DEFAULT_EXPORT_DIR, copy_to_ventoy=has_ventoy)

        self.safe_addstr(6, 3, "[2/4] Memasang autounattend.xml & ventoy.json ke Ventoy...", curses.color_pair(1))
        self.stdscr.refresh()
        write_ventoy_autounattend(self.info, self.state, DEFAULT_EXPORT_DIR, install_to_ventoy=has_ventoy)

        # Auto-detect & copy Windows ISO if missing on Ventoy!
        copied_iso_msg = "Sudah ada di Ventoy" if self.info.has_win_iso else "Belum ditemukan ISO Windows selesai"
        if has_ventoy and not self.info.has_win_iso:
            self.safe_addstr(7, 3, "[3/4] Memindai ISO Windows otomatis di laptop...", curses.color_pair(1))
            self.stdscr.refresh()
            isos, _ = scan_system_for_isos(self.info.ventoy_mounts)
            win_cands = [(p, sz) for p, sz, iw in isos if iw and sz >= 0.1]
            if win_cands:
                src_p, src_sz = win_cands[0]
                if self.info.ventoy_free_gib >= src_sz + 0.1:
                    dest_p = Path(self.info.ventoy_mounts[0]) / "Windows" / src_p.name
                    ok = self.copy_iso_with_progress(src_p, dest_p, move_mode=False)
                    copied_iso_msg = f"Disalin otomatis: {src_p.name}" if ok else "Gagal menyalin"
                else:
                    copied_iso_msg = f"Ruang Ventoy tidak cukup ({self.info.ventoy_free_gib:.1f}G < {src_sz:.1f}G)"

        # Flush USB + final check
        self.draw_header_footer("Mode Otomatis — Finalisasi...", "Menjalankan cek kesiapan & sync USB")
        self.safe_addstr(5, 3, "[4/4] Menjalankan sync & Cek Siap Restart...", curses.color_pair(1))
        self.stdscr.refresh()
        if has_ventoy:
            run_cmd(["sync"], timeout=60)
        self.info = gather_system_info()
        checks = run_preflight_checks(self.info)
        fails = sum(1 for st, _, _ in checks if st == "FAIL")

        self.status_msg = "Mode Otomatis selesai! " + ("SIAP RESTART!" if fails == 0 else f"Masih {fails} item kurang.")
        self.draw_header_footer("Mode Otomatis Selesai!", "Tekan Enter untuk melihat / kembali")
        verdict = "✔ SEMUA SIAP RESTART!" if fails == 0 else f"⚠ Hampir siap ({fails} cek perlu perhatian)"
        self.safe_addstr(4, 3, verdict, curses.color_pair(2 if fails == 0 else 3) | curses.A_BOLD)
        self.safe_addstr(6, 5, f"Pembagian SSD  : Linux ~{linux_gib} GiB │ Windows ~{int(round(self.info.root_size_gib - linux_gib))} GiB")
        self.safe_addstr(7, 5, f"Akun Windows   : {username} @ {ai['computer_name']} (tanpa password dulu)")
        self.safe_addstr(8, 5, f"ISO Windows    : {copied_iso_msg}")
        self.safe_addstr(9, 5, f"Panduan USB    : 00_PANDUAN_LIVEBOOT.txt & dualboot-setup/")
        self.safe_addstr(11, 3, "Langkah berikutnya: Restart → Boot Ventoy → Jalankan skrip di 00_PANDUAN_LIVEBOOT.txt", curses.A_BOLD)
        usb_entry = self.find_usb_boot_entry()
        if fails == 0 and usb_entry is not None:
            self.safe_addstr(13, 3, f"Tekan 'b' untuk langsung restart ke Ventoy (Boot{usb_entry.num}) tanpa pencet F2/F11!", curses.color_pair(1) | curses.A_BOLD)
        self.stdscr.refresh()
        key = self.stdscr.getch()
        if key == ord("b") and fails == 0 and usb_entry is not None:
            self.offer_bootnext_ventoy("Restart Langsung ke Ventoy (BootNext)")

    def screen_advanced(self) -> None:
        idx = 0
        while True:
            self.draw_header_footer("Menu Lanjutan (Alat Satuan)", "↑/↓: Pilih   Enter: Buka   Esc/q: Kembali")
            h, w = self.stdscr.getmaxyx()
            for i, (label, desc) in enumerate(self.advanced_items):
                y = 5 + i
                if y >= h - 4:
                    break
                if i == idx:
                    bar = f" ▸ {label:<28} {desc}"
                    self.safe_addstr(y, 2, bar.ljust(max(0, w - 5)), curses.color_pair(5) | curses.A_BOLD)
                else:
                    self.safe_addstr(y, 2, f"   {label:<28}", curses.A_BOLD)
                    self.safe_addstr(y, 33, desc, curses.A_DIM)
            self.stdscr.refresh()
            ch = self.stdscr.getch()
            if ch in (ord("q"), 27):
                break
            elif ch in (curses.KEY_UP, ord("k")):
                idx = (idx - 1) % len(self.advanced_items)
            elif ch in (curses.KEY_DOWN, ord("j")):
                idx = (idx + 1) % len(self.advanced_items)
            elif ch in (10, 13):
                if idx == 0:
                    self.screen_setup_wizard()
                elif idx == 1:
                    self.screen_autounattend()
                elif idx == 2:
                    self.screen_import_iso()
                elif idx == 3:
                    self.screen_resize_planner()
                elif idx == 4:
                    self.screen_efi_manager()
                elif idx == 5:
                    self.screen_diagnostics()
                elif idx == 6:
                    self.screen_ventoy()
                elif idx == 7:
                    self.screen_checklist()
                elif idx == 8:
                    self.screen_export()
                elif idx == 9:
                    self.offer_bootnext_ventoy("Restart Langsung ke Ventoy (BootNext)")

    def screen_diagnostics(self) -> None:
        while True:
            self.draw_header_footer("Diagnostik Kesiapan Dual Boot", "r: Refresh   Esc/q/Enter: Kembali")
            stale_cnt = sum(1 for e in self.info.efi_entries if e.is_stale_hint)
            rows = [
                ("Perangkat", f"{self.info.vendor} {self.info.product} (BIOS {self.info.bios_version}, {self.info.bios_date})", "INFO"),
                ("CPU", self.info.cpu_model, "OK"),
                ("RAM (Terbaca)", f"{self.info.ram_total_gib:.1f} GiB (sebagian dialokasikan ke iGPU)", "OK"),
                ("Mode Boot", self.info.uefi_bits, "OK" if "UEFI" in self.info.uefi_bits else "FAIL"),
                ("TPM", self.info.tpm_version, "OK" if "2" in self.info.tpm_version else "WARN"),
                ("Secure Boot", self.info.secure_boot, "OK" if self.info.secure_boot == "Disabled" else "WARN"),
                ("Partisi EFI", f"{self.info.efi_part} ({self.info.efi_size_gib:.1f} GiB, terpakai {self.info.efi_used_mib:.0f} MiB)", "OK" if self.info.efi_size_gib >= 0.5 else "WARN"),
                ("Partisi Linux /", f"{self.info.root_part} ({self.info.root_fstype}) — {self.info.root_used_gib:.1f}/{self.info.root_size_gib:.1f} GiB", "OK"),
                ("Bootloader Aktif", f"{self.info.bootloader} (Boot{self.info.boot_current})", "INFO"),
                ("NVRAM / efivarfs", f"{self.info.efivarfs_detail} ({self.info.efivarfs_use_pct}) │ {stale_cnt} entri terdeteksi lama/duplikat", "WARN" if stale_cnt > 3 else "OK"),
                ("Wi-Fi Controller", self.info.wifi_adapter, "WARN" if "MT7921" in self.info.wifi_adapter.upper() else "INFO"),
            ]
            y = 4
            for name, val, status in rows:
                color = {"OK": 2, "WARN": 3, "FAIL": 4, "INFO": 1}.get(status, 1)
                self.safe_addstr(y, 3, f"[{status:^4}]", curses.color_pair(color) | curses.A_BOLD)
                self.safe_addstr(y, 11, f"{name:<18}", curses.A_BOLD)
                self.safe_addstr(y, 30, val)
                y += 1

            y += 1
            self.safe_addstr(y, 3, "Catatan penting:", curses.color_pair(1) | curses.A_BOLD)
            self.safe_addstr(y + 1, 5, "• Secure Boot mati memudahkan instalasi; aktifkan lagi nanti jika butuh anti-cheat game.")
            self.safe_addstr(y + 2, 5, "• Beberapa kartu Wi-Fi butuh driver manual saat setup Windows (siapkan LAN / tethering HP).")
            self.safe_addstr(y + 3, 5, "• Partisi Linux utama (/) harus dikecilkan dari Live USB, bukan saat Linux sedang aktif.")

            self.stdscr.refresh()
            ch = self.stdscr.getch()
            if ch in (ord("q"), 27, 10, 13):
                break
            elif ch == ord("r"):
                self.info = gather_system_info()

    def screen_ventoy(self) -> None:
        while True:
            self.draw_header_footer("Ventoy USB & Pengecekan ISO", "r: Refresh   Esc/q/Enter: Kembali")
            y = 4
            if not self.info.ventoy_mounts:
                self.safe_addstr(y, 3, "[WARN] Flashdisk Ventoy tidak ditemukan / belum ter-mount.", curses.color_pair(3) | curses.A_BOLD)
                self.safe_addstr(y + 2, 5, "Colokkan flashdisk Ventoy lalu tekan 'r' untuk scan ulang.")
            else:
                mp = self.info.ventoy_mounts[0]
                self.safe_addstr(y, 3, f"Mount Point : {mp}", curses.A_BOLD)
                self.safe_addstr(y + 1, 3, f"Ruang Kosong: {self.info.ventoy_free_gib:.1f} GiB / {self.info.ventoy_total_gib:.1f} GiB")
                win_txt = "SUDAH ADA" if self.info.has_win_iso else "BELUM ADA (download Windows 11 ISO dulu!)"
                win_c = curses.color_pair(2) if self.info.has_win_iso else curses.color_pair(3)
                lin_txt = "SUDAH ADA" if self.info.has_linux_iso else "BELUM ADA"
                lin_c = curses.color_pair(2) if self.info.has_linux_iso else curses.color_pair(3)

                self.safe_addstr(y + 3, 3, "ISO Windows   : ")
                self.safe_addstr(y + 3, 19, win_txt, win_c | curses.A_BOLD)
                self.safe_addstr(y + 4, 3, "ISO Linux Live: ")
                self.safe_addstr(y + 4, 19, lin_txt, lin_c | curses.A_BOLD)

                self.safe_addstr(y + 6, 3, "Daftar file .ISO di Ventoy:", curses.color_pair(1) | curses.A_BOLD)
                for idx, (fname, sz) in enumerate(self.info.ventoy_isos):
                    self.safe_addstr(y + 7 + idx, 5, f"• {fname} ({sz:.2f} GiB)")
                if not self.info.ventoy_isos:
                    self.safe_addstr(y + 7, 5, "(tidak ada file .iso)", curses.A_DIM)

            self.stdscr.refresh()
            ch = self.stdscr.getch()
            if ch in (ord("q"), 27, 10, 13):
                break
            elif ch == ord("r"):
                self.info = gather_system_info()

    def screen_resize_planner(self) -> None:
        min_linux = max(50, int(self.info.root_used_gib) + 25)
        max_linux = max(min_linux, int(self.info.root_size_gib) - 64)
        linux_gib = int(self.state.get("linux_target_gib", 200))
        linux_gib = max(min_linux, min(linux_gib, max_linux))

        while True:
            self.draw_header_footer(
                "Planner Resize Partisi (Dry-Run)",
                "←/→ atau h/l: ±10 GiB   Shift+←/→: ±1 GiB   s: Export Skrip   Esc/q: Kembali",
            )
            h, w = self.stdscr.getmaxyx()
            win_gib = max(0, int(round(self.info.root_size_gib - linux_gib)))
            part_end_mib = int((self.info.root_start_bytes // (1024 * 1024)) + (linux_gib * 1024))

            self.safe_addstr(4, 3, f"Disk Target : {self.info.nvme_disk} ({self.info.disk_total_gib:.1f} GiB)", curses.A_BOLD)
            self.safe_addstr(5, 3, f"Partisi /   : {self.info.root_part} (terpakai {self.info.root_used_gib:.1f} GiB / total {self.info.root_size_gib:.1f} GiB)")
            self.safe_addstr(6, 3, f"Batas Aman  : Linux minimal {min_linux} GiB │ Windows minimal 64 GiB", curses.A_DIM)

            # Visual bar
            bar_w = max(20, min(64, w - 10))
            efi_w = max(1, int(bar_w * (self.info.efi_size_gib / max(1.0, self.info.disk_total_gib))))
            rem_w = max(2, bar_w - efi_w)
            lin_w = max(1, int(rem_w * (linux_gib / max(1.0, self.info.root_size_gib))))
            win_w = max(1, rem_w - lin_w)

            self.safe_addstr(8, 3, "Simulasi Layout SSD:", curses.color_pair(1) | curses.A_BOLD)
            x = 3
            self.safe_addstr(9, x, "█" * efi_w, curses.color_pair(3))
            x += efi_w
            self.safe_addstr(9, x, "█" * lin_w, curses.color_pair(2))
            x += lin_w
            self.safe_addstr(9, x, "█" * win_w, curses.color_pair(1))

            self.safe_addstr(10, 3, f"■ EFI {self.info.efi_size_gib:.1f} GiB", curses.color_pair(3))
            self.safe_addstr(10, 20, f"■ Linux {linux_gib} GiB", curses.color_pair(2) | curses.A_BOLD)
            self.safe_addstr(10, 40, f"■ Windows (Unallocated) ~{win_gib} GiB", curses.color_pair(1) | curses.A_BOLD)

            self.safe_addstr(12, 3, "Preview perintah aman (JALANKAN HANYA DARI LIVE USB):", curses.color_pair(6) | curses.A_BOLD)
            fs_shrink_gib = max(20, linux_gib - 1)
            self.safe_addstr(13, 5, f"sudo e2fsck -f -y {self.info.root_part}")
            self.safe_addstr(14, 5, f"sudo resize2fs {self.info.root_part} {fs_shrink_gib}G  # buffer 1 GiB")
            self.safe_addstr(15, 5, f"sudo parted {self.info.nvme_disk} unit MiB resizepart {self.info.root_part_num} {part_end_mib}MiB")
            self.safe_addstr(16, 5, f"sudo resize2fs {self.info.root_part}  # expand pas ke batas partisi")

            self.safe_addstr(18, 3, "Catatan: Tool ini sengaja TIDAK mengecilkan partisi / yang sedang aktif.", curses.color_pair(3))
            self.safe_addstr(19, 3, "Tekan 's' untuk menyimpan skrip aman ke folder generated/resize_from_liveusb.sh", curses.A_DIM)

            self.stdscr.refresh()
            ch = self.stdscr.getch()
            if ch in (ord("q"), 27):
                break
            elif ch in (curses.KEY_LEFT, ord("h")):
                linux_gib = max(min_linux, linux_gib - 10)
            elif ch in (curses.KEY_RIGHT, ord("l")):
                linux_gib = min(max_linux, linux_gib + 10)
            elif ch in (curses.KEY_SLEFT, ord("H")):
                linux_gib = max(min_linux, linux_gib - 1)
            elif ch in (curses.KEY_SRIGHT, ord("L")):
                linux_gib = min(max_linux, linux_gib + 1)
            elif ch == ord("s"):
                self.state["linux_target_gib"] = linux_gib
                save_state(self.state)
                DEFAULT_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
                p = DEFAULT_EXPORT_DIR / "resize_from_liveusb.sh"
                p.write_text(build_resize_script(self.info, linux_gib), encoding="utf-8")
                p.chmod(0o755)
                self.status_msg = f"Skrip resize disimpan: {p}"
                self.safe_addstr(h - 4, 3, f"✔ Tersimpan: {p}", curses.color_pair(2) | curses.A_BOLD)
                self.stdscr.refresh()
                curses.napms(1200)

        self.state["linux_target_gib"] = linux_gib
        save_state(self.state)

    def screen_efi_manager(self) -> None:
        idx = 0
        offset = 0
        while True:
            self.draw_header_footer(
                "Kelola Entri EFI / NVRAM",
                "↑/↓: Pilih   Space: Tandai   a: Tandai Semua Stale   s: Export Skrip   Esc/q: Kembali",
            )
            h, w = self.stdscr.getmaxyx()
            entries = self.info.efi_entries
            if not entries:
                self.safe_addstr(5, 3, "Tidak ada entri efibootmgr yang terbaca.", curses.color_pair(3))
                self.stdscr.refresh()
                ch = self.stdscr.getch()
                if ch in (ord("q"), 27, 10, 13):
                    break
                continue

            selected_count = sum(1 for e in entries if e.selected)
            self.safe_addstr(
                4,
                3,
                f"efivarfs: {self.info.efivarfs_detail} ({self.info.efivarfs_use_pct})  │  Boot Aktif: Boot{self.info.boot_current}  │  Ditandai hapus: {selected_count}",
                curses.A_BOLD,
            )
            self.safe_addstr(5, 3, "Legenda: [AKTIF] tidak boleh dihapus  │  [LAMA?] kandidat duplikat/sisa VenHw", curses.A_DIM)

            visible = max(3, h - 11)
            if idx < offset:
                offset = idx
            elif idx >= offset + visible:
                offset = idx - visible + 1

            for row in range(visible):
                ei = offset + row
                if ei >= len(entries):
                    break
                e = entries[ei]
                y = 7 + row
                mark = "[x]" if e.selected else "[ ]"
                tag = "[AKTIF]" if e.is_current else ("[LAMA?]" if e.is_stale_hint else "       ")
                text = f" {mark} Boot{e.num}{'*' if e.active else ' '}  {tag}  {e.label}"
                if ei == idx:
                    self.safe_addstr(y, 2, text.ljust(max(0, w - 5)), curses.color_pair(5) | curses.A_BOLD)
                else:
                    col = curses.color_pair(2) if e.is_current else (curses.color_pair(3) if e.is_stale_hint else 0)
                    self.safe_addstr(y, 2, text, col)

            self.stdscr.refresh()
            ch = self.stdscr.getch()
            if ch in (ord("q"), 27):
                break
            elif ch in (curses.KEY_UP, ord("k")) and idx > 0:
                idx -= 1
            elif ch in (curses.KEY_DOWN, ord("j")) and idx < len(entries) - 1:
                idx += 1
            elif ch == ord(" "):
                if not entries[idx].is_current:
                    entries[idx].selected = not entries[idx].selected
            elif ch == ord("a"):
                for e in entries:
                    if e.is_stale_hint and not e.is_current:
                        e.selected = True
            elif ch == ord("c"):
                for e in entries:
                    e.selected = False
            elif ch == ord("s"):
                sel = [e for e in entries if e.selected and not e.is_current]
                if not sel:
                    self.safe_addstr(h - 4, 3, "Belum ada entri yang ditandai (Space atau 'a').", curses.color_pair(3))
                else:
                    DEFAULT_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
                    p = DEFAULT_EXPORT_DIR / "clean_efi_entries.sh"
                    p.write_text(build_efi_cleanup_script(sel), encoding="utf-8")
                    p.chmod(0o755)
                    self.status_msg = f"Skrip EFI cleanup disimpan: {p}"
                    self.safe_addstr(h - 4, 3, f"✔ Tersimpan: {p} ({len(sel)} entri)", curses.color_pair(2) | curses.A_BOLD)
                self.stdscr.refresh()
                curses.napms(1200)

    def screen_checklist(self) -> None:
        checklist = self.state.get("checklist", DEFAULT_CHECKLIST)
        idx = 0
        while True:
            self.draw_header_footer(
                "Checklist Setup Dual Boot",
                "↑/↓: Pilih   Space/Enter: Tandai Selesai   Esc/q: Kembali",
            )
            h, w = self.stdscr.getmaxyx()
            done_cnt = sum(1 for c in checklist if c.get("done"))
            self.safe_addstr(4, 3, f"Progres: {done_cnt}/{len(checklist)} langkah selesai", curses.color_pair(2) | curses.A_BOLD)

            for i, item in enumerate(checklist):
                y = 6 + i
                if y >= h - 4:
                    break
                mark = "[✔]" if item.get("done") else "[ ]"
                line = f" {mark} {i + 1}. {item.get('text')}"
                if i == idx:
                    self.safe_addstr(y, 2, line.ljust(max(0, w - 5)), curses.color_pair(5) | curses.A_BOLD)
                else:
                    col = curses.color_pair(2) if item.get("done") else 0
                    self.safe_addstr(y, 2, line, col)

            self.stdscr.refresh()
            ch = self.stdscr.getch()
            if ch in (ord("q"), 27):
                break
            elif ch in (curses.KEY_UP, ord("k")) and idx > 0:
                idx -= 1
            elif ch in (curses.KEY_DOWN, ord("j")) and idx < len(checklist) - 1:
                idx += 1
            elif ch in (ord(" "), 10, 13):
                checklist[idx]["done"] = not checklist[idx].get("done", False)
                self.state["checklist"] = checklist
                save_state(self.state)

    def prompt_text(self, title: str, prompt: str, initial: str = "") -> Optional[str]:
        curses.curs_set(1)
        buf = list(initial)
        try:
            while True:
                self.draw_header_footer(title, "Ketik nilai lalu Enter   Backspace: Hapus   Esc: Batal")
                h, w = self.stdscr.getmaxyx()
                self.safe_addstr(5, 3, prompt, curses.A_BOLD)
                self.safe_addstr(7, 3, f"Default: {initial}", curses.A_DIM)
                cur_str = "".join(buf)
                self.safe_addstr(9, 3, "> ", curses.color_pair(1) | curses.A_BOLD)
                self.safe_addstr(9, 5, cur_str)
                cursor_x = min(w - 2, 5 + len(cur_str))
                try:
                    self.stdscr.move(9, cursor_x)
                except curses.error:
                    pass
                self.stdscr.refresh()
                ch = self.stdscr.getch()
                if ch == 27:  # Esc
                    return None
                elif ch in (10, 13):  # Enter
                    val = "".join(buf).strip()
                    return val if val else initial
                elif ch in (curses.KEY_BACKSPACE, 127, 8):
                    if buf:
                        buf.pop()
                elif 32 <= ch <= 126:
                    if len(buf) < max(10, w - 12):
                        buf.append(chr(ch))
        finally:
            curses.curs_set(0)

    def prompt_choice(self, title: str, subtitle: str, options: List[Tuple[str, str]], current_idx: int = 0) -> Optional[int]:
        idx = max(0, min(current_idx, len(options) - 1))
        while True:
            self.draw_header_footer(title, "↑/↓ atau j/k: Pilih   Enter: Konfirmasi   Esc/q: Batal")
            h, w = self.stdscr.getmaxyx()
            self.safe_addstr(4, 3, subtitle, curses.A_BOLD)
            for i, (label, desc) in enumerate(options):
                y = 6 + i * 2
                if y >= h - 4:
                    break
                prefix = " ▸ " if i == idx else "   "
                if i == idx:
                    self.safe_addstr(y, 2, f"{prefix}{label}".ljust(max(0, w - 5)), curses.color_pair(5) | curses.A_BOLD)
                else:
                    self.safe_addstr(y, 2, f"{prefix}{label}", curses.A_BOLD)
                self.safe_addstr(y + 1, 5, desc, curses.A_DIM)
            self.stdscr.refresh()
            ch = self.stdscr.getch()
            if ch in (ord("q"), 27):
                return None
            elif ch in (curses.KEY_UP, ord("k")):
                idx = (idx - 1) % len(options)
            elif ch in (curses.KEY_DOWN, ord("j")):
                idx = (idx + 1) % len(options)
            elif ch in (10, 13):
                return idx

    def screen_setup_wizard(self) -> None:
        cfg = dict(self.state.get("setup_config", {}))
        min_linux = max(50, int(self.info.root_used_gib) + 25)
        max_linux = max(min_linux, int(self.info.root_size_gib) - 64)

        # Step 1: Target Windows Version
        os_opts = [
            ("Windows 11", f"Direkomendasikan — cek TPM: {self.info.tpm_version} | UEFI: {self.info.uefi_bits}"),
            ("Windows 10", "Alternatif lebih ringan (dukungan resmi terbatas)"),
        ]
        sel_os = 0 if cfg.get("windows_version", "Windows 11") == "Windows 11" else 1
        r = self.prompt_choice("Wizard [1/6] — Versi Windows", "Pilih versi Windows yang mau dipasang:", os_opts, sel_os)
        if r is None:
            return
        cfg["windows_version"] = os_opts[r][0]

        # Step 2: Disk Allocation Preset or Custom Input
        half = max(min_linux, min(max_linux, int(self.info.root_size_gib // 2)))
        focus_linux = max(min_linux, min(max_linux, int(self.info.root_size_gib * 0.65)))
        focus_win = max(min_linux, min(max_linux, int(self.info.root_size_gib * 0.35)))
        size_opts = [
            (f"Seimbang 50/50 (~{half} GiB Linux)", f"Sisa ~{int(round(self.info.root_size_gib - half))} GiB untuk Windows"),
            (f"Lebih lega Linux (~{focus_linux} GiB Linux)", f"Sisa ~{int(round(self.info.root_size_gib - focus_linux))} GiB untuk Windows"),
            (f"Lebih lega Windows (~{focus_win} GiB Linux)", f"Sisa ~{int(round(self.info.root_size_gib - focus_win))} GiB untuk Windows"),
            ("Isi sendiri (ketik angka GiB)", f"Batas aman untuk Linux: {min_linux} – {max_linux} GiB"),
        ]
        r = self.prompt_choice("Wizard [2/6] — Bagi Ruang SSD", "Mau bagi ruang SSD untuk Linux vs Windows seperti apa?", size_opts, 0)
        if r is None:
            return
        if r == 0:
            linux_gib = half
        elif r == 1:
            linux_gib = focus_linux
        elif r == 2:
            linux_gib = focus_win
        else:
            cur_val = str(self.state.get("linux_target_gib", half))
            txt = self.prompt_text(
                "Wizard [2/6] — Angka Sendiri (GiB)",
                f"Ketik ukuran untuk Linux dalam GiB ({min_linux} s/d {max_linux}):",
                cur_val,
            )
            if txt is None:
                return
            try:
                parsed = int(float(txt))
                linux_gib = max(min_linux, min(max_linux, parsed))
            except ValueError:
                linux_gib = half

        # Step 3: Default Bootloader & RTC Mode
        boot_label = self.info.bootloader if self.info.bootloader and self.info.bootloader != "Unknown" else "Bootloader Linux"
        boot_opts = [
            (f"{boot_label} (Linux utama)", "Saat menyala masuk menu Linux dulu (disarankan)"),
            ("Windows Boot Manager", "Saat menyala langsung masuk Windows otomatis"),
        ]
        r = self.prompt_choice("Wizard [3/6] — OS Utama Saat Menyala", "Laptop mau otomatis masuk ke mana dulu?", boot_opts, 0)
        if r is None:
            return
        cfg["default_boot"] = boot_opts[r][0]

        rtc_opts = [
            ("Ikut jam Windows (Paling simpel)", "Jalankan fix_rtc_linux.sh sekali di Linux — beres"),
            ("Pakai UTC + file registry Windows", "Lebih rapi, tapi perlu klik windows_utc_fix.reg sekali di Windows"),
        ]
        r = self.prompt_choice("Wizard [4/6] — Samakan Jam Windows & Linux", "Supaya jam tidak maju/mundur 7 jam saat pindah OS:", rtc_opts, 0)
        if r is None:
            return
        cfg["rtc_mode"] = "local_rtc" if r == 0 else "win_utc"

        # Step 4: Network / Driver Prep Note & EFI Cleanup
        net_opts = [
            ("Tethering HP / kabel LAN", "Paling praktis kalau Wi-Fi belum terbaca saat install Windows"),
            ("Siapkan driver Wi-Fi di flashdisk", "Simpan file driver Wi-Fi sebelum mulai install"),
            ("Lewati saja", "Sudah siap / tidak perlu catatan"),
        ]
        r = self.prompt_choice("Wizard [5/6] — Internet Saat Install Windows", "Cadangan internet jika Wi-Fi belum aktif waktu setup:", net_opts, 0)
        if r is None:
            return
        cfg["network_plan"] = net_opts[r][0]

        stale_cnt = sum(1 for e in self.info.efi_entries if e.is_stale_hint and not e.is_current)
        efi_opts = [
            (f"Ya, buatkan skrip hapus {stale_cnt} menu boot lama", "Tidak langsung dihapus — kamu tetap diminta konfirmasi dulu"),
            ("Tidak usah, biarkan dulu", "Lewati pembuatan skrip pembersihan menu boot"),
        ]
        r = self.prompt_choice("Wizard [5/6] — Rapikan Menu Boot Lama", f"Terdeteksi {stale_cnt} sisa menu boot lama/duplikat di BIOS:", efi_opts, 0 if stale_cnt > 0 else 1)
        if r is None:
            return
        cfg["clean_efi"] = r == 0

        # Step 5: Custom Output Directory & Copy to Ventoy
        out_dir_str = self.prompt_text(
            "Setup Wizard [6/6] — Lokasi Output",
            "Folder penyimpanan bundle skrip & ringkasan:",
            str(cfg.get("export_dir", DEFAULT_EXPORT_DIR)),
        )
        if out_dir_str is None:
            return
        export_dir = Path(out_dir_str).expanduser()
        cfg["export_dir"] = str(export_dir)

        copy_ventoy = False
        if self.info.ventoy_mounts:
            v_opts = [
                ("Ya, salin juga ke Ventoy", f"Salin ke {self.info.ventoy_mounts[0]}/dualboot-setup/"),
                ("Tidak, simpan di folder lokal saja", f"Hanya simpan di {export_dir}"),
            ]
            rv = self.prompt_choice("Setup Wizard [6/6] — Salin ke Ventoy", "Mau salin skrip Live USB langsung ke flashdisk Ventoy?", v_opts, 0)
            if rv is None:
                return
            copy_ventoy = rv == 0

        # Step 6: Review & Confirm Generate
        win_gib = max(0, int(round(self.info.root_size_gib - linux_gib)))
        while True:
            self.draw_header_footer("Konfirmasi Setup Custom", "Enter: Generate Paket Setup   Esc/q: Batal")
            self.safe_addstr(4, 3, "Ringkasan pilihan custom kamu:", curses.color_pair(1) | curses.A_BOLD)
            self.safe_addstr(6, 5, f"Target Windows   : {cfg['windows_version']}")
            self.safe_addstr(7, 5, f"Alokasi SSD      : Linux ~{linux_gib} GiB  │  Windows ~{win_gib} GiB")
            self.safe_addstr(8, 5, f"Boot Default     : {cfg['default_boot']}")
            self.safe_addstr(9, 5, f"Mode Jam (RTC)   : {'Local RTC (Linux)' if cfg['rtc_mode'] == 'local_rtc' else 'UTC + Windows .reg'}")
            self.safe_addstr(10, 5, f"Jaringan Setup   : {cfg['network_plan']}")
            self.safe_addstr(11, 5, f"Skrip EFI Lama   : {'Ya (' + str(stale_cnt) + ' entri)' if cfg['clean_efi'] else 'Tidak'}")
            self.safe_addstr(12, 5, f"Output Lokal     : {export_dir}")
            self.safe_addstr(13, 5, f"Salin ke Ventoy  : {'Ya' if copy_ventoy else 'Tidak'}")
            self.safe_addstr(15, 3, "Tekan Enter untuk menyimpan konfigurasi & membuat semua skrip aman.", curses.color_pair(2) | curses.A_BOLD)
            self.stdscr.refresh()
            ch = self.stdscr.getch()
            if ch in (ord("q"), 27):
                return
            elif ch in (10, 13):
                break

        self.state["linux_target_gib"] = linux_gib
        self.state["setup_config"] = cfg
        save_state(self.state)

        created, copied_dir = export_bundle(self.info, self.state, export_dir, copy_to_ventoy=copy_ventoy)
        self.status_msg = f"Setup selesai! {len(created)} file dibuat di {export_dir}"
        self.draw_header_footer("Setup Bundle Berhasil Dibuat!", "Tekan tombol apa saja untuk kembali")
        self.safe_addstr(4, 3, f"✔ {len(created)} file berhasil dibuat:", curses.color_pair(2) | curses.A_BOLD)
        for i, p in enumerate(created):
            self.safe_addstr(6 + i, 5, f"• {p}")
        if copied_dir:
            self.safe_addstr(7 + len(created), 3, f"✔ Ikut disalin ke Ventoy: {copied_dir}", curses.color_pair(2) | curses.A_BOLD)
        self.stdscr.refresh()
        self.stdscr.getch()

    def screen_autounattend(self) -> None:
        ai = dict(self.state.get("autounattend", {}))
        cfg = self.state.get("setup_config", {})

        default_user = sanitize_win_username(os.environ.get("USER", "User"))
        default_host = sanitize_computer_name(f"{self.info.vendor}-WIN11") if self.info.vendor != "Unknown" else "MY-WIN11"

        raw_user = self.prompt_text(
            "Otomatisasi Windows [1/5] — Nama Akun",
            "Ketik nama akun Windows yang kamu mau (maks 20 karakter):",
            ai.get("username", default_user),
        )
        if raw_user is None:
            return
        username = sanitize_win_username(raw_user)

        raw_host = self.prompt_text(
            "Otomatisasi Windows [2/5] — Nama Laptop/PC",
            "Ketik nama perangkat di Windows (huruf, angka, atau '-', maks 15 karakter):",
            ai.get("computer_name", default_host),
        )
        if raw_host is None:
            return
        computer_name = sanitize_computer_name(raw_host)

        pw_opts = [
            ("Tanpa password dulu (Direkomendasikan)", "Lebih aman — atur PIN/password nanti setelah masuk Windows"),
            ("Input password sekarang", "Disimpan plaintext di autounattend.xml pada flashdisk USB"),
        ]
        rp = self.prompt_choice("Auto-Install Windows [3/5] — Password", "Opsi password akun lokal Windows:", pw_opts, 0)
        if rp is None:
            return
        password = ""
        if rp == 1:
            raw_pw = self.prompt_text(
                "Auto-Install Windows [3/5] — Isi Password",
                "Ketik password akun Windows (Esc untuk batal):",
                "",
            )
            if raw_pw is None:
                return
            password = raw_pw

        tz_opts = [(desc, tz_id) for tz_id, desc in TIMEZONE_CHOICES]
        cur_tz = ai.get("timezone", "SE Asia Standard Time")
        cur_tz_idx = next((i for i, (tz_id, _) in enumerate(TIMEZONE_CHOICES) if tz_id == cur_tz), 0)
        rtz = self.prompt_choice("Auto-Install Windows [4/5] — Zona Waktu", "Pilih zona waktu Windows:", tz_opts, cur_tz_idx)
        if rtz is None:
            return
        timezone = TIMEZONE_CHOICES[rtz][0]

        install_ventoy = False
        if self.info.ventoy_mounts:
            vroot = self.info.ventoy_mounts[0]
            v_opts = [
                ("Ya, pasang langsung ke Ventoy", f"Tulis ke {vroot}/ventoy/ + buat folder {vroot}/Windows/"),
                ("Tidak, simpan di folder lokal saja", f"Simpan di {cfg.get('export_dir', DEFAULT_EXPORT_DIR)}"),
            ]
            rv = self.prompt_choice(
                "Auto-Install Windows [5/5] — Pasang ke Ventoy",
                "Langsung aktifkan plugin auto_install di flashdisk Ventoy?",
                v_opts,
                0,
            )
            if rv is None:
                return
            install_ventoy = rv == 0

        rtc_mode = cfg.get("rtc_mode", "local_rtc")
        while True:
            self.draw_header_footer("Konfirmasi Auto-Install Windows", "Enter: Generate autounattend.xml   Esc/q: Batal")
            self.safe_addstr(4, 3, "Ringkasan Auto-Install (aman dual boot — tanpa wipe disk!):", curses.color_pair(1) | curses.A_BOLD)
            self.safe_addstr(6, 5, f"Username Lokal   : {username}")
            self.safe_addstr(7, 5, f"Nama Komputer    : {computer_name}")
            self.safe_addstr(8, 5, f"Password         : {'(kosong — atur nanti)' if not password else '*' * len(password) + ' (plaintext di XML)'}")
            self.safe_addstr(9, 5, f"Zona Waktu       : {timezone}")
            self.safe_addstr(10, 5, "Otomatisasi Setup : Lewati Wi-Fi & akun Microsoft, matikan Fast Startup")
            self.safe_addstr(11, 5, f"Sync Jam (RTC)   : {'Otomatis UTC via XML' if rtc_mode == 'win_utc' else 'Ikut Local RTC Linux'}")
            self.safe_addstr(12, 5, f"Pasang ke Ventoy : {'Ya (/ventoy/ + /Windows/)' if install_ventoy else 'Tidak'}")
            self.safe_addstr(14, 3, "Tekan Enter untuk membuat autounattend.xml + ventoy.json.", curses.color_pair(2) | curses.A_BOLD)
            self.stdscr.refresh()
            ch = self.stdscr.getch()
            if ch in (ord("q"), 27):
                return
            elif ch in (10, 13):
                break

        ai.update(
            {
                "username": username,
                "computer_name": computer_name,
                "password": password,
                "timezone": timezone,
                "locale": "en-US",
            }
        )
        self.state["autounattend"] = ai
        save_state(self.state)

        export_dir = Path(cfg.get("export_dir", DEFAULT_EXPORT_DIR)).expanduser()
        created, installed_dir = write_ventoy_autounattend(self.info, self.state, export_dir, install_to_ventoy=install_ventoy)
        self.status_msg = f"Auto-Install dibuat ({username} @ {computer_name})"
        self.draw_header_footer("Auto-Install Berhasil Dibuat!", "Tekan tombol apa saja untuk kembali")
        self.safe_addstr(4, 3, "✔ File berhasil dibuat:", curses.color_pair(2) | curses.A_BOLD)
        y = 6
        for p in created:
            self.safe_addstr(y, 5, f"• {p}")
            y += 1
        if installed_dir:
            self.safe_addstr(y + 1, 3, f"✔ Dipasang ke Ventoy: {installed_dir}", curses.color_pair(2) | curses.A_BOLD)
            self.safe_addstr(y + 2, 3, f"✔ Taruh ISO Windows 11 di folder: {self.info.ventoy_mounts[0]}/Windows/", curses.color_pair(1) | curses.A_BOLD)
            self.safe_addstr(y + 3, 5, "ISO Linux di root Ventoy tetap aman & tidak terganggu.", curses.A_DIM)
        self.stdscr.refresh()
        self.stdscr.getch()

    def browse_for_iso(self, start_dir: Optional[Path] = None) -> Optional[Path]:
        cur = (start_dir or Path.home()).expanduser()
        if not cur.exists() or not cur.is_dir():
            cur = Path.home()
        idx = 0
        offset = 0

        while True:
            entries: List[Tuple[str, Optional[Path], str]] = []
            if cur.parent != cur:
                entries.append((".. (Folder di atasnya)", cur.parent, "UP"))
            try:
                children = sorted(cur.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
                for ch in children:
                    if ch.name.startswith("."):
                        continue
                    if ch.is_dir():
                        entries.append((f"[DIR] {ch.name}/", ch, "DIR"))
                    elif ch.is_file() and ch.suffix.lower() == ".iso":
                        try:
                            sz = human_bytes_to_gib(ch.stat().st_size)
                        except OSError:
                            sz = 0.0
                        badge = "[WIN]" if is_windows_iso_name(ch.name) else "[ISO]"
                        entries.append((f"{badge} {ch.name} ({sz:.2f} GiB)", ch, "ISO"))
            except PermissionError:
                entries.append(("(Tidak ada izin membaca folder ini)", None, "INFO"))

            if idx >= len(entries):
                idx = max(0, len(entries) - 1)

            self.draw_header_footer(
                "Jelajahi Folder (Tanpa Mengetik)",
                "↑/↓: Pilih   Enter: Buka/Pilih ISO   ←/Backspace: Naik   Esc/q: Batal",
            )
            h, w = self.stdscr.getmaxyx()
            self.safe_addstr(4, 3, f"Lokasi: {cur}", curses.color_pair(1) | curses.A_BOLD)
            visible = max(3, h - 10)
            if idx < offset:
                offset = idx
            elif idx >= offset + visible:
                offset = idx - visible + 1

            if not entries:
                self.safe_addstr(6, 5, "(Kosong — tidak ada subfolder atau file .iso)", curses.A_DIM)
            else:
                for row in range(visible):
                    ei = offset + row
                    if ei >= len(entries):
                        break
                    label, _, kind = entries[ei]
                    y = 6 + row
                    if ei == idx:
                        self.safe_addstr(y, 2, f" ▸ {label}".ljust(max(0, w - 5)), curses.color_pair(5) | curses.A_BOLD)
                    else:
                        col = curses.color_pair(2) | curses.A_BOLD if kind == "ISO" else (curses.color_pair(1) if kind == "DIR" else 0)
                        self.safe_addstr(y, 2, f"   {label}", col)

            self.stdscr.refresh()
            key = self.stdscr.getch()
            if key in (ord("q"), 27):
                return None
            elif key in (curses.KEY_UP, ord("k")) and idx > 0:
                idx -= 1
            elif key in (curses.KEY_DOWN, ord("j")) and idx < len(entries) - 1:
                idx += 1
            elif key in (curses.KEY_LEFT, curses.KEY_BACKSPACE, 127, 8):
                if cur.parent != cur:
                    cur = cur.parent
                    idx = 0
                    offset = 0
            elif key in (10, 13) and entries:
                _, target, kind = entries[idx]
                if target is None:
                    continue
                if kind in ("DIR", "UP"):
                    cur = target
                    idx = 0
                    offset = 0
                elif kind == "ISO":
                    return target

    def screen_import_iso(self) -> None:
        self.draw_header_footer("Salin ISO Windows ke Ventoy", "Memindai semua folder umum otomatis...")
        self.safe_addstr(5, 3, "Sedang menganalisis ~/Downloads, ~/Desktop, ~/Documents, & drive lain...", curses.A_DIM)
        self.stdscr.refresh()

        isos, partials = scan_system_for_isos(self.info.ventoy_mounts)

        actions: List[Tuple[str, Optional[Path], float, bool]] = []
        for p, sz, is_win in isos:
            badge = "[WIN]" if is_win else "[ISO]"
            status = " (BELUM SELESAI / 0 byte)" if sz < 0.1 else f" ({sz:.2f} GiB)"
            actions.append((f"{badge} {p.name}{status}", p, sz, is_win))
        for part_p, part_sz in partials:
            actions.append((f"[DOWNLOADING] {part_p.name} ({part_sz:.2f} GiB)", part_p, part_sz, False))

        browse_idx = len(actions)
        actions.append(("Jelajahi folder secara visual (tanpa mengetik)...", None, 0.0, False))
        manual_idx = len(actions)
        actions.append(("Ketik lokasi folder manual...", None, 0.0, False))
        rescan_idx = len(actions)
        actions.append(("Pindai ulang semua folder", None, 0.0, False))

        idx = 0
        offset = 0
        chosen_iso: Optional[Tuple[Path, float, bool]] = None

        while True:
            self.draw_header_footer(
                "Salin ISO Windows ke Ventoy (Auto-Scan)",
                "↑/↓: Pilih   Enter: Lanjut   r: Pindai Ulang   Esc/q: Kembali",
            )
            h, w = self.stdscr.getmaxyx()
            summary = f"Hasil scan otomatis: {len(isos)} file .iso"
            if partials:
                summary += f" │ {len(partials)} sedang download"
            self.safe_addstr(4, 3, summary, curses.color_pair(1) | curses.A_BOLD)

            visible = max(3, (h - 10) // 2)
            if idx < offset:
                offset = idx
            elif idx >= offset + visible:
                offset = idx - visible + 1

            for row in range(visible):
                ai = offset + row
                if ai >= len(actions):
                    break
                label, target_p, sz, is_win = actions[ai]
                y = 6 + row * 2
                if y + 1 >= h - 3:
                    break
                sub = str(target_p.parent) if target_p is not None else (
                    "Buka pemilih folder pakai tombol panah" if ai == browse_idx else (
                        "Masukkan path folder sendiri jika tidak ada di daftar" if ai == manual_idx else "Scan ulang jika download baru saja selesai"
                    )
                )
                if ai == idx:
                    self.safe_addstr(y, 2, f" ▸ {label}".ljust(max(0, w - 5)), curses.color_pair(5) | curses.A_BOLD)
                else:
                    if label.startswith("[WIN]") and sz >= 0.1:
                        col = curses.color_pair(2) | curses.A_BOLD
                    elif label.startswith("[DOWNLOADING]") or "(BELUM SELESAI" in label:
                        col = curses.color_pair(3)
                    else:
                        col = curses.A_BOLD if target_p is None else 0
                    self.safe_addstr(y, 2, f"   {label}", col)
                self.safe_addstr(y + 1, 5, sub, curses.A_DIM)

            self.stdscr.refresh()
            key = self.stdscr.getch()
            if key in (ord("q"), 27):
                return
            elif key in (curses.KEY_UP, ord("k")) and idx > 0:
                idx -= 1
            elif key in (curses.KEY_DOWN, ord("j")) and idx < len(actions) - 1:
                idx += 1
            elif key == ord("r"):
                self.screen_import_iso()
                return
            elif key in (10, 13):
                if idx == rescan_idx:
                    self.screen_import_iso()
                    return
                elif idx == browse_idx:
                    picked = self.browse_for_iso(Path.home() / "Downloads")
                    if picked is None:
                        continue
                    try:
                        sz = human_bytes_to_gib(picked.stat().st_size)
                    except OSError:
                        sz = 0.0
                    chosen_iso = (picked, sz, is_windows_iso_name(picked.name))
                    break
                elif idx == manual_idx:
                    raw_dir = self.prompt_text(
                        "Ketik Folder ISO",
                        "Masukkan lokasi folder berisi file .iso:",
                        self.state.get("last_iso_dir", str(Path.home() / "Downloads")),
                    )
                    if raw_dir is None:
                        continue
                    folder = Path(raw_dir).expanduser()
                    if not folder.exists() or not folder.is_dir():
                        self.draw_header_footer("Folder Tidak Ditemukan", "Tekan tombol apa saja untuk kembali")
                        self.safe_addstr(5, 3, f"[FAIL] Folder tidak ditemukan: {folder}", curses.color_pair(4) | curses.A_BOLD)
                        self.stdscr.refresh()
                        self.stdscr.getch()
                        continue
                    self.state["last_iso_dir"] = str(folder)
                    save_state(self.state)
                    found = scan_folder_for_isos(folder, max_depth=3)
                    if not found:
                        self.draw_header_footer("Tidak Ada File ISO", "Tekan tombol apa saja untuk kembali")
                        self.safe_addstr(5, 3, f"[WARN] Tidak ditemukan file .iso di: {folder}", curses.color_pair(3) | curses.A_BOLD)
                        self.stdscr.refresh()
                        self.stdscr.getch()
                        continue
                    opts = [(f"{'[WIN] ' if iw else '[ISO] '}{p.name} ({s:.2f} GiB)", str(p)) for p, s, iw in found]
                    sel = self.prompt_choice("Pilih ISO", f"Ditemukan {len(found)} file .iso:", opts, 0)
                    if sel is None:
                        continue
                    chosen_iso = found[sel]
                    break
                else:
                    label, target_p, sz, is_win = actions[idx]
                    if target_p is not None and label.startswith("[DOWNLOADING]"):
                        self.draw_header_footer("Download Masih Berjalan", "Tekan tombol apa saja untuk kembali")
                        self.safe_addstr(5, 3, f"[WARN] {target_p.name} masih dalam proses download ({sz:.2f} GiB).", curses.color_pair(3) | curses.A_BOLD)
                        self.safe_addstr(7, 3, "Tunggu sampai selesai penuh lalu tekan 'r' untuk pindai ulang.")
                        self.stdscr.refresh()
                        self.stdscr.getch()
                        continue
                    if target_p is not None:
                        chosen_iso = (target_p, sz, is_win)
                        break

        if chosen_iso is None:
            return
        src_path, src_gib, is_win = chosen_iso
        size_bytes = src_path.stat().st_size
        if size_bytes < 100 * 1024 * 1024:
            self.draw_header_footer("ISO Belum Selesai / Kosong", "Tekan tombol apa saja untuk kembali")
            self.safe_addstr(5, 3, f"[WARN] Ukuran {src_path.name} hanya {size_bytes / (1024**2):.2f} MiB!", curses.color_pair(3) | curses.A_BOLD)
            self.safe_addstr(7, 3, "Kemungkinan download masih berlangsung (.part / .crdownload) atau file korup.")
            self.safe_addstr(8, 3, "Tunggu sampai download selesai penuh baru salin ke Ventoy.")
            self.stdscr.refresh()
            self.stdscr.getch()
            return

        if not self.info.ventoy_mounts:
            self.draw_header_footer("Ventoy Tidak Terdeteksi", "Tekan tombol apa saja untuk kembali")
            self.safe_addstr(5, 3, "[WARN] Colokkan flashdisk Ventoy terlebih dahulu lalu tekan 'r'.", curses.color_pair(3) | curses.A_BOLD)
            self.safe_addstr(7, 3, f"ISO terpilih: {src_path} ({src_gib:.2f} GiB)")
            self.stdscr.refresh()
            self.stdscr.getch()
            return

        vroot = Path(self.info.ventoy_mounts[0])
        dest_dir = vroot / "Windows" if is_win else vroot
        dest_path = dest_dir / src_path.name

        if self.info.ventoy_free_gib < src_gib + 0.1:
            self.draw_header_footer("Ruang Ventoy Tidak Cukup", "Tekan tombol apa saja untuk kembali")
            self.safe_addstr(
                5,
                3,
                f"[FAIL] Ruang kosong Ventoy ({self.info.ventoy_free_gib:.2f} GiB) < ukuran ISO ({src_gib:.2f} GiB).",
                curses.color_pair(4) | curses.A_BOLD,
            )
            self.stdscr.refresh()
            self.stdscr.getch()
            return

        mode_opts = [
            ("Salin (Copy) — Direkomendasikan", f"Salin ke {dest_path} (file asli tetap aman)"),
            ("Pindah (Move)", f"Pindah ke {dest_path} (hapus file asli setelah selesai)"),
        ]
        rm = self.prompt_choice(
            "Salin atau Pindah ISO?",
            f"Target: {dest_path} ({src_gib:.2f} GiB)",
            mode_opts,
            0,
        )
        if rm is None:
            return
        move_mode = rm == 1

        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            total_bytes = src_path.stat().st_size
            copied = 0
            chunk_size = 4 * 1024 * 1024
            h, w = self.stdscr.getmaxyx()
            bar_w = max(20, min(60, w - 12))

            with open(src_path, "rb") as fsrc, open(dest_path, "wb") as fdst:
                while True:
                    chunk = fsrc.read(chunk_size)
                    if not chunk:
                        break
                    fdst.write(chunk)
                    copied += len(chunk)
                    pct = (copied / max(1, total_bytes)) * 100.0
                    filled = int(bar_w * (copied / max(1, total_bytes)))
                    self.draw_header_footer("Menyalin ISO ke Ventoy...", "Harap tunggu — jangan cabut flashdisk!")
                    self.safe_addstr(5, 3, f"File   : {src_path.name}", curses.A_BOLD)
                    self.safe_addstr(6, 3, f"Tujuan : {dest_path}")
                    self.safe_addstr(8, 3, "[" + "█" * filled + "░" * (bar_w - filled) + f"] {pct:5.1f}%", curses.color_pair(2) | curses.A_BOLD)
                    self.safe_addstr(9, 3, f"{human_bytes_to_gib(copied):.2f} / {human_bytes_to_gib(total_bytes):.2f} GiB")
                    self.stdscr.refresh()
            if move_mode:
                src_path.unlink()
        except Exception as exc:
            self.draw_header_footer("Gagal Menyalin ISO", "Tekan tombol apa saja untuk kembali")
            self.safe_addstr(5, 3, f"[FAIL] Error: {exc}", curses.color_pair(4) | curses.A_BOLD)
            self.stdscr.refresh()
            self.stdscr.getch()
            return

        # Refresh Ventoy info & update ventoy.json if auto_install already configured
        self.info = gather_system_info()
        vj_path = vroot / "ventoy" / "ventoy.json"
        if vj_path.exists():
            vj_data = build_ventoy_config(self.info, vj_path)
            vj_path.write_text(json.dumps(vj_data, indent=2) + "\n", encoding="utf-8")

        action_word = "dipindahkan" if move_mode else "disalin"
        self.status_msg = f"ISO berhasil {action_word} ke {dest_path}"
        self.draw_header_footer("Selesai!", "Tekan tombol apa saja untuk kembali")
        self.safe_addstr(5, 3, f"✔ {src_path.name} berhasil {action_word}!", curses.color_pair(2) | curses.A_BOLD)
        self.safe_addstr(7, 3, f"Lokasi: {dest_path}")
        if is_win:
            if (vroot / "ventoy" / "autounattend.xml").exists():
                self.safe_addstr(9, 3, "✔ Plugin Auto-Install Ventoy sudah terhubung otomatis!", curses.color_pair(2))
            else:
                self.safe_addstr(9, 3, "Tips: Jalankan menu 'Auto-Install Windows' untuk membuat autounattend.xml.", curses.color_pair(3))
        self.stdscr.refresh()
        self.stdscr.getch()

    def screen_preflight(self) -> None:
        sync_note = ""
        while True:
            self.draw_header_footer("Validasi Pra-Restart", "r: Cek Ulang   f: Jalankan sync USB   Esc/q: Kembali")
            self.safe_addstr(4, 3, "Memeriksa kesiapan Ventoy, ISO Windows, XML/JSON, dan skrip...", curses.A_DIM)
            self.stdscr.refresh()
            checks = run_preflight_checks(self.info)

            self.draw_header_footer("Validasi Pra-Restart", "r: Cek Ulang   f: Jalankan sync USB   Esc/q: Kembali")
            h, w = self.stdscr.getmaxyx()
            fails = sum(1 for st, _, _ in checks if st == "FAIL")
            warns = sum(1 for st, _, _ in checks if st == "WARN")

            if fails == 0:
                verdict = "VONIS: SIAP RESTART (semua syarat wajib OK!)"
                v_col = curses.color_pair(2) | curses.A_BOLD
                if warns > 0:
                    verdict += f"  [{warns} catatan opsional]"
            else:
                verdict = f"VONIS: BELUM SIAP ({fails} cek wajib masih kurang)"
                v_col = curses.color_pair(4) | curses.A_BOLD

            self.safe_addstr(4, 3, verdict, v_col)
            y = 6
            for st, label, detail in checks:
                if y >= h - 5:
                    break
                col = {"OK": 2, "WARN": 3, "FAIL": 4, "SKIP": 1}.get(st, 1)
                self.safe_addstr(y, 3, f"[{st:^4}]", curses.color_pair(col) | curses.A_BOLD)
                self.safe_addstr(y, 11, f"{label:<23}", curses.A_BOLD)
                self.safe_addstr(y, 35, detail)
                y += 1

            if sync_note:
                self.safe_addstr(h - 4, 3, sync_note, curses.color_pair(2) | curses.A_BOLD)
            else:
                self.safe_addstr(h - 4, 3, "Tips: tekan 'f' untuk flush cache exFAT (sync) sebelum restart/cabut USB.", curses.A_DIM)
            self.stdscr.refresh()

            ch = self.stdscr.getch()
            if ch in (ord("q"), 27):
                break
            elif ch == ord("r"):
                self.info = gather_system_info()
                sync_note = ""
            elif ch == ord("f"):
                self.safe_addstr(h - 4, 3, "Menjalankan sync... harap tunggu sebentar.", curses.color_pair(3) | curses.A_BOLD)
                self.stdscr.refresh()
                rc, err = run_cmd(["sync"], timeout=60)
                if rc == 0:
                    sync_note = "✔ sync selesai! Semua data sudah tertulis aman ke flashdisk."
                    self.status_msg = "sync USB selesai."
                else:
                    sync_note = f"[WARN] sync gagal: {err}"

    def screen_export(self) -> None:
        cfg = self.state.get("setup_config", {})
        export_dir = Path(cfg.get("export_dir", DEFAULT_EXPORT_DIR)).expanduser()
        created, copied_dir = export_bundle(self.info, self.state, export_dir, copy_to_ventoy=False)
        self.status_msg = f"{len(created)} file diekspor ke {export_dir}"
        while True:
            self.draw_header_footer("Export Helper Scripts", "Tekan tombol apa saja untuk kembali")
            self.safe_addstr(4, 3, "Berhasil membuat bundle skrip aman (belum dieksekusi):", curses.color_pair(2) | curses.A_BOLD)
            for i, path in enumerate(created):
                self.safe_addstr(6 + i, 5, f"• {path}")
            self.safe_addstr(
                6 + len(created) + 2,
                3,
                "Tips: Gunakan 'Setup Wizard (Custom)' jika ingin sekaligus salin ke flashdisk Ventoy.",
                curses.A_DIM,
            )
            self.stdscr.refresh()
            self.stdscr.getch()
            break

    def _dispatch_main(self, idx: int) -> bool:
        if idx == 0:
            self.screen_one_flow_auto()
        elif idx == 1:
            self.screen_post_install()
        elif idx == 2:
            self.screen_preflight()
        elif idx == 3:
            self.screen_advanced()
        elif idx == 4:
            self.info = gather_system_info()
            self.status_msg = "Data laptop & flashdisk diperbarui."
        elif idx == 5:
            return False
        return True

    def run(self) -> None:
        while True:
            self.draw_main()
            ch = self.stdscr.getch()
            if ch in (ord("q"), 27):
                break
            elif ch in (curses.KEY_UP, ord("k")):
                self.selected = (self.selected - 1) % len(self.menu_items)
            elif ch in (curses.KEY_DOWN, ord("j")):
                self.selected = (self.selected + 1) % len(self.menu_items)
            elif ch == ord("r"):
                self.info = gather_system_info()
                self.status_msg = "Data laptop & flashdisk diperbarui."
            elif ord("1") <= ch <= ord(str(len(self.menu_items))):
                self.selected = ch - ord("1")
                if not self._dispatch_main(self.selected):
                    break
            elif ch in (10, 13):
                if not self._dispatch_main(self.selected):
                    break


def main() -> None:
    curses.wrapper(lambda stdscr: DualBootTUI(stdscr).run())


if __name__ == "__main__":
    main()
