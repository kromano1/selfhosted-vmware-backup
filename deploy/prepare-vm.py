"""Turns on disk.EnableUUID for this VM in vCenter, so the installer does not have to send you there.

The setting gives every disk a unique ID inside the VM. The sign-in is used once and is not stored anywhere.
deploy/install.sh runs this when the setting is missing. Exit codes: 0 restart now, 3 restart later, 1 nothing was changed.
"""

from __future__ import annotations

import getpass
import re
import socket
import ssl
import sys
from pathlib import Path

from pyVmomi import vim, vmodl

from vmbackup.vsphere import VCenter, VSphereError, fetch_fingerprint, msg

SETTING = "disk.EnableUUID"
# ESXi treats the next restart as a full power-off and power-on, then removes this by itself. vSphere 6.7 U3 and later.
CYCLE = "vmx.reboot.powerCycle"
BY_HAND = """To do it by hand: shut this VM down, then in vCenter open Edit Settings > Advanced Parameters (vSphere 8)
or Edit Settings > VM Options > Advanced > Edit Configuration (vSphere 7). Add disk.EnableUUID with the value TRUE."""


def own_uuid() -> str:
    return Path("/sys/class/dmi/id/product_uuid").read_text().strip()


def trusted(host: str, port: int) -> bool:
    """Whether this machine already trusts the certificate, so that nobody has to compare it."""
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, port), timeout=10) as s, ctx.wrap_socket(s, server_hostname=host):
            return True
    except ssl.SSLError:
        return False


def find(vc: VCenter, uuid: str):
    vm = vc.find_vm_by_uuid(uuid)
    if not vm:
        raise VSphereError("This VM is not in that vCenter. Use the vCenter that manages the host it runs on.")
    if len(vc.si.content.searchIndex.FindAllByUuid(None, vm.config.uuid, True, False) or []) > 1:
        raise VSphereError("Another VM has the same ID as this one, probably because one was copied from the other.")
    return vm


def settings(vm) -> dict[str, str]:
    return {o.key.lower(): str(o.value).lower() for o in vm.config.extraConfig or []}


def turn_on(vc: VCenter, vm) -> None:
    add = [vim.option.OptionValue(key=k, value="TRUE") for k in (SETTING, CYCLE)]
    try:
        vc.wait(vm.ReconfigVM_Task(vim.vm.ConfigSpec(extraConfig=add)), timeout=120)
    except vim.fault.NoPermission as e:
        raise VSphereError("That account may not change this VM. It needs Virtual machine > Change Configuration > "
                           "Advanced configuration.") from e  # fmt: skip
    except vim.fault.InvalidPowerState as e:
        raise VSphereError("This vCenter changes the setting only while the VM is off.") from e
    except vmodl.MethodFault as e:
        raise VSphereError(f"vCenter refused the change: {msg(e)}") from e
    if settings(vm).get(SETTING.lower()) != "true":
        raise VSphereError("vCenter accepted the change but does not show it.")


def yes(question: str) -> bool:
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def main() -> int:
    print(f"""
This VM needs one setting in vCenter ({SETTING}), which gives each disk a unique ID.
Without it, a restore could go to the wrong disk. I can turn it on for you now.
Your vCenter sign-in is used once, for this only, and is not saved.
""")
    host = input("vCenter address (press Enter to do it by hand instead): ").strip().removeprefix("https://").strip("/")
    if not host:
        print(BY_HAND)
        return 1
    m = re.fullmatch(r"([A-Za-z0-9.-]{1,253})(?::(\d{1,5}))?", host)
    if not m:
        raise VSphereError("That is not an address")
    host, port, pin = m[1], int(m[2] or 443), ""
    if not trusted(host, port):
        pin = fetch_fingerprint(host, port)
        print(f"\nThis machine does not know vCenter's certificate. Its SHA-256 fingerprint is:\n\n  {pin.upper()}\n")
        print("In your browser, open vCenter, click the padlock or warning, and view the certificate to compare it.")
        if not yes("Is it the same?"):
            raise VSphereError("Stopped before your password was sent.")
    user = input("Account (such as administrator@vsphere.local): ").strip()
    vc = VCenter(host, user, getpass.getpass("Password: "), pin, port)
    try:
        vm = find(vc, own_uuid())
        if settings(vm).get(SETTING.lower()) == "true":
            print(f"\nThe setting is already on for '{vm.name}', but this VM has not been powered off since.")
            print("Shut it down, then start it from vCenter. A plain restart is not enough.")
            return 1
        if not yes(f"\nFound this VM as '{vm.name}'. Turn the setting on?"):
            print("Nothing was changed.")
            return 1
        turn_on(vc, vm)
    finally:
        vc.close()
    print("\nDone. The setting starts working after a restart, and this restart also turns the VM off and on again.")
    print("If the VM stays off, start it from vCenter. Then run the installer again.")
    return 0 if yes("Restart now?") else 3


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (VSphereError, OSError, EOFError, KeyboardInterrupt) as e:
        print(f"\nError: {msg(e) if str(e) else 'stopped'}\n\n{BY_HAND}", file=sys.stderr)
        sys.exit(1)
