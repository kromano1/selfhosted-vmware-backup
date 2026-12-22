package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
	"unsafe"
)

const (
	ioctlDiskGetLengthInfo = 0x7405C
	fsctlLockVolume        = 0x90018
	fsctlDismountVolume    = 0x90020
	fsctlExtendedIO        = 0x90083 // allows access past the file system's own end, up to the volume's
	sectorSize             = 4096
)

func configPath() string {
	return filepath.Join(os.Getenv("ProgramData"), "vmbackup-agent", "config.json")
}

// protect leaves access to SYSTEM and Administrators only. Well-known SIDs work in every language.
func protect(path string) error {
	_, err := run("icacls", path, "/inheritance:r", "/grant:r", "*S-1-5-18:F", "*S-1-5-32-544:F")
	return err
}

func osName() string {
	s, err := powershell("(Get-CimInstance Win32_OperatingSystem).Caption")
	if err != nil {
		return "Windows"
	}
	return s
}

func run(name string, args ...string) (string, error) {
	path := filepath.Join(os.Getenv("SystemRoot"), "System32", name+".exe") // never found through PATH
	out, err := exec.Command(path, args...).CombinedOutput()
	if err != nil {
		return "", fmt.Errorf("%s: %w: %s", name, err, strings.TrimSpace(string(out)))
	}
	return strings.TrimSpace(string(out)), nil
}

func powershell(script string) (string, error) {
	return run(`WindowsPowerShell\v1.0\powershell`, "-NoProfile", "-NonInteractive", "-Command",
		"$ErrorActionPreference='Stop'; "+script)
}

