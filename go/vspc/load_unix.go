//go:build darwin || linux || freebsd

package vspc

import (
	"runtime"

	"github.com/ebitengine/purego"
)

var defaultLibName = map[bool]string{true: "libveeam_spc.dylib", false: "libveeam_spc.so"}[runtime.GOOS == "darwin"]

func openLibrary(path string) (uintptr, error) {
	return purego.Dlopen(path, purego.RTLD_NOW|purego.RTLD_GLOBAL)
}
