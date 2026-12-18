//go:build linux

package main

import (
	"fmt"
	"unsafe"

	"golang.org/x/sys/unix"
)

// bringUpLoopback sets IFF_UP on the loopback interface. It is idempotent:
// the current flags are read first and only the UP bit is added, so an
// already-up interface is left unchanged. A permission denial is returned
// as an error; the caller decides whether the failure is fatal.
func bringUpLoopback() error {
	fd, err := unix.Socket(unix.AF_INET, unix.SOCK_DGRAM, 0)
	if err != nil {
		return fmt.Errorf("open ioctl socket: %w", err)
	}
	defer unix.Close(fd)

	ifr, err := unix.NewIfreq("lo")
	if err != nil {
		return fmt.Errorf("build loopback ifreq: %w", err)
	}
	_, _, errno := unix.Syscall(
		unix.SYS_IOCTL, uintptr(fd), uintptr(unix.SIOCGIFFLAGS),
		uintptr(unsafe.Pointer(ifr)),
	)
	if errno != 0 {
		return fmt.Errorf("read loopback flags: %w", errno)
	}
	flags := ifr.Uint16()
	ifr.SetUint16(flags | unix.IFF_UP)
	_, _, errno = unix.Syscall(
		unix.SYS_IOCTL, uintptr(fd), uintptr(unix.SIOCSIFFLAGS),
		uintptr(unsafe.Pointer(ifr)),
	)
	if errno != 0 {
		return fmt.Errorf("set loopback UP: %w", errno)
	}
	return nil
}
