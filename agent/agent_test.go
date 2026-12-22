package main

import (
	"bytes"
	"crypto/rand"
	"crypto/sha256"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
)

func TestScanSendsOnlyChanges(t *testing.T) {
	const block = 1 << 20
	data := make([]byte, 5*block+512)
	_, _ = rand.Read(data[:2*block])
	_, _ = rand.Read(data[4*block:])
	var mu sync.Mutex
	got := map[int64]bool{}
	send := func(n int64, b []byte) error {
		mu.Lock()
		defer mu.Unlock()
		if !bytes.Equal(b, data[n*block:n*block+int64(len(b))]) {
			t.Errorf("block %d differs", n)
		}
		got[n] = true
		return nil
	}
	sums, sent, err := scan(bytes.NewReader(data), int64(len(data)), block, nil, send)
	if err != nil || len(got) != 4 || sent != 3*block+512 {
		t.Fatal(err, got, sent)
	}
	got = map[int64]bool{}
	data[4*block+9] ^= 1
	if _, _, err = scan(bytes.NewReader(data), int64(len(data)), block, sums, send); err != nil || len(got) != 1 || !got[4] {
		t.Fatal(err, got)
	}
}

func TestPinning(t *testing.T) {
	s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { _, _ = w.Write([]byte("{}")) }))
	defer s.Close()
	good := sha256.Sum256(s.Certificate().Raw)
	c, err := newClient(Config{s.URL, hexOf(good[:]), "x"})
	if err != nil {
		t.Fatal(err)
	}
	c.http.Transport.(*http.Transport).Proxy = nil
	if _, err := c.do("GET", "/x", nil); err != nil {
		t.Fatal(err)
	}
	good[0] ^= 1
	c, _ = newClient(Config{s.URL, hexOf(good[:]), "x"})
	if r, err := c.http.Get(s.URL); err == nil {
		r.Body.Close()
		t.Fatal("a wrong certificate was accepted")
	}
	if _, err := newClient(Config{"http://x", hexOf(good[:]), "x"}); err == nil {
		t.Fatal("plain http was accepted")
	}
}

func hexOf(b []byte) string {
	const d = "0123456789abcdef"
	var o []byte
	for _, c := range b {
		o = append(o, d[c>>4], d[c&15])
	}
	return string(o)
}
