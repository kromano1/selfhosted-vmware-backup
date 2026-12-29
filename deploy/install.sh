#!/usr/bin/env bash
# Installs or upgrades Selfhosted VMware Backup on an Ubuntu 24.04 or 26.04 VM. Safe to run again.
# If a new version does not start, the old one is put back.
set -Eeuo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."

say() { printf '\n== %s\n' "$*"; }
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }

# Undo a half-done switch, whatever went wrong after the old version was stopped.
switched=0
go_back() {
  trap - ERR
  set +e
  if [[ -n "$previous" ]]; then
    echo "Going back to the version that worked."
    systemctl stop vmbackup
    if [[ -f $state/before-update.db ]]; then
      runuser -u vmbackup -- sh -c "cd $state && rm -f vmbackup.db-wal vmbackup.db-shm && cp before-update.db vmbackup.db"
    fi
    activate "$previous"
    rm -rf "$new"
    systemctl start vmbackup && die "the new version did not start, so the old one is running again. Nothing was lost."
    die "neither version starts. See: journalctl -u vmbackup"
  fi
  die "the server did not start. See: journalctl -u vmbackup"
}
activate() {
  ln -sfn "$1" "$root/current.new"
  mv -T "$root/current.new" "$root/current"
  install -m 644 "$1"/units/* /etc/systemd/system/
  install -m 755 "$1"/*.py "$root/"
  systemctl daemon-reload
}

# The setting lives in vCenter, not in this VM. Offer to change it there, and always end here: it needs a restart.
turn_on_disk_ids() {
  [[ -t 0 && -z "${VMBACKUP_UPDATE:-}" ]] ||
    die "set disk.EnableUUID to TRUE in this VM's advanced settings, then power it off and on. Run this in a terminal to have it done for you"
  echo "One setting is missing. Getting ready to turn it on."
  local tools answer=0
  tools=$(mktemp -d)
  # shellcheck disable=SC2064
  trap "rm -rf '$tools'" EXIT
  export DEBIAN_FRONTEND=noninteractive
  if ! command -v vmtoolsd >/dev/null || ! /usr/bin/python3 -c 'import ensurepip' 2>/dev/null; then
    echo "Installing two Ubuntu packages this needs..."
    { apt-get update -q && apt-get install -yq --no-install-recommends open-vm-tools python3-venv; } >"$tools/log" 2>&1 ||
      { tail -5 "$tools/log"; die "could not install the packages this needs"; }
  fi
  echo "Downloading VMware's Python library (a few seconds)..."
  # Only this one of the locked packages is needed here.
  sed -n '/^pyvmomi==/,/# via/p' requirements.lock >"$tools/only"
  /usr/bin/python3 -m venv "$tools/venv"
  "$tools/venv/bin/pip" install -q --disable-pip-version-check --require-hashes --only-binary :all: -r "$tools/only"
  PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 "$tools/venv/bin/python" deploy/prepare-vm.py || answer=$?
  case $answer in
    0) echo "Restarting. Afterwards, run this again: sudo $PWD/deploy/install.sh"; systemctl reboot ;;
    3) echo "Restart when it suits you (sudo reboot), then run this again: sudo $PWD/deploy/install.sh" ;;
    *) exit 1 ;;
  esac
  exit 0
}

[[ $EUID -eq 0 ]] || die "run this with sudo"
root=/opt/vmbackup
state=/var/lib/vmbackup
# shellcheck disable=SC1091
. /etc/os-release
[[ "$ID" == ubuntu && ( "$VERSION_ID" == 24.04 || "$VERSION_ID" == 26.04 ) ]] ||
  echo "Warning: only Ubuntu 24.04 and 26.04 are tested. This is $PRETTY_NAME."
if [[ -z "${VMBACKUP_TEST_INSTALL:-}" ]]; then # The build tests this script on machines that are not VMware VMs.
  [[ "$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null)" == VMware* ]] || die "this must be a VM in the vCenter it protects"

  say "Checking the VM's settings"
  if (( $(nproc) < 4 || $(awk '/^MemTotal/{print int($2/1048576)}' /proc/meminfo) < 7 )); then
    echo "Note: this VM is smaller than recommended (4 CPUs and 8 GB of memory). It works, but backups are slower."
  fi
  [[ -e /dev/kvm ]] ||
    echo "Note: files in backups open slowly without hardware virtualization. When convenient, shut this VM down and tick 'Expose hardware assisted virtualization to the guest OS' under CPU in vCenter."
  grep -qs '^vmw_pvscsi' /proc/modules || [[ -d /sys/bus/pci/drivers/vmw_pvscsi ]] || die "add a VMware Paravirtual SCSI controller to this VM"
  root_disk=$(lsblk -nso NAME,TYPE "$(findmnt -no SOURCE /)" | awk '$2=="disk"{gsub(/[^a-z0-9]/,"",$1); print $1; exit}')
  grep -qsi '^naa\.6000c29' "/sys/block/$root_disk/device/wwid" || turn_on_disk_ids
fi

say "Installing packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -yq --no-install-recommends open-vm-tools python3-venv python3-guestfs libguestfs-tools \
  qemu-system-x86 qemu-utils linux-image-virtual ntfs-3g xfsprogs btrfs-progs nfs-common \
  rsync openssh-client git cifs-utils smbclient wireguard-tools nftables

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

say "Preparing for long lines"
# Lets the offsite copy use BBR, which keeps its speed when a packet is lost. Nothing else on this server changes.
echo tcp_bbr >/etc/modules-load.d/vmbackup.conf
echo 'net.ipv4.tcp_allowed_congestion_control = reno cubic bbr' >/etc/sysctl.d/60-vmbackup.conf
{ modprobe tcp_bbr && sysctl -q -p /etc/sysctl.d/60-vmbackup.conf; } || echo "Note: this Linux has no BBR. Offsite copies work without it."

say "Installing the new version beside the old one"
version=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml)
[[ "$version" =~ ^[0-9.]+$ ]] || die "pyproject.toml has no version"
id vmbackup &>/dev/null || useradd --system --home-dir $state --shell /usr/sbin/nologin vmbackup
getent group kvm >/dev/null || groupadd --system kvm
previous=$(readlink -f $root/current 2>/dev/null || true)
[[ -d "$previous/venv" ]] || previous=
new=$root/releases/$version.$(date +%Y%m%d%H%M%S)
install -d -m 755 $root $root/releases "$new" "$new/build" "$new/units"
cleanup() { [[ "$switched" == 1 ]] || rm -rf "$new"; }
trap cleanup EXIT
cp -R src pyproject.toml README.md LICENSE "$new/build/"
cp CHANGELOG.md "$new/build/src/vmbackup/" # the console shows it after an update
/usr/bin/python3 -m venv "$new/venv"
"$new/venv/bin/pip" install -q --require-hashes --only-binary :all: -r requirements.lock
"$new/venv/bin/pip" install -q --no-deps "$new/build"
rm -rf "$new/build"
install -m 644 deploy/vmbackup.service deploy/vmbackup-update* deploy/vmbackup-storage* deploy/vmbackup-link* "$new/units/"
install -m 755 deploy/updater.py deploy/storage.py deploy/link.py "$new/"
echo "$version" >"$new/VERSION"

# Rebuilt only when the packages it is made from have changed.
made_from=$(dpkg-query -W 'libguestfs*' 'linux-image*' 2>/dev/null | sha256sum)
if [[ "$(cat $root/appliance.from 2>/dev/null)" != "$made_from" || ! -d $root/appliance ]]; then
  say "Building the isolated file browser (a few minutes)"
  rm -rf $root/appliance.new
  install -d -m 755 $root/appliance.new
  libguestfs-make-fixed-appliance $root/appliance.new
  chmod -R a+rX $root/appliance.new
fi

say "Setting up updates"
install -d -m 755 /etc/vmbackup /var/lib/vmbackup-update
install -m 644 deploy/known-hosts /etc/vmbackup/known-hosts
install -d -m 755 /mnt/vmbackup # where the console connects NAS shares
if [[ -z "${VMBACKUP_UPDATE:-}" ]]; then
  # Look at the checkout as the person who made it, not as root.
  as_owner=(runuser -u "${SUDO_USER:-root}" --)
  origin=$("${as_owner[@]}" git -C "$PWD" remote get-url origin 2>/dev/null || true)
  [[ -f /etc/vmbackup/update.json ]] || python3 -I - "${origin:-https://github.com/kromano1/selfhosted-vmware-backup}" <<'PY'
import json, sys
open("/etc/vmbackup/update.json", "w").write(json.dumps({"repo": sys.argv[1], "require_signature": True}, indent=2) + "\n")
PY
  if [[ "$origin" == *git@github.com* && ! -f /etc/vmbackup/update-key ]]; then
    while read -r _ key; do
      key=${key/#\~/$(getent passwd "${SUDO_USER:-root}" | cut -d: -f6)}
      # Only a key that works without a passphrase can be used while nobody is watching.
      if [[ -f "$key" ]] && "${as_owner[@]}" env GIT_SSH_COMMAND="ssh -o BatchMode=yes -o IdentitiesOnly=yes -o IdentityAgent=none -i '$key'" \
        git ls-remote -q "$origin" HEAD &>/dev/null; then
        install -m 600 "$key" /etc/vmbackup/update-key
        echo "Copied the key you cloned with ($key) to /etc/vmbackup/update-key, so updates can use it. Only root can read it."
        break
      fi
    done < <("${as_owner[@]}" ssh -G git@github.com 2>/dev/null | grep '^identityfile ')
  fi
fi
# A signed update may replace the key it was signed with. A first install takes the key that came with it.
if grep -qs '^[^#]' deploy/release-signers && [[ -n "${VMBACKUP_UPDATE:-}" || ! -s /etc/vmbackup/release-signers ]]; then
  install -m 644 deploy/release-signers /etc/vmbackup/release-signers
fi
ln -sfn $root/updater.py /usr/local/sbin/vmbackup-update
# The server's own commands, such as "sudo vmbackup add-vcenter", run as the account that owns its files.
cat >/usr/local/sbin/vmbackup <<'SH'
#!/bin/sh
[ "$(id -u)" = 0 ] || { echo "Run this with sudo: sudo vmbackup $*" >&2; exit 1; }
exec runuser -u vmbackup -- /opt/vmbackup/venv/bin/vmbackup "$@"
SH
chmod 755 /usr/local/sbin/vmbackup

say "Switching to version $version"
systemctl stop vmbackup 2>/dev/null || true
switched=1
trap go_back ERR
if [[ -f $state/vmbackup.db ]]; then
  # shellcheck disable=SC2016
  runuser -u vmbackup -- /usr/bin/python3 -I -c '
import os, sqlite3, sys
os.umask(0o077)
os.chdir(sys.argv[1])
if os.path.exists("before-update.db"): os.unlink("before-update.db")
a, b = sqlite3.connect("vmbackup.db"), sqlite3.connect("before-update.db")
a.backup(b)' $state
fi
if [[ -d $root/appliance.new ]]; then
  rm -rf $root/appliance
  mv $root/appliance.new $root/appliance
  echo "$made_from" >$root/appliance.from
fi
[[ -L $root/venv ]] || rm -rf $root/venv
ln -sfn current/venv $root/venv
install -m 644 /sys/class/dmi/id/product_uuid /etc/vmbackup/proxy-uuid
activate "$new"
systemctl enable -q vmbackup vmbackup-update.socket vmbackup-update-check.timer vmbackup-storage.{socket,timer} vmbackup-link.{socket,timer}
# This returns only once the console answers, or fails.
systemctl start vmbackup
sleep 5
systemctl is-active -q vmbackup
trap - ERR
systemctl start vmbackup-update.socket vmbackup-update-check.timer vmbackup-storage.{socket,timer} vmbackup-link.{socket,timer}
for old in "$root"/releases/*; do
  [[ "$old" == "$new" || "$old" == "$previous" ]] || rm -rf "$old"
done

say "Installed"
port=$(cat /var/lib/vmbackup/port 2>/dev/null || echo 443)
echo "Console:      https://$(hostname -I | awk '{print $1}')$([[ $port == 443 ]] || echo ":$port")"
echo "Fingerprint:  $(openssl x509 -in /var/lib/vmbackup/tls.crt -noout -fingerprint -sha256 | cut -d= -f2)"
if [[ -f /var/lib/vmbackup/setup-code ]]; then
  echo "Setup code:   $(cat /var/lib/vmbackup/setup-code)"
  echo
  echo "Open the console and enter the setup code to create your account. It works once."
  echo "To see it again: sudo cat /var/lib/vmbackup/setup-code"
  echo
fi
echo "Allow port $port, and 80 to be sent there from http://, from the networks you manage from. See docs/install.md for the firewall rules."
