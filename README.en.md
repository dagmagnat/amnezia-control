[Русский](README.md) · [**English**](README.en.md)

<p align="center"><img src="assets/amnezia-control-banner.png" alt="Amnezia Control" width="1000"></p>

# Amnezia Control

A self-hosted **WireGuard and AmneziaWG control panel** for your VPS: profiles, clients, expiration, quotas, traffic, QR codes, backups and migration. The installer and UI support Russian and English. WARP is optional.

## Installation

Ubuntu 22.04/24.04/26.04 or Debian 12/13, root, TUN and public IP. Allow required UDP ports in the hosting firewall. Review the script before running it.

Run the commands below from a root shell on the server. If you signed in as a regular user, open a root shell with `sudo -i` or `su -` first.
If a minimal Debian installation lacks `curl`, run `apt-get update && apt-get install -y curl ca-certificates`.

```bash
curl -fsSL https://raw.githubusercontent.com/dagmagnat/amnezia-control/main/scripts/install.sh -o /tmp/ac-install.sh
bash /tmp/ac-install.sh
```

The installer asks for language, credentials, port and panel address. Initial installation fetches main; updates to an existing panel use stable releases.

## Beta installation

AS Beta adds selective WireGuard and AmneziaWG profiles. The installer supports fresh setups and prompts before upgrading an existing stable panel. It backs up and preserves the existing clients and settings.

```bash
curl -fsSL https://raw.githubusercontent.com/dagmagnat/amnezia-control/beta/scripts/install-beta.sh -o /tmp/ac-install-beta.sh
bash /tmp/ac-install-beta.sh
```

[Testing instructions](https://github.com/dagmagnat/amnezia-control/blob/beta/docs/AS-BETA.md) · [AZ setup on OpenWrt (Russian)](https://github.com/dagmagnat/amnezia-control/blob/beta/docs/OPENWRT-AZ.md).

## Updates

To migrate an older updater, download the current bootstrap once:

```bash
curl -fsSL https://raw.githubusercontent.com/dagmagnat/amnezia-control/main/scripts/update.sh -o /tmp/ac-update.sh
bash /tmp/ac-update.sh
```

Subsequent updates:

```bash
bash /opt/amnezia-control/scripts/update.sh
# Specific published release
bash /opt/amnezia-control/scripts/update.sh --version v0.7.3
```

The updater fetches the latest stable release and verifies SHA-256 **before stopping the panel**. Download/checksum errors cancel the update. It then backs up source and state; update failures trigger an attempted rollback. A checksum from the same release is not an independent signature. `--source FOLDER` remains available for reviewed local builds.

## Useful commands

```bash
bash /opt/amnezia-control/scripts/status.sh
systemctl status amnezia-control
journalctl -u amnezia-control -n 80 --no-pager
bash /opt/amnezia-control/scripts/reset-password.sh
bash /opt/amnezia-control/scripts/backup.sh
```

## Operation and migration

The panel manages local VPN interfaces. The shared Endpoint is the entry address, not the internet exit. Client DNS is configured separately; re-import configurations after changing it. WARP changes the exit for selected VPN profiles, not reachability of the VPS itself.

Use Settings → Backups to download a portable backup and restore it into an empty new installation. Backups contain private keys. Certificates and WARP registration must be set up separately on the new host. Explicit old IP Endpoints need updating.

## Removal

```bash
bash /opt/amnezia-control/scripts/uninstall.sh
```

Keep an off-server backup before removal.

[Detailed guide (Russian)](GUIDE.ru.md) · [Historical notes (Russian)](RELEASE-HISTORY.ru.md) · [Releases](https://github.com/dagmagnat/amnezia-control/releases) · [WARP guide (Russian)](docs/WARP-RU.md)
