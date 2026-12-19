// Package vspc is a client for the VSPC REST API.
//
// It is a thin wrapper over the shared Rust core (the same one the Python
// package uses), loaded at run time without cgo. Operations are called by
// typed methods named after their OpenAPI operation ids, with request and
// response types in the models package:
//
//	c, err := vspc.Connect(ctx, vspc.Config{BaseURL: "https://vspc:1280", Username: u, Password: p})
//	companies, err := c.GetCompaniesAll(ctx, nil)
//	fmt.Println(*companies[0].Name)
//
// Call, CallInto and CallAll run any operation by id (the Op* constants) with
// untyped parameters and raw JSON, for operations newer than this build.
//
// The library is looked up in VEEAM_SPC_LIB, then next to the executable, then
// on the system's library search path.
package vspc

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sync"
	"time"
	"unsafe"

	"github.com/ebitengine/purego"
)

// Params holds path, query and header parameters by name (OpenAPI or snake_case).
type Params map[string]any

// Config describes one VSPC server and the account to log in with.
type Config struct {
	BaseURL  string // e.g. https://vspc.example.com:1280
	Username string
	Password string
	// APIKey logs in with a VSPC API key instead of Username and Password.
	APIKey string
	// APIVersion such as "3.6.1". Empty maps the server's release to the API it speaks.
	APIVersion string
	// InsecureSkipVerify disables TLS certificate checks (VSPC's default cert is self-signed).
	InsecureSkipVerify bool
	// CAPEM is extra PEM CA certificate(s) to trust, e.g. the VSPC server's own.
	CAPEM   string
	Timeout time.Duration // per request; zero means 30s
	// FollowRedirects lets the client follow HTTP redirects. The default (false)
	// refuses them, so a redirect cannot send requests to a host you did not name.
	FollowRedirects bool
	// MaxResponseBytes caps each response body. Zero means 16 MiB; negative means no limit.
	MaxResponseBytes int64
	// OnSpecMismatch is called when a typed method's response has a value of a
	// different type than the API spec says (that field is left empty or zero
	// and the rest of the response still decodes). It reports the first such
	// field per response. nil logs a warning with slog.
	OnSpecMismatch func(op string, err error)
}

// Error is any failure reported by the core. Kind is one of api, auth,
// session (rejected even after a fresh login), not_in_version, unsupported,
// argument, transport or other.
type Error struct {
	Kind    string `json:"kind"`
	Message string `json:"message"`
	Status  int    `json:"status,omitempty"` // HTTP status, when there was a response
	Code    string `json:"code,omitempty"`   // VSPC errorCode for kind "api"; "timeout" for a request that timed out; "version_detection" when the server version could not be read
}

func (e *Error) Error() string { return e.Message }

var lib struct {
	once       sync.Once
	err        error
	free       func(*byte)
	info       func() *byte
	connect    func(string) *byte
	call       func(uint64, string, string, string) *byte
	callAll    func(uint64, string, string) *byte
	logout     func(uint64) *byte
	closeCli   func(uint64)
	detectREST func(string, string, string) *byte
	supports   func(string, string, string) *byte
}

func load() error {
	lib.once.Do(func() {
		var candidates []string
		if p := os.Getenv("VEEAM_SPC_LIB"); p != "" {
			candidates = append(candidates, p)
		}
		if exe, err := os.Executable(); err == nil {
			candidates = append(candidates, filepath.Join(filepath.Dir(exe), defaultLibName))
		}
		candidates = append(candidates, defaultLibName)
		var h uintptr
		for _, c := range candidates {
			if h, lib.err = openLibrary(c); lib.err == nil {
				break
			}
		}
		if lib.err != nil {
			lib.err = fmt.Errorf("vspc: load %s (set VEEAM_SPC_LIB): %w", defaultLibName, lib.err)
			return
		}
		purego.RegisterLibFunc(&lib.free, h, "vspc_free")
		purego.RegisterLibFunc(&lib.info, h, "vspc_info")
		purego.RegisterLibFunc(&lib.connect, h, "vspc_connect")
		purego.RegisterLibFunc(&lib.call, h, "vspc_call")
		purego.RegisterLibFunc(&lib.callAll, h, "vspc_call_all")
		purego.RegisterLibFunc(&lib.logout, h, "vspc_logout")
		purego.RegisterLibFunc(&lib.closeCli, h, "vspc_close")
		purego.RegisterLibFunc(&lib.detectREST, h, "vspc_detect_rest_api")
		purego.RegisterLibFunc(&lib.supports, h, "vspc_supports")
	})
	return lib.err
}

