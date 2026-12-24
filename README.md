# DualBoot Setup TUI

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue?logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/Dependencies-Zero%20(stdlib%20curses)-brightgreen)](#syarat)
[![Platform](https://img.shields.io/badge/Platform-Linux%20%2B%20Ventoy-orange?logo=linux&logoColor=white)](#alur-kerja)
[![Mode](https://img.shields.io/badge/Safety-Safe%20by%20Default-success)](#pengaman-bawaan)

Aplikasi terminal (**TUI**) ringan tanpa dependency tambahan untuk membantu menyiapkan **dual boot Linux + Windows 10/11** secara aman dengan flashdisk **Ventoy**.

Dirancang supaya pemula tidak bingung: bahasa sederhana, deteksi otomatis, tidak langsung mengubah partisi atau menu boot tanpa konfirmasi, serta otomatis membuat file panduan copy-paste **`00_PANDUAN_LIVEBOOT.txt`** yang langsung muncul paling atas di flashdisk Ventoy.

---

## Fitur Utama

- **Atur Dual Boot (Wizard)** — Panduan tanya-jawab 6 langkah: pilih versi Windows, bagi ruang SSD (preset atau angka sendiri), pilih OS utama, samakan jam Windows & Linux, siapkan skrip pembersih menu boot lama, dan salin otomatis ke flashdisk Ventoy.
- **Otomatisasi Install Windows (`autounattend.xml` + `ventoy.json`)** — Input custom **nama akun**, **nama laptop/PC**, **password (opsional)**, dan **zona waktu** (`WIB` / `WITA` / `WIT`). Otomatis melewati layar region, Wi-Fi wajib, & login akun Microsoft, serta mematikan **Fast Startup**. *Tanpa tag `DiskConfiguration` sehingga partisi Linux tidak pernah terhapus otomatis.*
- **Salin ISO Windows ke Ventoy** — Otomatis memindai `~/Downloads`, `~/Desktop`, `~/Documents`, dan drive lain (plus **penjelajah folder visual tanpa mengetik**!), mendeteksi download `.iso.part` yang masih berjalan, menolak file kosong (`< 100 MiB`), cek ruang kosong Ventoy, lalu salin/pindah ke `<Ventoy>/Windows/` lengkap dengan progress bar.
- **Cek Siap Restart (Pre-Flight)** — Validasi menyeluruh sebelum restart: cek flashdisk Ventoy, ISO Linux Live, struktur ISO Windows via `bsdtar` (`bootx64.efi` & `install.wim`/`install.esd`), validitas JSON/XML, sintaks `bash -n` & kecocokan UUID pada skrip resize, ruang `efivarfs`, plus tombol **`f`** untuk menjalankan `sync`.
- **Cek Spesifikasi Laptop** — Memeriksa mode boot UEFI, TPM 2.0, Secure Boot, NVMe, ukuran EFI/root, bootloader aktif, sisa `efivarfs`, dan kartu Wi-Fi.
- **Atur Pembagian Ruang SSD** — Visualisasi bar SSD interaktif (`←`/`→` atau `Shift+←/→`) dengan batas aman otomatis.
- **Bersihkan Menu Boot Lama** — Menampilkan daftar `efibootmgr`, menandai sisa entri lama/duplikat (`VenHw`), melindungi entry boot aktif (`BootCurrent`), lalu membuat skrip `clean_efi_entries.sh`.
- **Panduan Live USB Otomatis (`00_PANDUAN_LIVEBOOT.txt`)** — Disalin ke root Ventoy **dan** `Ventoy/dualboot-setup/` berisi perintah copy-paste siap jalan saat masuk Live USB.

---

## Pengaman Bawaan

1. **Tidak mengecilkan partisi aktif:** Skrip `resize_from_liveusb.sh` otomatis **menolak berjalan** jika partisi `/` masih ter-mount.
2. **Resolusi pakai UUID & buffer aman 1 GiB:** Mencari partisi target lewat `blkid -U`, memastikan bertipe `ext4`, melakukan `resize2fs` ke ukuran `(target - 1)G`, menjalankan `parted resizepart` secara interaktif, lalu `resize2fs` penuh agar filesystem pas mengikuti batas partisi tanpa risiko terpotong.
3. **Rule Ventoy terisolasi:** `ventoy.json` hanya menargetkan folder `/Windows` (atau ISO Windows), sehingga ISO Linux di root Ventoy tetap tidak terganggu.
4. **Menu boot aktif dilindungi:** `clean_efi_entries.sh` tidak pernah memasukkan `BootCurrent` dan meminta ketik `HAPUS` sebelum menjalankan `efibootmgr`.
5. **Tanpa data pribadi di repo:** Folder `generated/` sudah dimasukkan ke `.gitignore` agar UUID disk dan file pribadi tidak ikut ter-upload ke GitHub.

---

## Syarat

- Linux dengan **Python 3.10+** (hanya menggunakan standard library `curses`, `json`, `xml.etree.ElementTree`, dll. — tanpa `pip install`)
- Flashdisk **Ventoy** yang sudah berisi minimal 1 ISO Linux Live (CachyOS / Arch / Fedora / GParted)
- Tool sistem standar: `lsblk`, `efibootmgr`, `bsdtar`, `parted`, `e2fsck`, `resize2fs`, `findmnt` *(biasanya sudah tersedia di distro modern & Live USB)*

---

## Cara Pakai

```bash
git clone https://github.com/kaarlyz/WINUX-DULBOOT.git
cd WINUX-DULBOOT
python3 dualboot_tui.py
```

### Navigasi Keyboard
| Tombol | Fungsi |
| :--- | :--- |
| `↑` / `↓` atau `j` / `k` | Pindah pilihan menu |
| `Enter` / `Space` | Buka menu atau tandai item |
| `←` / `→` atau `h` / `l` | Ubah ukuran partisi (`±10 GiB`; `Shift+←/→` untuk `±1 GiB`) |
| `f` *(di Cek Siap Restart)* | Jalankan `sync` agar data benar-benar tertulis ke flashdisk |
| `r` | Pindai ulang data laptop & flashdisk |
| `Esc` / `q` | Kembali atau keluar |

---

## Alur Kerja Singkat

```mermaid
flowchart LR
    A["1. Atur Dual Boot (Wizard)"] --> B["2. Otomatisasi Install Windows"]
    B --> C["3. Salin ISO Windows ke Ventoy"]
    C --> D["4. Cek Siap Restart + sync (f)"]
    D --> E["5. Boot Live USB & Jalankan resize_from_liveusb.sh"]
    E --> F["6. Boot Ventoy → Install Windows di Unallocated Space"]
    F --> G["7. Kembalikan Urutan Boot Linux di BIOS"]
```

---

## Struktur Output di Flashdisk Ventoy

```text
Ventoy/
├── 00_PANDUAN_LIVEBOOT.txt      # Panduan copy-paste (muncul paling atas)
├── dualboot-setup/
│   ├── 00_PANDUAN_LIVEBOOT.txt
│   ├── CHECKLIST.md
│   ├── SETUP_SUMMARY.md
│   ├── clean_efi_entries.sh
│   ├── fix_rtc_linux.sh
│   ├── resize_from_liveusb.sh
│   └── windows_utc_fix.reg      # (jika memilih mode UTC)
├── ventoy/
│   ├── autounattend.xml         # (dari menu Otomatisasi Install Windows)
│   └── ventoy.json
└── Windows/
    └── Win11_xxx.iso            # (dari menu Salin ISO Windows)
```

---

## Catatan Penting

- **Selalu backup data penting** sebelum mengubah ukuran partisi SSD.
- Saat instalasi Windows, **pilih ruang `Unallocated Space`** dan jangan menghapus/memformat partisi Linux maupun partisi EFI.
- Jika kartu Wi-Fi tidak langsung terdeteksi selama setup Windows, gunakan **USB tethering HP** atau **kabel LAN**.
- Jika menggunakan `password` pada `autounattend.xml`, perlu diketahui bahwa format XML Windows menyimpannya sebagai teks biasa di flashdisk — paling aman biarkan kosong lalu atur PIN/password setelah masuk desktop Windows.
- Tool ini berfokus pada sistem **UEFI + GPT** dengan partisi root Linux **`ext4`** tanpa LUKS/LVM.

---

## Kontribusi & Lisensi

Silakan fork, sesuaikan, atau kirim Pull Request. Gunakan sesuai kebutuhan dan tanggung jawab masing-masing (*use at your own risk*, selalu backup data sebelum memodifikasi partisi).
