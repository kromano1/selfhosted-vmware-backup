"""What the vCenter account must be allowed to do, by the names vCenter shows. deploy/create-vcenter-role.ps1 grants the same list."""

# (what it is for, group in vCenter, {privilege: name in vCenter})
ROLE: list[tuple[str, str, dict[str, str]]] = [
    ("Back up VMs", "Virtual machine > Snapshot management", {
        "VirtualMachine.State.CreateSnapshot": "Create snapshot", "VirtualMachine.State.RemoveSnapshot": "Remove snapshot"}),
    ("Back up VMs", "Virtual machine > Provisioning", {
        "VirtualMachine.Provisioning.DiskRandomRead": "Allow read-only disk access",
        "VirtualMachine.Provisioning.GetVmFiles": "Allow virtual machine download"}),
    ("Back up and restore VMs", "Virtual machine > Change Configuration", {
        "VirtualMachine.Config.DiskLease": "Acquire disk lease", "VirtualMachine.Config.AddExistingDisk": "Add existing disk",
        "VirtualMachine.Config.AddNewDisk": "Add new disk", "VirtualMachine.Config.AddRemoveDevice": "Add or remove device",
        "VirtualMachine.Config.AdvancedConfig": "Advanced configuration", "VirtualMachine.Config.CPUCount": "Change CPU count",
        "VirtualMachine.Config.Memory": "Change Memory", "VirtualMachine.Config.Settings": "Change Settings",
        "VirtualMachine.Config.Resource": "Change resource", "VirtualMachine.Config.EditDevice": "Modify device settings",
        "VirtualMachine.Config.RemoveDisk": "Remove disk", "VirtualMachine.Config.Rename": "Rename",
        "VirtualMachine.Config.Annotation": "Set annotation", "VirtualMachine.Config.ChangeTracking": "Toggle disk change tracking"}),
    ("Restore VMs", "Virtual machine > Edit inventory", {
        "VirtualMachine.Inventory.Create": "Create new", "VirtualMachine.Inventory.Delete": "Remove"}),
    ("Restore VMs", "Virtual machine > Interaction", {
        "VirtualMachine.Interact.PowerOn": "Power on", "VirtualMachine.Interact.PowerOff": "Power off"}),
    ("Restore VMs", "Datastore", {
        "Datastore.AllocateSpace": "Allocate space", "Datastore.Browse": "Browse datastore",
        "Datastore.FileManagement": "Low level file operations"}),
    ("Restore VMs", "Network", {"Network.Assign": "Assign network"}),
    ("Restore VMs", "Resource", {"Resource.AssignVMToPool": "Assign virtual machine to resource pool"}),
    ("Scripts and files inside VMs", "Virtual machine > Guest operations", {
        "VirtualMachine.GuestOperations.Modify": "Guest operation modifications",
        "VirtualMachine.GuestOperations.Execute": "Guest operation program execution",
        "VirtualMachine.GuestOperations.Query": "Guest operation queries"}),
    ("Run a VM from a backup", "Host > Configuration", {"Host.Config.Storage": "Storage partition configuration"}),
    ("Run a VM from a backup", "Resource", {
        "Resource.ColdMigrate": "Migrate powered off virtual machine", "Resource.HotMigrate": "Migrate powered on virtual machine"}),
    ("Encrypted VMs and virtual TPMs", "Cryptographic operations", {
        "Cryptographer.Access": "Direct Access", "Cryptographer.AddDisk": "Add disk", "Cryptographer.EncryptNew": "Encrypt new"}),
    ("Encrypted VMs and virtual TPMs", "VM storage policies", {"StorageProfile.View": "View VM storage policies"}),
]  # fmt: skip
OPTIONAL = {"Scripts and files inside VMs", "Run a VM from a backup", "Encrypted VMs and virtual TPMs"}


def missing(vc) -> list[dict]:
    """What the signed-in account may not do, by feature."""
    lack = vc.missing_privileges([p for _, _, group in ROLE for p in group])
    out: dict[str, list[str]] = {}
    for use, group, items in ROLE:
        out.setdefault(use, []).extend(f"{group} > {name}" for p, name in items.items() if p in lack)
    return [{"use": use, "missing": names, "optional": use in OPTIONAL} for use, names in out.items()]
