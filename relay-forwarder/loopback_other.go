//go:build !linux

package main

import "errors"

// bringUpLoopback is unavailable outside Linux. The isolation lane guests
// are Linux; development hosts only need the binary to build and run its
// listener logic. The error marks the capability as unavailable and the
// caller logs it as a best-effort skip.
func bringUpLoopback() error {
	return errors.New("loopback bring-up is only implemented on Linux")
}