// take copies a string the library returned, frees it and decodes the envelope.
func take(p *byte, out any) error {
	if p == nil {
		return &Error{Kind: "other", Message: "vspc: library returned no result"}
	}
	n := 0
	for *(*byte)(unsafe.Add(unsafe.Pointer(p), n)) != 0 {
		n++
	}
	raw := string(unsafe.Slice(p, n)) // copies
	lib.free(p)

	var env struct {
		OK    json.RawMessage `json:"ok"`
		Error *Error          `json:"error"`
	}
	if err := json.Unmarshal([]byte(raw), &env); err != nil {
		return fmt.Errorf("vspc: bad reply from library: %w", err)
	}
	if env.Error != nil {
		return env.Error
	}
	if out == nil {
		return nil
	}
	return json.Unmarshal(env.OK, out)
}

func encode(v any) (string, error) {
	if v == nil {
		return "", nil
	}
	b, err := json.Marshal(v)
	return string(b), err
}

// Version returns the core library's version and the API versions it knows.
func Version() (core string, apiVersions []string, err error) {
	if err = load(); err != nil {
		return
	}
	var info struct {
		Version     string   `json:"version"`
		APIVersions []string `json:"api_versions"`
	}
	err = take(lib.info(), &info)
	return info.Version, info.APIVersions, err
}

// Supports reports whether apiVersion has operation (operationId or snake_case
// name) and, when parameter is not "", that parameter ("body" for the request
// body). A version newer than any this build knows keeps what the newest had.
func Supports(apiVersion, operation, parameter string) (bool, error) {
	if err := load(); err != nil {
		return false, err
	}
	var ok bool
	err := take(lib.supports(apiVersion, operation, parameter), &ok)
	return ok, err
}

// Client is one logged-in session. It is safe for concurrent use.
type Client struct {
	handle     uint64
	apiVersion string
	onMismatch func(op string, err error)
}

// Connect logs in to the server.
//
// Requests run to completion inside the core: ctx is checked before each call
// but does not cancel one in flight (Config.Timeout bounds it instead).
func Connect(ctx context.Context, cfg Config) (*Client, error) {
	if err := load(); err != nil {
		return nil, err
	}
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	timeout := cfg.Timeout
	if timeout == 0 {
		timeout = 30 * time.Second
	}
	conf := map[string]any{
		"base_url":         cfg.BaseURL,
		"username":         cfg.Username,
		"password":         cfg.Password,
		"verify_tls":       !cfg.InsecureSkipVerify,
		"timeout_secs":     timeout.Seconds(),
		"follow_redirects": cfg.FollowRedirects,
	}
	switch {
	case cfg.MaxResponseBytes < 0:
		conf["max_response_bytes"] = 0
	case cfg.MaxResponseBytes > 0:
		conf["max_response_bytes"] = cfg.MaxResponseBytes
	}
	if cfg.APIKey != "" {
		conf["api_key"] = cfg.APIKey
	}
	if cfg.APIVersion != "" {
		conf["api_version"] = cfg.APIVersion
	}
	if cfg.CAPEM != "" {
		conf["ca_pem"] = cfg.CAPEM
	}
	text, err := encode(conf)
	if err != nil {
		return nil, err
	}
	var res struct {
		Handle     uint64 `json:"handle"`
		APIVersion string `json:"api_version"`
	}
	if err := take(lib.connect(text), &res); err != nil {
		return nil, err
	}
	return &Client{handle: res.Handle, apiVersion: res.APIVersion, onMismatch: cfg.OnSpecMismatch}, nil
}

// APIVersion is the API version (X-Client-Version) this session speaks.
func (c *Client) APIVersion() string { return c.apiVersion }

// Call runs one operation and returns the raw JSON response (null when empty).
func (c *Client) Call(ctx context.Context, op string, params Params, body any) (json.RawMessage, error) {
	var out json.RawMessage
	err := c.CallInto(ctx, op, params, body, &out)
	return out, err
}

// CallInto runs one operation and decodes the response into out (which may be nil).
func (c *Client) CallInto(ctx context.Context, op string, params Params, body, out any) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	p, err := encode(params)
	if err != nil {
		return err
	}
	b, err := encode(body)
	if err != nil {
		return err
	}
	return take(lib.call(c.handle, op, p, b), out)
}

// CallAll fetches every page of a paginated operation and returns the items.
func (c *Client) CallAll(ctx context.Context, op string, params Params) ([]json.RawMessage, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	p, err := encode(params)
	if err != nil {
		return nil, err
	}
	var items []json.RawMessage
	err = take(lib.callAll(c.handle, op, p), &items)
	return items, err
}

// Logout forgets the session token (VSPC has no revoke endpoint) and releases the client.
func (c *Client) Logout(ctx context.Context) error {
	if err := ctx.Err(); err != nil {
		lib.closeCli(c.handle)
		return err
	}
	return take(lib.logout(c.handle), nil)
}

// Close releases the client without contacting the server.
func (c *Client) Close() { lib.closeCli(c.handle) }
