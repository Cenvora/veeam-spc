//go:build windows

package vspc

import "syscall"

const defaultLibName = "veeam_spc.dll"

func openLibrary(path string) (uintptr, error) {
	h, err := syscall.LoadLibrary(path)
	return uintptr(h), err
}
