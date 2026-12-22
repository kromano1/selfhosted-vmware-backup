package main

import (
	"bytes"
	"crypto/rand"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// TestRealShadowCopy runs against a small real NTFS volume, named by VMBACKUP_TEST_DRIVE.
func TestRealShadowCopy(t *testing.T) {
	drive := os.Getenv("VMBACKUP_TEST_DRIVE")
	if drive == "" {
		t.Skip("VMBACKUP_TEST_DRIVE is not set")
	}
	marker := make([]byte, 3<<20)
	_, _ = rand.Read(marker)
	if err := os.WriteFile(filepath.Join(drive+`\`, "marker.bin"), marker, 0o600); err != nil {
		t.Fatal(err)
	}
	all, err := listVolumes()
	if err != nil {
		t.Fatal(err)
	}
	vols, err := pick(all, []string{drive})
	if err != nil {
		t.Fatal(err, all)
	}
	if err := os.MkdirAll(filepath.Dir(configPath()), 0o700); err != nil {
		t.Fatal(err)
	}
	snap, err := takeSnapshot(vols)
	if err != nil {
		t.Fatal(err)
	}
	t.Logf("consistency: %s", snap.Consistency())
	// A change after the snapshot must not show up in it.
	if err := os.WriteFile(filepath.Join(drive+`\`, "marker.bin"), []byte("changed"), 0o600); err != nil {
		t.Fatal(err)
	}
	r, cl, err := snap.Open(vols[0])
	if err != nil {
		t.Fatal(err)
	}
	image := make([]byte, vols[0].Size)
	_, sent, err := scan(r, vols[0].Size, 1<<20, nil, func(n int64, b []byte) error {
		copy(image[n<<20:], b)
		return nil
	})
	cl.Close()
	if err != nil {
		t.Fatal(err)
	}
	if string(image[3:7]) != "NTFS" || !bytes.Contains(image, marker[:4096]) || !bytes.Contains(image, marker[len(marker)-4096:]) {
		t.Fatal("the image does not hold the file as it was at the snapshot")
	}
	t.Logf("read %d MB of %d MB", sent>>20, vols[0].Size>>20)
	ids := snap.(*vss).ids
	if err := snap.Close(); err != nil {
		t.Fatal(err)
	}
	left, err := powershell(`(Get-CimInstance Win32_ShadowCopy).ID -join ','`)
	if err != nil || strings.Contains(left, ids[0]) {
		t.Fatal("the shadow copy was left behind", left, err)
	}
	// And back again: overwrite the volume, then check the file.
	w, size, c2, err := openTarget(drive)
	if err != nil {
		t.Fatal(err)
	}
	if size < vols[0].Size {
		t.Fatal("wrong target size", size)
	}
	err = fill(w, vols[0].Size, func(n int64) ([]byte, error) { return image[n<<20 : min(int64(len(image)), (n+1)<<20)], nil })
	c2.Close()
	if err != nil {
		t.Fatal(err)
	}
	got, err := os.ReadFile(filepath.Join(drive+`\`, "marker.bin"))
	if err != nil || !bytes.Equal(got, marker) {
		t.Fatal("the restored volume does not hold the original file", err)
	}
}