func listVolumes() ([]Volume, error) {
	out, err := powershell(`ConvertTo-Json -Compress @(Get-Volume | Where-Object { $_.DriveType -eq 'Fixed' -and $_.FileSystem -in 'NTFS','ReFS' } | ` +
		`ForEach-Object { @{ id=$_.UniqueId; name=$(if ($_.DriveLetter) { "$($_.DriveLetter):" } else { $_.UniqueId }); fs="$($_.FileSystem)" } })`)
	if err != nil {
		return nil, err
	}
	var vols []Volume
	if err := json.Unmarshal([]byte(out), &vols); err != nil {
		return nil, err
	}
	var ok []Volume
	for _, v := range vols {
		v.dev = strings.TrimSuffix(v.ID, `\`)
		h, err := open(v.dev, syscall.GENERIC_READ)
		if err != nil {
			continue
		}
		v.Size, err = length(h)
		_ = syscall.CloseHandle(h)
		if err == nil {
			ok = append(ok, v)
		}
	}
	return ok, nil
}

func open(path string, access uint32) (syscall.Handle, error) {
	p, err := syscall.UTF16PtrFromString(path)
	if err != nil {
		return 0, err
	}
	return syscall.CreateFile(p, access, syscall.FILE_SHARE_READ|syscall.FILE_SHARE_WRITE, nil, syscall.OPEN_EXISTING, 0, 0)
}

func length(h syscall.Handle) (int64, error) {
	var n int64
	var got uint32
	err := syscall.DeviceIoControl(h, ioctlDiskGetLengthInfo, nil, 0, (*byte)(unsafe.Pointer(&n)), 8, &got, nil)
	return n, err
}

type vss struct {
	ids         []string
	devices     map[string]string
	consistency string
	meta        string
}

var (
	guid   = regexp.MustCompile(`^\\\\\?\\Volume\{[0-9a-fA-F-]{36}\}\\?$`)
	shadow = regexp.MustCompile(`\{[0-9a-fA-F-]{36}\}`)
)

// takeSnapshot prefers diskshadow, which involves VSS writers such as SQL Server and Exchange. It
// ships with Windows Server only, so other editions get a plain shadow copy of each volume.
func takeSnapshot(vols []Volume) (Snapshot, error) {
	s := &vss{devices: map[string]string{}}
	for _, v := range vols {
		if !guid.MatchString(v.ID) {
			return nil, fmt.Errorf("unexpected volume name %q", v.ID)
		}
	}
	exe := filepath.Join(os.Getenv("SystemRoot"), "System32", "diskshadow.exe")
	if _, err := os.Stat(exe); err == nil {
		return s, s.diskshadow(exe, vols)
	}
	s.consistency = "crash"
	for _, v := range vols {
		id, err := powershell(fmt.Sprintf(`$r = Invoke-CimMethod -ClassName Win32_ShadowCopy -MethodName Create -Arguments `+
			`@{Volume='%s'; Context='ClientAccessible'}; if ($r.ReturnValue) { throw "VSS error $($r.ReturnValue)" }; $r.ShadowID`, v.ID))
		if err == nil {
			s.ids = append(s.ids, id)
			err = s.find(id, v)
		}
		if err != nil {
			return nil, errors.Join(err, s.Close())
		}
	}
	return s, nil
}

func (s *vss) find(id string, v Volume) error {
	if !shadow.MatchString(id) {
		return errors.New("VSS returned no shadow copy")
	}
	dev, err := powershell(fmt.Sprintf(`(Get-CimInstance Win32_ShadowCopy -Filter "ID='%s'").DeviceObject`, id))
	if err == nil && dev == "" {
		err = errors.New("the shadow copy was not found")
	}
	s.devices[v.ID] = dev
	return err
}

func (s *vss) diskshadow(exe string, vols []Volume) error {
	dir, err := os.MkdirTemp(filepath.Dir(configPath()), "vss")
	if err != nil {
		return err
	}
	s.meta = dir
	var b strings.Builder
	fmt.Fprintf(&b, "set context persistent\r\nset metadata \"%s\"\r\nset option differential\r\nbegin backup\r\n", filepath.Join(dir, "m.cab"))
	for i, v := range vols {
		fmt.Fprintf(&b, "add volume %s alias vol%d\r\n", v.ID, i)
	}
	b.WriteString("create\r\nend backup\r\n")
	script := filepath.Join(dir, "s.txt")
	if err := os.WriteFile(script, []byte(b.String()), 0o600); err != nil {
		return err
	}
	before, err := powershell(`(Get-CimInstance Win32_ShadowCopy).ID -join ','`)
	if err != nil {
		return err
	}
	out, err := exec.Command(exe, "/s", script).CombinedOutput() // #nosec G204
	after, e2 := powershell(`(Get-CimInstance Win32_ShadowCopy | ForEach-Object { $_.ID + '|' + $_.VolumeName + '|' + $_.DeviceObject }) -join ','`)
	if e2 != nil {
		return errors.Join(err, e2)
	}
	for _, l := range strings.Split(after, ",") {
		f := strings.Split(l, "|")
		if len(f) != 3 || strings.Contains(before, f[0]) {
			continue
		}
		for _, v := range vols {
			if strings.EqualFold(strings.TrimSuffix(f[1], `\`), strings.TrimSuffix(v.ID, `\`)) {
				s.ids = append(s.ids, f[0])
				s.devices[v.ID] = f[2]
			}
		}
	}
	if err != nil || len(s.devices) != len(vols) {
		return errors.Join(fmt.Errorf("diskshadow failed: %v: %s", err, tail(string(out))), s.Close())
	}
	s.consistency = "application"
	return nil
}

func tail(s string) string {
	s = strings.TrimSpace(s)
	return s[max(0, len(s)-600):]
}

func (s *vss) Consistency() string { return s.consistency }

func (s *vss) Close() error {
	var errs []error
	for _, id := range s.ids {
		if _, err := powershell(fmt.Sprintf(`Get-CimInstance Win32_ShadowCopy -Filter "ID='%s'" | Remove-CimInstance`, id)); err != nil {
			errs = append(errs, err)
		}
	}
	if s.meta != "" {
		errs = append(errs, os.RemoveAll(s.meta))
	}
	return errors.Join(errs...)
}

func (s *vss) Open(v Volume) (io.ReaderAt, io.Closer, error) {
	h, err := open(s.devices[v.ID], syscall.GENERIC_READ)
	if err != nil {
		return nil, nil, err
	}
	f := os.NewFile(uintptr(h), v.Name)
	return tailReader{f, v.Size}, f, nil
}

// tailReader returns zeros past the end of a shadow copy, which is a little shorter than its volume.
type tailReader struct {
	f    *os.File
	size int64
}

func (t tailReader) ReadAt(p []byte, off int64) (int, error) {
	n, err := t.f.ReadAt(p, off)
	if n < len(p) && off+int64(len(p)) >= t.size-(1<<20) && (err == io.EOF || errors.Is(err, syscall.Errno(27))) {
		// The last read may straddle the end. Take what is there, one sector at a time.
		for n = 0; n < len(p); n += sectorSize {
			e := min(n+sectorSize, len(p))
			if k, _ := t.f.ReadAt(p[n:e], off+int64(n)); k < e-n {
				clear(p[n+k : e])
			}
		}
		return len(p), nil
	}
	return n, err
}

type lockedVolume struct {
	*os.File
}

func openTarget(path string) (io.WriterAt, int64, io.Closer, error) {
	if len(path) == 2 && path[1] == ':' {
		if strings.EqualFold(path, os.Getenv("SystemDrive")) {
			return nil, 0, nil, errors.New("the running system drive cannot be overwritten")
		}
		path = `\\.\` + path
	}
	h, err := open(path, syscall.GENERIC_READ|syscall.GENERIC_WRITE)
	if err != nil {
		return nil, 0, nil, err
	}
	var got uint32
	for _, code := range []uint32{fsctlExtendedIO, fsctlLockVolume, fsctlDismountVolume} {
		if err := syscall.DeviceIoControl(h, code, nil, 0, nil, 0, &got, nil); err != nil {
			_ = syscall.CloseHandle(h)
			return nil, 0, nil, fmt.Errorf("%s is in use: %w", path, err)
		}
	}
	size, err := length(h)
	f := lockedVolume{os.NewFile(uintptr(h), path)}
	return f, size, f, err
}

// serve runs as a scheduled task started at boot, which needs no service-control code.
func serve(loop func(<-chan struct{})) error {
	stop, sig := make(chan struct{}), make(chan os.Signal, 1)
	signal.Notify(sig, os.Interrupt)
	go func() { <-sig; close(stop) }()
	loop(stop)
	return nil
}
