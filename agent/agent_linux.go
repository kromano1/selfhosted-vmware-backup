package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"strings"
	"syscall"
	"time"
)

func configPath() string        { return "/etc/vmbackup-agent/config.json" }
func protect(path string) error { return os.Chmod(path, 0o600) }

func osName() string {
	b, _ := os.ReadFile("/etc/os-release")
	for _, l := range strings.Split(string(b), "\n") {
		if strings.HasPrefix(l, "PRETTY_NAME=") {
			return strings.Trim(l[12:], `"`)
		}
	}
	return "Linux"
}

func run(name string, args ...string) (string, error) {
	out, err := exec.Command(name, args...).CombinedOutput() // #nosec G204 - fixed programs, no shell
	if err != nil {
		return "", fmt.Errorf("%s: %w: %s", name, err, strings.TrimSpace(string(out)))
	}
	return strings.TrimSpace(string(out)), nil
}

type blockDev struct {
	Path, Type, FSType, Mountpoint, UUID string
	Size                                 int64
	Children                             []blockDev
}

func listVolumes() ([]Volume, error) {
	out, err := exec.Command("lsblk", "-J", "-b", "-o", "PATH,TYPE,FSTYPE,MOUNTPOINT,UUID,SIZE").Output()
	if err != nil {
		return nil, fmt.Errorf("lsblk: %w", err)
	}
	var t struct{ Blockdevices []blockDev }
	if err := json.Unmarshal(out, &t); err != nil {
		return nil, err
	}
	var vols []Volume
	seen := map[string]bool{}
	var walk func([]blockDev)
	walk = func(ds []blockDev) {
		for _, d := range ds {
			if d.FSType != "" && d.FSType != "swap" && d.FSType != "LVM2_member" && d.Type != "rom" && d.Type != "loop" && !seen[d.Path] {
				seen[d.Path] = true
				id := d.UUID
				if id == "" {
					id = d.Path
				}
				name := d.Mountpoint
				if name == "" {
					name = d.Path
				}
				vols = append(vols, Volume{ID: id, Name: name, Size: d.Size, FS: d.FSType, dev: d.Path})
			}
			walk(d.Children)
		}
	}
	walk(t.Blockdevices)
	return vols, nil
}

type lvmSnapshot struct{ paths map[string]string }

// takeSnapshot uses LVM. A mounted filesystem outside LVM has no way to be frozen for as long as a
// backup takes, so it is refused rather than copied while it changes.
func takeSnapshot(vols []Volume) (Snapshot, error) {
	s := &lvmSnapshot{map[string]string{}}
	for _, v := range vols {
		if m, _ := os.ReadFile("/proc/self/mounts"); !strings.Contains(string(m), " "+v.Name+" ") {
			s.paths[v.ID] = v.dev // not mounted, so nothing is changing it
			continue
		}
		info, err := run("lvs", "--noheadings", "-o", "vg_name,lv_name", "--separator", "/", v.dev)
		if err != nil {
			_ = s.Close()
			return nil, fmt.Errorf("%s is mounted and is not on LVM, so it cannot be backed up consistently", v.Name)
		}
		vg, lv, _ := strings.Cut(strings.TrimSpace(info), "/")
		name := fmt.Sprintf("vmbackup_%s_%d", lv, time.Now().Unix())
		if _, err := run("lvcreate", "-s", "-l", "80%FREE", "-n", name, vg+"/"+lv); err != nil {
			_ = s.Close()
			return nil, err
		}
		s.paths[v.ID] = "/dev/" + vg + "/" + name
	}
	return s, nil
}

func (s *lvmSnapshot) Open(v Volume) (io.ReaderAt, io.Closer, error) {
	f, err := os.Open(s.paths[v.ID])
	return f, f, err
}

func (s *lvmSnapshot) Consistency() string { return "filesystem" }

func (s *lvmSnapshot) Close() error {
	var errs []error
	for _, p := range s.paths {
		if strings.Contains(p, "/vmbackup_") {
			if _, err := run("lvremove", "-f", p); err != nil {
				errs = append(errs, err)
			}
		}
	}
	return errors.Join(errs...)
}

func openTarget(path string) (io.WriterAt, int64, io.Closer, error) {
	f, err := os.OpenFile(path, os.O_RDWR|syscall.O_EXCL, 0) // #nosec G304 - chosen by the administrator
	if err != nil {
		return nil, 0, nil, fmt.Errorf("%s is in use or not accessible: %w", path, err)
	}
	size, err := f.Seek(0, io.SeekEnd)
	return f, size, f, err
}

func serve(loop func(<-chan struct{})) error {
	stop, sig := make(chan struct{}), make(chan os.Signal, 1)
	signal.Notify(sig, syscall.SIGTERM, os.Interrupt)
	go func() { <-sig; close(stop) }()
	loop(stop)
	return nil
}
