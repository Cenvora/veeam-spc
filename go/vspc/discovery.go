package vspc

import (
	"context"
	"time"
)

// DefaultPorts are probed by DetectRESTAPI when none are given: VSPC
// serves its REST API on 1280 unless changed at install.
var DefaultPorts = []int{1280}

// ProbeOptions controls the discovery probes.
type ProbeOptions struct {
	InsecureSkipVerify bool          // skip TLS certificate checks
	CAPEM              string        // extra PEM CA certificate(s) to trust
	Timeout            time.Duration // per probe; zero means 8s
}

// Endpoint is where the REST API answered.
type Endpoint struct {
	Port int `json:"port"`
}

func (o ProbeOptions) encode() (string, error) {
	timeout := o.Timeout
	if timeout == 0 {
		timeout = 8 * time.Second
	}
	m := map[string]any{"verify_tls": !o.InsecureSkipVerify, "timeout_secs": timeout.Seconds()}
	if o.CAPEM != "" {
		m["ca_pem"] = o.CAPEM
	}
	return encode(m)
}

// DetectRESTAPI probes ports on host at once (DefaultPorts when nil) and
// returns the earliest port that answers, or nil when none does.
func DetectRESTAPI(ctx context.Context, host string, ports []int, opts ProbeOptions) (*Endpoint, error) {
	if err := load(); err != nil {
		return nil, err
	}
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	o, err := opts.encode()
	if err != nil {
		return nil, err
	}
	p, err := encode(ports)
	if err != nil {
		return nil, err
	}
	var ep *Endpoint
	if err := take(lib.detectREST(host, p, o), &ep); err != nil {
		return nil, err
	}
	return ep, nil
}
