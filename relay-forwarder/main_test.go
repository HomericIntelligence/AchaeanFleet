package main

import (
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// TestForwardHandlerInjectsTokenAndProxies runs the real proxy path: a fake
// relay listens on a unix socket, the forward handler proxies a request to
// it, and the relay observes the injected token, the replaced guest header,
// and the forwarded body.
func TestForwardHandlerInjectsTokenAndProxies(t *testing.T) {
	// macOS caps unix socket paths near 104 characters; t.TempDir() paths
	// exceed it. A short path under the system temp dir works everywhere.
	socketPath := filepath.Join(os.TempDir(), fmt.Sprintf("rf-test-%d.sock", os.Getpid()))
	listener, err := net.Listen("unix", socketPath)
	if err != nil {
		t.Fatalf("listen unix: %v", err)
	}
	defer func() {
		listener.Close()
		os.Remove(socketPath)
	}()

	var gotAuth, gotBody, gotPath string
	relay := &http.Server{
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			gotAuth = r.Header.Get("Authorization")
			gotPath = r.URL.Path
			body, readErr := io.ReadAll(r.Body)
			if readErr != nil {
				t.Errorf("relay read body: %v", readErr)
			}
			gotBody = string(body)
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte("relay-ok"))
		}),
	}
	go func() {
		_ = relay.Serve(listener)
	}()
	defer relay.Close()

	front := httptest.NewServer(newForwardHandler(socketPath, "run-token-123"))
	defer front.Close()

	req, err := http.NewRequest(
		http.MethodPost, front.URL+"/v1/chat/completions", strings.NewReader("hello relay"),
	)
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	// A guest-supplied Authorization header must be replaced, not forwarded.
	req.Header.Set("Authorization", "Bearer guest-intruder")
	resp, err := front.Client().Do(req)
	if err != nil {
		t.Fatalf("request forward: %v", err)
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(resp.Body)
	if err != nil {
		t.Fatalf("read response: %v", err)
	}

	if resp.StatusCode != http.StatusOK {
		t.Errorf("status = %d, want 200", resp.StatusCode)
	}
	if string(body) != "relay-ok" {
		t.Errorf("body = %q, want %q", body, "relay-ok")
	}
	if gotAuth != "Bearer run-token-123" {
		t.Errorf("relay saw Authorization = %q, want %q", gotAuth, "Bearer run-token-123")
	}
	if gotPath != "/v1/chat/completions" {
		t.Errorf("relay saw path = %q, want %q", gotPath, "/v1/chat/completions")
	}
	if gotBody != "hello relay" {
		t.Errorf("relay saw body = %q, want %q", gotBody, "hello relay")
	}
}

// TestForwardHandlerRelayUnavailableReturnsBadGateway covers the failure
// path: when the relay socket is absent, the guest gets a clean 502.
func TestForwardHandlerRelayUnavailableReturnsBadGateway(t *testing.T) {
	missing := filepath.Join(t.TempDir(), "absent.sock")
	front := httptest.NewServer(newForwardHandler(missing, "run-token-123"))
	defer front.Close()

	resp, err := front.Client().Post(front.URL+"/v1/x", "text/plain", strings.NewReader("x"))
	if err != nil {
		t.Fatalf("request: %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusBadGateway {
		t.Errorf("status = %d, want 502", resp.StatusCode)
	}
}

func TestReadTokenTrimsAndRejectsEmpty(t *testing.T) {
	dir := t.TempDir()
	tokenPath := filepath.Join(dir, "token")
	if err := os.WriteFile(tokenPath, []byte("  run-token-456\n"), 0o600); err != nil {
		t.Fatalf("write token: %v", err)
	}
	token, err := readToken(tokenPath)
	if err != nil {
		t.Fatalf("readToken: %v", err)
	}
	if token != "run-token-456" {
		t.Errorf("token = %q, want %q", token, "run-token-456")
	}

	emptyPath := filepath.Join(dir, "empty")
	if err := os.WriteFile(emptyPath, []byte("  \n"), 0o600); err != nil {
		t.Fatalf("write empty: %v", err)
	}
	if _, err := readToken(emptyPath); err == nil {
		t.Error("empty token file accepted, want error")
	}

	if _, err := readToken(filepath.Join(dir, "absent")); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("absent token file error = %v, want os.ErrNotExist", err)
	}
}

// TestBringUpLoopbackBestEffort guards the ioctl path against panics and
// malformed errors. Off-privilege runs may be denied the flag change; the
// binary treats that as best-effort, so any error is tolerated here.
func TestBringUpLoopbackBestEffort(t *testing.T) {
	defer func() {
		if r := recover(); r != nil {
			t.Fatalf("bringUpLoopback panicked: %v", r)
		}
	}()
	if err := bringUpLoopback(); err != nil {
		t.Logf("loopback bring-up best-effort (expected off-privilege): %v", err)
	}
}
