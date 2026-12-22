#!/usr/bin/env bash
# Installs or upgrades Selfhosted VMware Backup on an Ubuntu 24.04 VM. Safe to run again.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."

say() { printf '\n== %s\n' "$*"; }
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run this with sudo"
# shellcheck disable=SC1091
. /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]] || echo "Warning: only Ubuntu 24.04 is tested. This is $PRETTY_NAME."
[[ "$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null)" == VMware* ]] || die "this must be a VM in the vCenter it protects"

say "Checking the VM's settings"
grep -qs '^vmw_pvscsi' /proc/modules || [[ -d /sys/bus/pci/drivers/vmw_pvscsi ]] || die "add a VMware Paravirtual SCSI controller to this VM"
root_disk=$(lsblk -nso NAME,TYPE "$(findmnt -no SOURCE /)" | awk '$2=="disk"{gsub(/[^a-z0-9]/,"",$1); print $1; exit}')
grep -qsi '^naa\.6000c29' "/sys/block/$root_disk/device/wwid" ||
  die "set disk.EnableUUID to TRUE in this VM's advanced settings (deploy/create-vcenter-role.ps1 can do it), then power-cycle it"

say "Installing packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -yq --no-install-recommends open-vm-tools python3-venv python3-guestfs libguestfs-tools \
  qemu-system-x86 qemu-utils linux-image-virtual ntfs-3g xfsprogs btrfs-progs nfs-common \
  rsync openssh-client

say "Keeping this server from touching attached disks"
# Without these, Linux may start LVM, RAID or multipath on another VM's disk the moment it appears.
if ! grep -qs '^global/event_activation=0' /etc/lvm/lvm.conf; then
  echo 'global/event_activation=0' >>/etc/lvm/lvm.conf
fi
install -d -m 755 /etc/multipath/conf.d
cat >/etc/multipath/conf.d/vmbackup.conf <<'CONF'
blacklist {
    device {
        vendor "VMware"
        product ".*"
    }
}
CONF
systemctl reload multipathd 2>/dev/null || true
if [[ -f /etc/mdadm/mdadm.conf ]] && ! grep -q '^md' /proc/mdstat 2>/dev/null; then
  grep -q '^AUTO -all' /etc/mdadm/mdadm.conf || echo 'AUTO -all' >>/etc/mdadm/mdadm.conf
fi

say "Installing the server"
id vmbackup &>/dev/null || useradd --system --home-dir /var/lib/vmbackup --shell /usr/sbin/nologin vmbackup
getent group kvm >/dev/null || groupadd --system kvm
install -d -m 755 /opt/vmbackup
systemctl stop vmbackup 2>/dev/null || true
/usr/bin/python3 -m venv --clear /opt/vmbackup/venv
/opt/vmbackup/venv/bin/pip install -q --require-hashes --only-binary :all: -r requirements.lock
/opt/vmbackup/venv/bin/pip install -q --no-deps .

say "Building the isolated file browser (a few minutes)"
rm -rf /opt/vmbackup/appliance.new
install -d -m 755 /opt/vmbackup/appliance.new
libguestfs-make-fixed-appliance /opt/vmbackup/appliance.new
chmod -R a+rX /opt/vmbackup/appliance.new
rm -rf /opt/vmbackup/appliance
mv /opt/vmbackup/appliance.new /opt/vmbackup/appliance

install -d -m 755 /etc/vmbackup
install -m 644 /sys/class/dmi/id/product_uuid /etc/vmbackup/proxy-uuid
install -m 644 deploy/vmbackup.service /etc/systemd/system/vmbackup.service
systemctl daemon-reload
systemctl enable --now vmbackup

for _ in $(seq 60); do [[ -f /var/lib/vmbackup/tls.crt ]] && break; sleep 0.5; done
say "Installed"
echo "Console:      https://$(hostname -I | awk '{print $1}'):8443"
echo "Fingerprint:  $(openssl x509 -in /var/lib/vmbackup/tls.crt -noout -fingerprint -sha256 | cut -d= -f2)"
[[ -f /var/lib/vmbackup/setup-code ]] && echo "Setup code:   $(cat /var/lib/vmbackup/setup-code)"
echo "Allow port 8443 from the networks you manage from. See docs/install.md for the firewall rules."
