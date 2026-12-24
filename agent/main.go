// vmbackup-agent backs up volumes from inside a guest or a physical machine.
//
// It exists for disks that a vSphere snapshot cannot capture, such as physical RDMs. It uses only
// the Go standard library, trusts exactly one server certificate, and can read back only the
// restore points it created itself.
package main

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"crypto/subtle"
	"crypto/tls"
	"crypto/x509"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"time"
)

const version = "1.7.0"

// Config is written by "enroll" and readable only by administrators.
type Config struct {
	Server      string `json:"server"`
	Fingerprint string `json:"fingerprint"`
	Token       string `json:"token"`
}

// Volume is one block device the agent can back up.
type Volume struct {
	ID   string `json:"id"`
	Name string `json:"name"`
	Size int64  `json:"size"`
	FS   string `json:"fs"`
	dev  string
}

// Snapshot is a frozen view of some volumes. Close removes it.
type Snapshot interface {
	Open(v Volume) (io.ReaderAt, io.Closer, error)
	Consistency() string
	Close() error
}

type client struct {
	cfg  Config
	http *http.Client
}

func newClient(c Config) (*client, error) {
	pin, err := hex.DecodeString(strings.ToLower(strings.ReplaceAll(c.Fingerprint, ":", "")))
	if err != nil || len(pin) != 32 {
		return nil, errors.New("the fingerprint must be a SHA-256 value (64 hex digits)")
	}
	if !strings.HasPrefix(c.Server, "https://") {
		return nil, errors.New("the server address must start with https://")
	}
	t := &http.Transport{
		Proxy:               http.ProxyFromEnvironment,
		MaxIdleConnsPerHost: 8,
		TLSHandshakeTimeout: 20 * time.Second,
		TLSClientConfig: &tls.Config{
			MinVersion: tls.VersionTLS12,
			// The exact certificate is checked below, which is stricter than a CA check.
			InsecureSkipVerify: true, // #nosec G402
			VerifyPeerCertificate: func(raw [][]byte, _ [][]*x509.Certificate) error {
				if len(raw) == 0 {
					return errors.New("the server sent no certificate")
				}
				got := sha256.Sum256(raw[0])
				if subtle.ConstantTimeCompare(got[:], pin) != 1 {
					return fmt.Errorf("the server certificate does not match the pinned fingerprint (got %x)", got)
				}
				return nil
			},
		},
	}
	return &client{c, &http.Client{Transport: t, Timeout: 10 * time.Minute,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}, nil
}

func (c *client) do(method, path string, body []byte) ([]byte, error) {
	return c.send(method, path, "application/octet-stream", body)
}

func (c *client) send(method, path, kind string, body []byte) ([]byte, error) {
	var last error
	for try := 0; try < 5; try++ {
		if try > 0 {
			time.Sleep(time.Duration(1<<try) * time.Second)
		}
		req, err := http.NewRequest(method, strings.TrimRight(c.cfg.Server, "/")+"/agent/v1"+path, bytes.NewReader(body))
		if err != nil {
			return nil, err
		}
		req.Header.Set("Authorization", "Bearer "+c.cfg.Token)
		req.Header.Set("Content-Type", kind)
		res, err := c.http.Do(req)
		if err != nil {
			last = err
			continue
		}
		b, err := io.ReadAll(io.LimitReader(res.Body, 2<<30))
		res.Body.Close()
		if err != nil || res.StatusCode >= 500 || res.StatusCode == 429 {
			last = fmt.Errorf("server answered %s", res.Status)
			continue
		}
		if res.StatusCode >= 300 {
			return nil, fmt.Errorf("server answered %s: %s", res.Status, strings.TrimSpace(string(b)))
		}
		return b, nil
	}
	return nil, last
}

func (c *client) json(method, path string, in, out any) error {
	b, err := json.Marshal(in)
	if err != nil {
		return err
	}
	r, err := c.send(method, path, "application/json", b)
	if err != nil || out == nil {
		return err
	}
	return json.Unmarshal(r, out)
}

func describe(vols []Volume) map[string]any {
	host, _ := os.Hostname()
	return map[string]any{"host": host, "os": osName(), "arch": runtime.GOARCH, "version": version, "volumes": vols}
}

func pick(all []Volume, want []string) ([]Volume, error) {
	if len(want) == 0 {
		return nil, errors.New("no volumes are chosen for this agent; choose them in the console")
	}
	var out []Volume
	for _, w := range want {
		ok := false
		for _, v := range all {
			if v.ID == w || strings.EqualFold(v.Name, w) {
				out, ok = append(out, v), true
				break
			}
		}
		if !ok {
			return nil, fmt.Errorf("volume %s was not found", w)
		}
	}
	return out, nil
}

func (c *client) backup(want []string) (err error) {
	all, err := listVolumes()
	if err != nil {
		return err
	}
	vols, err := pick(all, want)
	if err != nil {
		return err
	}
	snap, err := takeSnapshot(vols)
	if err != nil {
		return fmt.Errorf("could not take a snapshot: %w", err)
	}
	defer func() {
		if e := snap.Close(); e != nil {
			log.Printf("Could not remove the snapshot: %v", e)
		}
	}()
	var start struct {
		Run     int
		Block   int64
		Volumes []struct{ Known bool }
	}
	if err = c.json("POST", "/begin", describe(vols), &start); err != nil {
		return err
	}
	run := "/runs/" + strconv.Itoa(start.Run)
	defer func() {
		end := map[string]string{"error": "", "consistency": snap.Consistency()}
		if err != nil {
			end["error"] = err.Error()
		}
		if e := c.json("POST", run+"/finish", end, nil); e != nil && err == nil {
			err = e
		}
	}()
	for i, v := range vols {
		base := fmt.Sprintf("%s/volumes/%d", run, i)
		var old []byte
		if start.Volumes[i].Known {
			if old, err = c.do("GET", base+"/sums", nil); err != nil {
				return err
			}
		}
		r, cl, e := snap.Open(v)
		if e != nil {
			return fmt.Errorf("%s: %w", v.Name, e)
		}
		sums, sent, e := scan(r, v.Size, start.Block, old, func(n int64, b []byte) error {
			_, e := c.do("PUT", fmt.Sprintf("%s/blocks/%d", base, n), b)
			return e
		})
		cl.Close()
		if e != nil {
			return fmt.Errorf("%s: %w", v.Name, e)
		}
		if _, err = c.do("PUT", base+"/sums", sums); err != nil {
			return err
		}
		log.Printf("%s: sent %d MB of %d MB", v.Name, sent>>20, v.Size>>20)
	}
	return nil
}

// scan hashes a volume and calls send for each block whose hash is not in old.
func scan(r io.ReaderAt, size, block int64, old []byte, send func(int64, []byte) error) ([]byte, int64, error) {
	if block <= 0 || block > 16<<20 {
		return nil, 0, errors.New("the server asked for an invalid block size")
	}
	count := (size + block - 1) / block
	sums := make([]byte, count*32)
	var (
		wg    sync.WaitGroup
		mu    sync.Mutex
		first error
		sent  int64
		next  int64
	)
	fail := func(e error) {
		mu.Lock()
		if first == nil {
			first = e
		}
		mu.Unlock()
	}
	for w := 0; w < 4; w++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			buf := make([]byte, block)
			zero := make([]byte, block)
			for {
				mu.Lock()
				n := next
				next++
				stop := first != nil
				mu.Unlock()
				if stop || n >= count {
					return
				}
				b := buf[:min(block, size-n*block)]
				if k, e := r.ReadAt(b, n*block); k < len(b) {
					fail(fmt.Errorf("read failed at block %d: %w", n, e))
					return
				}
				if bytes.Equal(b, zero[:len(b)]) {
					continue // an all-zero hash marks a hole
				}
				h := sha256.Sum256(b)
				copy(sums[n*32:], h[:])
				if int64(len(old)) == count*32 && bytes.Equal(old[n*32:n*32+32], h[:]) {
					continue
				}
				if e := send(n, b); e != nil {
					fail(e)
					return
				}
				mu.Lock()
				sent += int64(len(b))
				mu.Unlock()
			}
		}()
	}
	wg.Wait()
	return sums, sent, first
}

