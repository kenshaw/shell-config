# Booster / Secure Boot / TPM Recovery Notes

Setup this covers: systemd-boot -> signed booster UKI (`/boot/EFI/Linux/booster-<pkgbase>.efi`,
cmdline embedded) -> LUKS2 root unlocked by a `systemd-tpm2` token sealed to PCR 7, with
passphrase + recovery key as fallbacks. Secure Boot uses my own keys (sbctl) + Microsoft certs.

Pieces:

| What | Where |
|---|---|
| booster config | `/etc/booster.yaml` (`vconsole: true` -> KEYMAP from `/etc/vconsole.conf`) |
| embedded cmdline | `/etc/kernel/cmdline` |
| build + sign UKIs | `/usr/local/bin/booster-uki` (booster build -> ukify -> `sbctl sign -s`) |
| pacman hook | `/etc/pacman.d/hooks/95-booster-uki.hook` (stock `90-booster-install.hook` masked -> /dev/null) |
| sbctl keys (PRIVATE) | `/var/lib/sbctl/keys` - back up off-machine, encrypted |
| public certs | `/boot/secureboot-keys/{cer,esl,auth}`, `/boot/loader/keys/sbctl/*.auth` |
| per-host scripts/logs | `~/src/secureboot/` |

## Quick reference

```sh
# rebuild booster image + UKI after editing booster.yaml / kernel cmdline
sudo booster-uki

# what's in the image
sudo booster ls /boot/booster-linux-lts.img
sudo booster ls /boot/booster-linux-lts.img | grep -Ei 'keymap|tpm|fido'

# boot something once (next boot only)
sudo bootctl set-oneshot booster-linux-lts.efi
bootctl list

# state
bootctl status | grep -E 'Secure Boot|Current Entry'
sudo sbctl status
sudo sbctl verify                        # what's signed on the ESP
sudo systemd-cryptenroll /dev/nvme0n1p2  # keyslots: password / recovery / tpm2
```

## The prompt

- Booster asks for the passphrase when no token unlocks the disk. With a tpm2 token it waits
  up to `token-timeout` (default 30s) before also prompting - the prompt usually shows at once anyway.
- The keymap is whatever `/etc/vconsole.conf` says **at build time** (`vconsole: true`). Changing
  KEYMAP needs `sudo booster-uki`.
- The **recovery key** is typed at the same prompt as a passphrase (`xxxxxxxx-xxxxxxxx-...`).
  Its characters are modhex (`cbdefghijklnrtuv`): QWERTY/AZERTY-safe but **not Dvorak-safe**.
  In booster (Dvorak loaded) type the letters as printed. On a live USB / other initramfs with a US
  keymap, run `loadkeys dvorak` first, or type the QWERTY positions.

## Unlock fails / passphrase prompt instead of TPM unlock

TPM unlock stops working (prompt appears) whenever PCR 7 or the TPM itself changes:

- BIOS update, BIOS settings touching Secure Boot, key enroll/change, dbx update (`fwupd`)
- **fTPM (AMD/Intel PTT)**: CMOS clear, AGESA/BIOS update, or answering the "fTPM NV corrupted,
  reset?" prompt wipes the fTPM - the sealed key is gone even if PCR 7 is unchanged
- Secure Boot turned off (PCR 7 differs) - this is intended

Fix: type the passphrase (or recovery key), then re-seal:

```sh
# only when SecureBoot=1 and SetupMode=0 - never seal while Secure Boot is off
sudo systemd-cryptenroll /dev/nvme0n1p2 --tpm2-device=auto --tpm2-pcrs=7 --wipe-slot=tpm2
```

