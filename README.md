# Argon POD LCARS 3.0 · NCC-1018

A TNG-inspired touchscreen for a Raspberry Pi Zero 2 W running Pi-hole. Watch DNS traffic, pause blocking for five minutes or see when the International Space Station will pass overhead. The dashboard starts at boot and writes directly to the 320 × 240 SPI framebuffer.

**Hardware** — Raspberry Pi Zero 2 W and the 2.8-inch Argon POD display with ADS7846 resistive touch.

**Software** — Raspberry Pi OS Trixie and a Pi-hole v6 instance on this Pi or another machine.

[Install or upgrade](#install-or-upgrade) · [What changed in 3.0](RELEASE.md) · [Compare 2.9 and 3.0](docs/operations.png) · [Touchscreen fix](#touchscreen-fix) · [Recovery](#recovery)

![Operations, Astrometrics, Engineering, Tactical, Comms, Ship’s Log, Settings and both alerts](docs/screens.png)

*Offline renders with sample data. The replicator's request for Earl Grey is fictional.*

## Using the display

| Tab | What you can do |
| --- | --- |
| **01 OPS** | Check CPU load, memory, storage, temperature, process count and network throughput. |
| **02 ENG** | See Pi-hole totals, blocked queries, clients and a 24-hour traffic graph. |
| **03 TAC** | Inspect upstream DNS and top domains. Tap the yellow control to pause blocking for five minutes. |
| **04 COM** | Watch recent queries and their clients, color-coded by outcome. |
| **05 AST** | Check weather, sunrise and sunset, the moon phase and the next ISS pass. |
| **06 LOG** | See uptime, stardate and Pi-hole versions. Open Settings to adjust sleep, wake, brightness, cycle time and clock format. |

Tap a tab to switch pages. The four buttons go back, dim, brighten and go forward, in that order. Settings save immediately. During quiet hours, a tap wakes the display briefly. Dimming and blanking are done in software.

**Yellow Alert** means Pi-hole reports that blocking is off. Tap **Resume Blocking** to turn it back on. **Red Alert** means the configured Pi-hole has stopped responding. Tap to silence an alert for 30 seconds.

## Install or upgrade

**If 3.0 already works, no reinstall is needed.** The complete installer includes the POD display configuration. Back up your card and any custom code first. Additional changes to the app will stay in the backup and must be reapplied manually.

| What is on the Zero now? | Use this mode |
|---|---|
| Raspberry Pi OS Trixie, no LCARS | `fresh` |
| Working LCARS 2.9 | `upgrade` |
| Existing LCARS 3.0 that needs repair | `repair` |
| You just want a health check | `verify` |
| You need to reverse the last installation made by this package | `undo` |

### 1. Prepare the Zero

For a new card, install Raspberry Pi OS Trixie, preferably the 64-bit edition. Enable SSH, create your user and configure networking and the time zone. Boot the Zero with the POD attached. A blank POD at this stage is expected. Make sure SSH works before changing display settings. Use a separate card to keep the working one intact.

The installer needs the operating system, systemd, Python 3, a mounted boot firmware partition and the kernel modules for the display and touch controller. It uses APT for missing Python packages, so allow internet access on first installation. The display overlay is bundled and needs no download. Leave the Argon setup script out of this procedure.

For the DNS displays, use an existing Pi-hole v6 on this Pi or elsewhere on your network. Have its address and password ready. Pi-hole installation, DNS configuration, its database and network credentials are separate. This installer never installs, replaces or reconfigures Pi-hole. If Pi-hole runs on this Zero, arrange any reboot for a time when a brief DNS interruption is acceptable.

### 2. Get a clean copy

On the Zero, open a terminal or an SSH session. Clone into a new directory outside `/opt/argon-lcars`. Install Git first if your OS image does not include it.

```bash
cd ~
git clone https://github.com/g8keeper22/argon-pod-lcars.git argon-pod-lcars-3.0
cd ~/argon-pod-lcars-3.0
sha256sum --check --quiet MANIFEST.sha256
```

You can also extract the [release ZIP](https://github.com/g8keeper22/argon-pod-lcars/releases) to a new directory and open the folder containing `install.sh`. Use that folder in place of `~/argon-pod-lcars-3.0` throughout. If a checksum fails, stop and start from an unmodified copy.

### 3. Choose one route

**Fresh card.** Check compatibility first. The preview reports any missing dependencies. It skips the offscreen rendering test until dependencies are available.

```bash
sudo bash install.sh fresh --check
```

After **Compatibility checks passed**, install.

```bash
sudo bash install.sh fresh
```

Follow the prompts. Press Enter to use a displayed default. The default host is 127.0.0.1 for a local Pi-hole. Remote connections default to HTTPS with certificate verification. Use the configured Pi-hole web port. Password input stays hidden while you type. Save it locally by pressing Enter. Avoid sharing config.py.

Coordinates are optional. Press Enter at latitude to skip weather and ISS lookups. If you enter them, use a negative longitude for locations west of Greenwich. Coordinates are sent to Open-Meteo and the g7vrd satellite pass service for those features. The wizard then asks for the local weather time zone and Fahrenheit or Celsius. You can edit /opt/argon-lcars/config.py later with sudo nano and restart the display with sudo systemctl restart argon-lcars.

**Existing 2.9.** Leave the display service running. Run the preview first. If it passes, run the upgrade separately. Avoid touching Settings during the upgrade.

```bash
sudo bash install.sh upgrade --check
```

After a successful preview, run the installer.

```bash
sudo bash install.sh upgrade
```

The wizard is skipped. Your 2.9 config is migrated by changing the APP_VERSION value to 3.0. Saved Settings stay intact. App source customizations are retained in the backup.

**Existing 3.0.** Run only the first command to inspect the installed files and display settings. Use the second command if you want to replace the application files and service with this package.

```bash
sudo bash install.sh repair --check
```

To apply the repair after reviewing the preview, run the following command.

```bash
sudo bash install.sh repair
```

Repair keeps the current config.py and saved Settings. A missing config can be regenerated when VERSION confirms 3.0. Invalid preferences or unrecognized hardware stop installation for review. The installer leaves an already correct overlay unchanged.

### 4. Start and verify

**If the output says STOP, leave the Pi powered on.** Save the message and review the problem. A failed setup does not call reboot.

**If it says READY TO REBOOT**, the firmware changed. LCARS is enabled and will start on the next boot. Reboot only when ready.

```bash
sudo reboot
```

SSH disconnects during reboot. Wait for the Zero to return and reconnect with your usual SSH command.

**If the installer reported a stable service**, skip the reboot. Either way, verify on the Zero once the service starts.

```bash
cd ~/argon-pod-lcars-3.0
sudo bash install.sh verify
```

Look for **VERIFIED**. This checks the actual 320 × 240 SPI device, live GPIO and pressure range, the enabled systemd unit and its first completed frame. It does not send Pi-hole commands. During quiet hours, tap once to wake. Try one tap each on OPS, ENG and LOG. Check that ENG displays your query count. If you see a Red Alert, check the configured Pi-hole address, web port, TLS setting and password.

## Touchscreen fix

On the test POD, Linux saw just 3 of 23 taps in two navigation checks. Swapping the entire display module had produced the same behavior. GPIO 17 goes low when the panel is pressed. The old configuration treated that signal as active-high.

| Two seconds at idle | [Before](touch/before.txt) | [After](touch/after.txt) |
| --- | ---: | ---: |
| Pen flag | 0 | 1 |
| Touch interrupts | 885 | 0 |
| Touch SPI messages | 159 | 0 |

The falling-edge interrupt, 1500 pressure ceiling and 60-ohm plate stayed the same during this comparison. These are event counts from one device, not CPU or memory benchmarks. The installer checks the hardware profile before correcting recognized overlays. No manual binary edit is required.

### Hardware profile

| Setting | NCC-1018 |
|---|---|
| Screen | 320 × 240, 16-bit RGB565, 640 bytes per row |
| Display | SPI0 chip select 0, reset GPIO27, D/C GPIO22 |
| Display file | overlay/NCC-1018.dtbo installed as /boot/firmware/overlays/tft9341.dtbo |
| Boot parameters | dtparam=spi=on and dtoverlay=tft9341:rotate=270,swapxy=1 |
| LCARS rotation | 0 degrees |
| Touch controller | ADS7846 on SPI0 chip select 1 |
| Pen | GPIO17 active-low, flag 1, falling-edge interrupt |
| Pressure range | 0–1500 |
| X plate | 60 ohms |
| Application calibration | 115–3700 and 3865–155, axes swapped |
| Buttons | BCM 16 previous, 20 dim, 21 brighten, 26 next |

The boot file name is tft9341. The actual display node in this POD overlay declares ilitek,ili9340. The installer checks the kernel for fb_ili9340 and ads7846 and refuses unknown panels or conflicting boot settings. It keeps existing boot configuration lines and appends the missing display settings in an [all] section. Existing compatible overlays retain unrelated bytes. GPIO flags 0 or 1 and pressure ceilings 255 or 1500 are recognized. Neither a display-only firmware change nor a manual touch adjustment is needed on a correctly configured panel.

The application selects the SPI framebuffer verified at startup, even if HDMI occupies fb0. The service checks the panel for up to 25 seconds before launch. If the screen stays blank after boot, use the status commands below. A kernel without the required modules needs a compatible Raspberry Pi OS kernel.

## Recovery

The standard app folder is /opt/argon-lcars. The installer keeps one root-only backup directory per operation under /opt/.argon-lcars-backups/. It saves the previous systemd unit, firmware configuration and overlay when present. It preserves the previous application folder during upgrades and repairs. The installer stops and disables the Argon button menu daemon if active or enabled. It records that state for recovery. Keep the printed backup path. APT-installed dependencies remain installed after undo.

For startup problems, inspect these on the Zero over SSH. Keep private details out of shared logs.

```bash
sudo systemctl status argon-lcars --no-pager
sudo journalctl -u argon-lcars -b -n 35 --no-pager
```

To reverse the last completed full-package installation, run this command from your source directory.

```bash
cd ~/argon-pod-lcars-3.0
sudo bash install.sh undo
```

Undo uses the matching deployment record. On a fresh installation it removes the new app from service and retains it in the backup folder. On an upgrade or repair it restores the prior application and settings. If a boot file has changed independently, undo refuses to overwrite it. Reboot only when restoration succeeds and the tool asks for it. This tool cannot roll back installations performed by an older installer.

## Optional tests

The following are separate tests. Run the one you need from the extracted folder. The two-hold signal check takes about 15 seconds. The navigation check asks for individual taps. The guided diagnostic measures three minutes of activity before the guided prompts. The overnight test records eight hours by default.

```bash
sudo /usr/bin/python3 -I -B touch/lcars-touch-signal.py
sudo /usr/bin/python3 -I -B touch/lcars-touch-check.py
/usr/bin/python3 -B lcars-diagnostics.py --guided
/usr/bin/python3 -B lcars-diagnostics.py --overnight
```

Run the two main diagnostic commands as your normal user. The touch tools require access to the input device. Private settings or process counters may be unavailable with that account. The touch folder also includes the original before and after readings and the standalone polarity utility for reference. The installer already handles both touchscreen corrections. The standalone utility's undo applies only to its own backup.

## Scope of verification

The bundled 2,305-byte overlay came directly from the working Zero. After repair, the original Pi reported no idle touch traffic during the two-second rest, one press and one release for each hold, and contact times of 1,692 and 2,676 ms. The owner confirmed reliable single taps. The new installer was exercised with temporary files and simulated hardware, package installation and service operations. A physical first boot from a newly imaged card remains to be verified.

## Credits and licensing

This is an unofficial fan project. It is independent of Paramount, CBS, Argon Forty, Pi-hole and Raspberry Pi. The interface is drawn in Pygame.

The project's own code is released under the [MIT license](LICENSE). The bundled typefaces have their own notices for [Barlow Condensed](fonts/OFL-BarlowCondensed.txt) and [Bebas Neue](fonts/OFL-BebasNeue.txt). The POD device tree file in `overlay/` is a corrected hardware configuration from the working unit, based on the Argon POD display setup. No separate MIT license is asserted for that file.