func (c *client) restore(point string, vol int, target string) error {
	var pts []struct {
		ID      string
		Volumes []struct {
			Label    string
			Capacity int64
		}
	}
	if err := c.json("GET", "/points", nil, &pts); err != nil {
		return err
	}
	for _, p := range pts {
		if p.ID != point {
			continue
		}
		if vol < 0 || vol >= len(p.Volumes) {
			return errors.New("that restore point has no such volume")
		}
		v := p.Volumes[vol]
		fmt.Printf("This ERASES %s and replaces it with %s from %s.\nType the target name again to go on: ", target, v.Label, point)
		line, _ := bufio.NewReader(os.Stdin).ReadString('\n')
		if strings.TrimSpace(line) != target {
			return errors.New("cancelled; nothing was changed")
		}
		w, size, cl, err := openTarget(target)
		if err != nil {
			return err
		}
		defer cl.Close()
		if size < v.Capacity {
			return fmt.Errorf("%s is too small (%d of %d bytes)", target, size, v.Capacity)
		}
		return fill(w, v.Capacity, func(n int64) ([]byte, error) {
			return c.do("GET", fmt.Sprintf("/points/%s/volumes/%d/blocks/%d", point, vol, n), nil)
		})
	}
	return errors.New("restore point not found")
}

func fill(w io.WriterAt, size int64, get func(int64) ([]byte, error)) error {
	const block = 1 << 20
	count := (size + block - 1) / block
	zero := make([]byte, block)
	for n := int64(0); n < count; n++ {
		want := min(block, size-n*block)
		b, err := get(n)
		if err != nil {
			return err
		}
		if len(b) == 0 {
			b = zero[:want]
		}
		if int64(len(b)) != want {
			return fmt.Errorf("block %d has the wrong size", n)
		}
		if _, err := w.WriteAt(b, n*block); err != nil {
			return err
		}
		if n%1024 == 0 {
			log.Printf("%d%%", n*100/count)
		}
	}
	if s, ok := w.(interface{ Sync() error }); ok {
		return s.Sync()
	}
	return nil
}