(Or rerun the host's tpm script in `~/src/secureboot/`, which checks those two efivars.)

Check what PCR 7 is now: `sudo systemd-analyze pcrs 7`.

## Booster UKI won't boot

1. In the systemd-boot menu (press a key during the timeout) pick the fallback entry if one exists
   (e.g. mkinitcpio `arch.conf` while it is still kept). Under enforced Secure Boot an unsigned
   fallback won't load - see "Secure Boot refuses to boot" below.
2. Debug output: the cmdline is embedded. With Secure Boot **on**, systemd-stub ignores any cmdline
   from the loader; with Secure Boot **off**, loader-supplied options replace the embedded ones
   (needs `editor yes` in `loader.conf`, which the secure setup turns off). Easiest is a one-off
   debug UKI:

   ```sh
   sed 's/$/ booster.log=debug,console/' /etc/kernel/cmdline > /tmp/cmdline.debug
   sudo ukify build --linux=/usr/lib/modules/$(uname -r)/vmlinuz \
     --initrd=/boot/amd-ucode.img --initrd=/boot/booster-linux-lts.img \
     --cmdline=@/tmp/cmdline.debug --os-release=@/etc/os-release --uname=$(uname -r) \
     --output=/boot/EFI/Linux/booster-debug.efi
   sudo sbctl sign /boot/EFI/Linux/booster-debug.efi     # no -s: don't keep it in sbctl's db
   sudo bootctl set-oneshot booster-debug.efi
   # afterwards: sudo rm /boot/EFI/Linux/booster-debug.efi
   ```
   Booster's debug log also lands in `journalctl -b` (kmsg) when the boot gets far enough.
3. Missing module (keyboard, NVMe, TPM...): add it to `modules_force_load:` in `/etc/booster.yaml`,
   `sudo booster-uki`. `universal: true` is the sledgehammer (much bigger image).

## Rescue from a live USB

Secure Boot with my keys + Microsoft: the Arch ISO is not signed, so either disable Secure Boot
in the BIOS for the rescue (TPM then won't unseal - type the passphrase, that's expected), or
use a shim-signed distro ISO (Fedora/Ubuntu). Re-enabling Secure Boot afterwards restores the
original PCR 7, so the TPM token works again without re-sealing.

```sh
loadkeys dvorak
cryptsetup open /dev/nvme0n1p2 root          # passphrase or recovery key
mount -o subvol=@ /dev/mapper/root /mnt
mount /dev/nvme0n1p1 /mnt/boot               # ESP (arch-chroot does not read fstab)
arch-chroot /mnt
booster-uki                                  # rebuild + sign UKI
sbctl sign-all                               # re-sign everything in sbctl's db (systemd-boot)
sbctl verify
exit; umount -R /mnt; cryptsetup close root
```

Broken update (kernel/booster half-installed): same chroot, `pacman -Syu` to finish, then `booster-uki`.

## Secure Boot refuses to boot ("Security Violation" / straight back to BIOS)

Something on the boot path is unsigned or signed with the wrong key.

- Boot the BIOS (`Del` on MSI), set Secure Boot **Disabled**, boot, then:
  `sudo sbctl verify`, `sudo sbctl sign-all`, `sudo booster-uki`, `sudo bootctl update` (re-copies
  the signed `systemd-bootx64.efi.signed`). Re-enable Secure Boot.
- No video at all after enrolling keys: the GPU option ROM is Microsoft-signed and Microsoft certs
  were not enrolled. Clear CMOS (restores factory keys) or use the iGPU output, then re-enroll with
  `sbctl enroll-keys --microsoft`.
- Lost `/var/lib/sbctl/keys`: nothing new can be signed. BIOS -> Key Management -> reset to Setup
  Mode, `sbctl create-keys`, re-sign, `sbctl enroll-keys --microsoft`, re-seal the TPM.
- Give up on custom keys: BIOS -> Key Management -> Restore Factory Keys (and turn Secure Boot off
  if unsigned Linux bits must boot).

## Rules (why it's set up this way)

- **Never sign a bare kernel** (`vmlinuz-*`) or any rescue/live image. A signed kernel + attacker
  initrd/cmdline boots under Secure Boot, PCR 7 looks identical, the TPM unseals the disk.
  - sbctl's mkinitcpio post hook (`/usr/lib/initcpio/post/sbctl`) signs the bare kernel on every
    rebuild once keys exist -> either remove mkinitcpio or block it in `/etc/pacman.conf`:
    `NoExtract = usr/lib/initcpio/post/sbctl usr/lib/kernel/install.d/91-sbctl.install`
  - Check: `sudo sbctl list-files` must not list any `vmlinuz`.
- **Never use booster's `regenerate_uki`**: it embeds no cmdline -> `init=/bin/sh` after TPM unlock.
- `editor no` in `/boot/loader/loader.conf`.
- Microsoft certs in db don't weaken PCR 7 sealing: booting a Microsoft-signed shim records the
  Microsoft CA in PCR 7, which differs from my own db cert -> no unseal.
- Before deleting / wiping any keyslot: `sudo cryptsetup luksHeaderBackup /dev/nvme0n1p2
  --header-backup-file luks-header.img` (store off-machine; it contains keyslots).
- The recovery key lives off-machine (password manager / paper). Never in a log file.
