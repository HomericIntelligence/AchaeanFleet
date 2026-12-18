// Command relay-forwarder is the guest-side entrypoint of the Hephaestus
// isolation lane relay (AchaeanFleet #850, Hephaestus #3923 increment 2).
//
// It is the guest container entrypoint. It listens on a fixed loopback
// address inside the guest, forwards every request to the host relay's
// unix socket with the per-run token in the Authorization header, and runs
// the guest command behind a "--" terminator with the same process
// contract: the child inherits stdin, stdout, and stderr, the forwarder
// forwards termination signals to it, and the forwarder exits with the
// child's exit status. The guest never sees the provider credential; the
// credential stays host-side in the relay.
//
// With --bring-up-lo the forwarder brings the loopback interface up before
// it serves: under a network namespace where lo is down (podman
// --network=none), 127.0.0.1 cannot be served until lo is up. A failed
// bring-up is fatal and the guest command never starts. Without the flag
// the call is skipped: runtimes that pre-up lo (enroot --net, verified on
// the m1p cluster) need nothing from this binary.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httputil"
	"os"
	"os/exec"
	"os/signal"
	"strings"
	"syscall"
	"time"
)

// version is the forwarder release version. The release pipeline records it
// together with the image digest.
const version = "0.2.0"

// bringUpLoopbackFunc is the loopback bring-up seam. Tests replace it.
var bringUpLoopbackFunc = bringUpLoopback

func main() {
	os.Exit(run(os.Args[1:], os.Stdin, os.Stdout, os.Stderr))
}

// run parses the argv contract, starts the listener, and runs the guest
// command. It returns the forwarder exit code.
func run(args []string, stdin io.Reader, stdout, stderr io.Writer) int {
	flags := flag.NewFlagSet("relay-forwarder", flag.ContinueOnError)
	flags.SetOutput(stderr)
	listen := flags.String("listen", "127.0.0.1:8080", "loopback address the forwarder serves")
	socket := flags.String("socket", "", "host relay unix socket path mounted into the guest")
	token := flags.String("token", "", "per-run token injected as the Authorization header")
	bringUpLo := flags.Bool("bring-up-lo", false, "bring the loopback interface up before serving")
	showVersion := flags.Bool("version", false, "print the version and exit")
	if err := flags.Parse(args); err != nil {
		return 2
	}
	if *showVersion {
		fmt.Fprintln(stdout, "relay-forwarder "+version)
		return 0
	}
	command := flags.Args()
	if *socket == "" || *token == "" || len(command) == 0 {
		fmt.Fprintln(stderr, "relay-forwarder: --socket, --token, and -- <command> are required")
		return 2
	}
	if strings.ContainsAny(*token, " \t\r\n") {
		fmt.Fprintln(stderr, "relay-forwarder: --token must not contain whitespace")
		return 2
	}
	if strings.ContainsAny(*socket, "\r\n") {
		fmt.Fprintln(stderr, "relay-forwarder: --socket must not contain line breaks")
		return 2
	}
	if *bringUpLo {
		if err := bringUpLoopbackFunc(); err != nil {
			fmt.Fprintf(stderr, "relay-forwarder: loopback bring-up failed: %v\n", err)
			return 1
		}
	}
	listener, err := net.Listen("tcp", *listen)
	if err != nil {
		fmt.Fprintf(stderr, "relay-forwarder: listen on %s: %v\n", *listen, err)
		return 1
	}
	srv := &http.Server{
		Handler:           newForwardHandler(*socket, *token),
		ReadHeaderTimeout: 10 * time.Second,
	}
	go func() {
		if serveErr := srv.Serve(listener); serveErr != nil && !errors.Is(serveErr, http.ErrServerClosed) {
			fmt.Fprintf(stderr, "relay-forwarder: serve: %v\n", serveErr)
		}
	}()

	child := exec.Command(command[0], command[1:]...)
	child.Stdin = stdin
	child.Stdout = stdout
	child.Stderr = stderr
	if err := child.Start(); err != nil {
		_ = srv.Close()
		fmt.Fprintf(stderr, "relay-forwarder: start command: %v\n", err)
		return 127
	}
	// Forward termination signals to the child; the forwarder lives until
	// the child exits.
	signals := make(chan os.Signal, 4)
	signal.Notify(signals, syscall.SIGINT, syscall.SIGTERM)
	done := make(chan struct{})
	go func() {
		for {
			select {
			case sig := <-signals:
				_ = child.Process.Signal(sig)
			case <-done:
				return
			}
		}
	}()
	waitErr := child.Wait()
	close(done)
	signal.Stop(signals)
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_ = srv.Shutdown(shutdownCtx)
	return exitCode(waitErr)
}

// exitCode maps a child Wait error to the forwarder exit status.
func exitCode(err error) int {
	if err == nil {
		return 0
	}
	var exitErr *exec.ExitError
	if errors.As(err, &exitErr) {
		if status, ok := exitErr.Sys().(syscall.WaitStatus); ok {
			if status.Signaled() {
				return 128 + int(status.Signal())
			}
			return status.ExitStatus()
		}
		return exitErr.ExitCode()
	}
	return 1
}

// newForwardHandler returns the handler that proxies requests to the relay
// unix socket and replaces the Authorization header with the per-run token.
// An Authorization header that arrives from the guest is replaced, never
// forwarded.
func newForwardHandler(socketPath, token string) http.Handler {
	proxy := &httputil.ReverseProxy{
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				var d net.Dialer
				return d.DialContext(ctx, "unix", socketPath)
			},
		},
		Director: func(req *http.Request) {
			req.URL.Scheme = "http"
			req.URL.Host = "relay.local"
			req.Header.Set("Authorization", "Bearer "+token)
		},
		ErrorHandler: func(w http.ResponseWriter, _ *http.Request, _ error) {
			http.Error(w, "relay unavailable", http.StatusBadGateway)
		},
	}
	return proxy
}