func loadConfig(path string) (Config, error) {
	var c Config
	b, err := os.ReadFile(filepath.Clean(path))
	if err != nil {
		return c, fmt.Errorf("not enrolled yet: %w", err)
	}
	return c, json.Unmarshal(b, &c)
}

func usage() {
	fmt.Fprint(os.Stderr, `vmbackup-agent `+version+`

  enroll  -server https://backup:8443 -fingerprint SHA256   save settings (reads the token from standard input)
  volumes                                                   list volumes that can be backed up
  run                                                       wait for the server's schedule (use as a service)
  backup  VOLUME...                                         back up now
  points                                                    list this machine's restore points
  restore -point ID -volume N -target DEVICE                overwrite a volume from a restore point
`)
	os.Exit(2)
}

func main() {
	log.SetFlags(log.LstdFlags)
	if len(os.Args) < 2 {
		usage()
	}
	if err := command(os.Args[1], os.Args[2:]); err != nil {
		log.Fatalf("Error: %v", err)
	}
}

func command(name string, args []string) error {
	fs := flag.NewFlagSet(name, flag.ExitOnError)
	conf := fs.String("config", configPath(), "settings file")
	server := fs.String("server", "", "server address")
	pin := fs.String("fingerprint", "", "server certificate SHA-256")
	point := fs.String("point", "", "restore point")
	vol := fs.Int("volume", 0, "volume number")
	target := fs.String("target", "", "device to overwrite")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if name == "enroll" {
		fmt.Print("Agent token: ")
		line, _ := bufio.NewReader(os.Stdin).ReadString('\n')
		cfg := Config{*server, *pin, strings.TrimSpace(line)}
		c, err := newClient(cfg)
		if err != nil {
			return err
		}
		vols, err := listVolumes()
		if err != nil {
			return err
		}
		if err := c.json("POST", "/poll?hello=1", describe(vols), nil); err != nil {
			return err
		}
		b, _ := json.MarshalIndent(cfg, "", " ")
		if err := os.MkdirAll(filepath.Dir(*conf), 0o700); err != nil {
			return err
		}
		if err := os.WriteFile(*conf, b, 0o600); err != nil {
			return err
		}
		if err := protect(*conf); err != nil {
			return err
		}
		fmt.Println("Enrolled. Choose this machine's volumes in the console.")
		return nil
	}
	if name == "volumes" {
		vols, err := listVolumes()
		for _, v := range vols {
			fmt.Printf("%-40s %-24s %-8s %6d GB\n", v.ID, v.Name, v.FS, v.Size>>30)
		}
		return err
	}
	cfg, err := loadConfig(*conf)
	if err != nil {
		return err
	}
	c, err := newClient(cfg)
	if err != nil {
		return err
	}
	switch name {
	case "backup":
		return c.backup(fs.Args())
	case "restore":
		return c.restore(*point, *vol, *target)
	case "points":
		b, err := c.do("GET", "/points", nil)
		fmt.Println(string(b))
		return err
	case "run":
		log.Printf("vmbackup-agent %s is waiting for %s", version, cfg.Server)
		return serve(func(stop <-chan struct{}) { c.loop(stop) })
	}
	usage()
	return nil
}

func (c *client) loop(stop <-chan struct{}) {
	for {
		vols, err := listVolumes()
		if err == nil {
			var r struct {
				Backup  bool
				Volumes []string
			}
			if err = c.json("POST", "/poll", describe(vols), &r); err == nil && r.Backup {
				log.Print("Backup started")
				if err = c.backup(r.Volumes); err == nil {
					log.Print("Backup finished")
				}
			}
		}
		if err != nil {
			log.Printf("Error: %v", err)
		}
		select {
		case <-stop:
			return
		case <-time.After(time.Minute):
		}
	}
}
