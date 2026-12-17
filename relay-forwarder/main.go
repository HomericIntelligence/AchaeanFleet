// Command relay-forwarder is the guest-side forwarder of the Hephaestus
// isolation lane relay (AchaeanFleet #850, Hephaestus #3923 increment 2).
//
// It listens on a fixed loopback address inside the guest, forwards every
// request to the host relay's unix socket, and injects the per-run token as
// the Authorization header. The guest never sees the provider credential;
// the credential stays host-side in the relay.
//
// The loopback interface is brought up best-effort before the listener
// starts: under a network namespace where lo is down (podman
// --network=none), 127.0.0.1 cannot be served until lo is up. The call is
// idempotent — the flags are read first and only the UP bit is added — and
// a permission denial is logged and skipped. Runtimes that pre-up lo
// (enroot --net, verified on the m1p cluster) need nothing from this
// binary.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"
)

// version is the forwarder release version. The release pipeline records it
// together with the image digest.
const version = "0.1.0"

func main() {
	listen := flag.String("listen", "127.0.0.1:8080", "loopback address the forwarder serves")
	socket := flag.String("socket", "", "host relay unix socket path mounted into the guest")
	tokenFile := flag.String("token-file", "", "path of the per-run token file")
	showVersion := flag.Bool("version", false, "print the version and exit")
	flag.Parse()

	if *showVersion {
		fmt.Println("relay-forwarder " + version)
		return
	}
	if *socket == "" || *tokenFile == "" {
		log.Fatal("relay-forwarder: -socket and -token-file are required")
	}

	token, err := readToken(*tokenFile)
	if err != nil {
		log.Fatalf("relay-forwarder: %v", err)
	}

	if err := bringUpLoopback(); err != nil {
		log.Printf("relay-forwarder: loopback bring-up skipped: %v", err)
	}

	srv := &http.Server{
		Addr:              *listen,
		Handler:           newForwardHandler(*socket, token),
		ReadHeaderTimeout: 10 * time.Second,
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	go func() {
		<-ctx.Done()
		shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = srv.Shutdown(shutdownCtx)
	}()

	log.Printf("relay-forwarder: listening on %s", *listen)
	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatalf("relay-forwarder: serve: %v", err)
	}
}

// readToken returns the trimmed per-run token stored at path.
func readToken(path string) (string, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return "", fmt.Errorf("read token file: %w", err)
	}
	token := strings.TrimSpace(string(data))
	if token == "" {
		return "", errors.New("token file is empty")
	}
	return token, nil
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
