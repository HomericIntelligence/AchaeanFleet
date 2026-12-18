//go:build !linux

package main

import "errors"

// bringUpLoopback is unavailable outside Linux. The isolation lane guests
// are Linux; development hosts only need the binary to build and run its
// listener logic. The error marks the capability as unavailable; the
// caller decides whether the failure is fatal.
func bringUpLoopback() error {
	return errors.New("loopback bring-up is only implemented on Linux")
}
