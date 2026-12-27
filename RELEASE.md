## LCARS 3.0 · NCC-1018

A redesigned Pi-hole dashboard for the Raspberry Pi Zero 2 W and the 2.8-inch Argon POD. Built for Raspberry Pi OS Trixie and Pi-hole v6.

- All six pages, Settings and both alerts use the new TNG-inspired layout. Page titles and the clock sit in the header, with numbered tabs and segmented gauges.
- The installer corrects the ADS7846 pen signal on supported panels. GPIO 17 is active-low with a falling-edge interrupt, a pressure ceiling of 1500 and a 60-ohm plate.
- The display uses the verified SPI framebuffer, reuses drawing buffers and skips redundant screen writes. No desktop or display server is required.
- Fresh installs have a setup wizard. The 2.9 upgrade keeps the installed configuration and saved preferences. Repair, verification, rollback and touch diagnostics are included.

### Get started

Extract the release ZIP into a new directory on the Zero and open that directory in a terminal. Read the included README before making any changes. Back up your card first.

| Current setup | Preview command |
| --- | --- |
| Fresh Raspberry Pi OS Trixie | `sudo bash install.sh fresh --check` |
| Running LCARS 2.9 | `sudo bash install.sh upgrade --check` |
| Working LCARS 3.0 | No reinstall needed |

The installer does not install Pi-hole. A reboot can interrupt DNS on a Pi that also serves Pi-hole. The display upgrade and the touch correction have been used on real hardware. The complete fresh installation has been tested in simulation and still needs a first boot on a newly imaged card.
