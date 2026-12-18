package main

import (
	"bytes"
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
	"time"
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

// TestRunVersionFlag prints the version and exits cleanly.
func TestRunVersionFlag(t *testing.T) {
	var stdout, stderr bytes.Buffer
	code := run([]string{"--version"}, strings.NewReader(""), &stdout, &stderr)
	if code != 0 {
		t.Errorf("exit code = %d, want 0", code)
	}
	if strings.TrimSpace(stdout.String()) != "relay-forwarder "+version {
		t.Errorf("stdout = %q, want version line", stdout.String())
	}
}

// TestRunRequiresSocketTokenAndCommand covers the required argv elements.
func TestRunRequiresSocketTokenAndCommand(t *testing.T) {
	cases := []struct {
		name string
		args []string
	}{
		{"missing socket", []string{"--token", "tok", "--", "true"}},
		{"missing token", []string{"--socket", "/tmp/x.sock", "--", "true"}},
		{"missing command", []string{"--socket", "/tmp/x.sock", "--token", "tok"}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			var stdout, stderr bytes.Buffer
			code := run(tc.args, strings.NewReader(""), &stdout, &stderr)
			if code != 2 {
				t.Errorf("exit code = %d, want 2", code)
			}
			if !strings.Contains(stderr.String(), "required") {
				t.Errorf("stderr = %q, want required message", stderr.String())
			}
		})
	}
}

// TestRunRejectsWhitespaceToken keeps the token a single argv-safe value.
func TestRunRejectsWhitespaceToken(t *testing.T) {
	var stdout, stderr bytes.Buffer
	code := run(
		[]string{"--socket", "/tmp/x.sock", "--token", "bad token", "--", "true"},
		strings.NewReader(""), &stdout, &stderr,
	)
	if code != 2 {
		t.Errorf("exit code = %d, want 2", code)
	}
}

// TestRunBringUpLoopbackFatal fails when --bring-up-lo cannot bring lo up.
func TestRunBringUpLoopbackFatal(t *testing.T) {
	original := bringUpLoopbackFunc
	bringUpLoopbackFunc = func() error { return errors.New("permission denied") }
	defer func() { bringUpLoopbackFunc = original }()

	var stdout, stderr bytes.Buffer
	code := run(
		[]string{
			"--listen", "127.0.0.1:0", "--socket", "/tmp/x.sock", "--token", "tok",
			"--bring-up-lo", "--", "sh", "-c", "echo should-not-run",
		},
		strings.NewReader(""), &stdout, &stderr,
	)
	if code != 1 {
		t.Errorf("exit code = %d, want 1", code)
	}
	if !strings.Contains(stderr.String(), "loopback bring-up failed") {
		t.Errorf("stderr = %q, want fatal bring-up message", stderr.String())
	}
	if strings.Contains(stdout.String(), "should-not-run") {
		t.Errorf("child ran after a failed bring-up: stdout = %q", stdout.String())
	}
}

// TestRunSkipsLoopbackWithoutFlag leaves lo untouched unless asked.
func TestRunSkipsLoopbackWithoutFlag(t *testing.T) {
	original := bringUpLoopbackFunc
	bringUpLoopbackFunc = func() error { return errors.New("must not be called") }
	defer func() { bringUpLoopbackFunc = original }()

	var stdout, stderr bytes.Buffer
	code := run(
		[]string{"--listen", "127.0.0.1:0", "--socket", "/tmp/x.sock", "--token", "tok", "--", "sh", "-c", "exit 0"},
		strings.NewReader(""), &stdout, &stderr,
	)
	if code != 0 {
		t.Errorf("exit code = %d, want 0 (stderr=%q)", code, stderr.String())
	}
}

// TestRunPropagatesChildExitCode makes the forwarder exit with the command.
func TestRunPropagatesChildExitCode(t *testing.T) {
	var stdout, stderr bytes.Buffer
	code := run(
		[]string{"--listen", "127.0.0.1:0", "--socket", "/tmp/x.sock", "--token", "tok", "--", "sh", "-c", "exit 7"},
		strings.NewReader(""), &stdout, &stderr,
	)
	if code != 7 {
		t.Errorf("exit code = %d, want 7", code)
	}
}

// shortSocketPath keeps unix socket paths under the platform limit.
func shortSocketPath(t *testing.T, name string) string {
	t.Helper()
	path := filepath.Join(os.TempDir(), fmt.Sprintf("rf-%s-%d.sock", name, os.Getpid()))
	t.Cleanup(func() { os.Remove(path) })
	return path
}

// TestRunServesProxyAndRunsCommand runs the whole entrypoint: the fake relay
// observes the injected token while the child command runs, and the child's
// output reaches the forwarder stdout.
func TestRunServesProxyAndRunsCommand(t *testing.T) {
	socketPath := shortSocketPath(t, "entry")
	listener, err := net.Listen("unix", socketPath)
	if err != nil {
		t.Fatalf("listen unix: %v", err)
	}
	var gotAuth string
	relay := &http.Server{
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			gotAuth = r.Header.Get("Authorization")
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte("relay-ok"))
		}),
	}
	go func() { _ = relay.Serve(listener) }()
	defer func() {
		relay.Close()
		listener.Close()
	}()

	probe, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("probe port: %v", err)
	}
	addr := probe.Addr().String()
	probe.Close()

	var stdout, stderr bytes.Buffer
	done := make(chan int, 1)
	go func() {
		done <- run(
			[]string{
				"--listen", addr, "--socket", socketPath, "--token", "run-token-777",
				"--", "sh", "-c", "echo child-out; sleep 0.5",
			},
			strings.NewReader(""), &stdout, &stderr,
		)
	}()

	client := &http.Client{Timeout: 2 * time.Second}
	deadline := time.Now().Add(3 * time.Second)
	var resp *http.Response
	for {
		req, reqErr := http.NewRequest(http.MethodPost, "http://"+addr+"/v1/ping", strings.NewReader("hi"))
		if reqErr == nil {
			req.Header.Set("Authorization", "Bearer dummy")
			r, doErr := client.Do(req)
			if doErr == nil {
				resp = r
				break
			}
		}
		if time.Now().After(deadline) {
			t.Fatal("forwarder listener did not come up")
		}
		time.Sleep(20 * time.Millisecond)
	}
	body, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK || string(body) != "relay-ok" {
		t.Errorf("proxied response = %d %q, want 200 relay-ok", resp.StatusCode, string(body))
	}
	if gotAuth != "Bearer run-token-777" {
		t.Errorf("relay saw Authorization = %q, want injected run token", gotAuth)
	}
	select {
	case code := <-done:
		if code != 0 {
			t.Errorf("exit code = %d, want 0 (stderr=%q)", code, stderr.String())
		}
	case <-time.After(5 * time.Second):
		t.Fatal("forwarder did not exit after the child finished")
	}
	if !strings.Contains(stdout.String(), "child-out") {
		t.Errorf("stdout = %q, want child output", stdout.String())
	}
}

// TestBringUpLoopbackBestEffort guards the ioctl path against panics and
// malformed errors. Off-privilege runs may be denied the flag change; any
// error is tolerated here because the fatal policy lives in run().
func TestBringUpLoopbackBestEffort(t *testing.T) {
	defer func() {
		if r := recover(); r != nil {
			t.Fatalf("bringUpLoopback panicked: %v", r)
		}
	}()
	if err := bringUpLoopback(); err != nil {
		t.Logf("loopback bring-up (expected off-privilege): %v", err)
	}
}
