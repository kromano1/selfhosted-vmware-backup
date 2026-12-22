package main

import (
	"bytes"
	"crypto/rand"
	"os"
	"path/filepath"
	"testing"
)

// TestRealLVMSnapshot needs a mounted filesystem on LVM, named by VMBACKUP_TEST_MOUNT.
func TestRealLVMSnapshot(t *testing.T) {
	mount := os.Getenv("VMBACKUP_TEST_MOUNT")
	if mount == "" {
		t.Skip("VMBACKUP_TEST_MOUNT is not set")
	}
	marker := make([]byte, 1<<20)
	_, _ = rand.Read(marker)
	file := filepath.Join(mount, "marker.bin")
	if err := os.WriteFile(file, marker, 0o600); err != nil {
		t.Fatal(err)
	}
	all, err := listVolumes()
	if err != nil {
		t.Fatal(err)
	}
	vols, err := pick(all, []string{mount})
	if err != nil {
		t.Fatal(err, all)
	}
	snap, err := takeSnapshot(vols)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(file, []byte("changed"), 0o600); err != nil {
		t.Fatal(err)
	}
	r, cl, err := snap.Open(vols[0])
	if err != nil {
		t.Fatal(err)
	}
	image := make([]byte, vols[0].Size)
	_, _, err = scan(r, vols[0].Size, 1<<20, nil, func(n int64, b []byte) error { copy(image[n<<20:], b); return nil })
	cl.Close()
	if e := snap.Close(); e != nil || err != nil {
		t.Fatal(err, e)
	}
	if !bytes.Contains(image, marker[:4096]) {
		t.Fatal("the snapshot does not hold the original file")
	}
	if out, _ := run("lvs", "--noheadings", "-o", "lv_name"); bytes.Contains([]byte(out), []byte("vmbackup_")) {
		t.Fatal("the LVM snapshot was left behind")
	}
}
