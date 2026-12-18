package vspc_test

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"testing"
	"time"

	"github.com/Cenvora/veeam-spc/go/vspc"
)

func TestDetectRESTAPI(t *testing.T) {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /api/v3/about", func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(401) })
	srv := httptest.NewTLSServer(mux)
	t.Cleanup(srv.Close)
	u, _ := url.Parse(srv.URL)
	port, _ := strconv.Atoi(u.Port())

	if len(vspc.DefaultPorts) != 1 || vspc.DefaultPorts[0] != 1280 {
		t.Fatalf("default ports %v", vspc.DefaultPorts)
	}
	ctx := context.Background()
	opts := vspc.ProbeOptions{InsecureSkipVerify: true, Timeout: 2 * time.Second}
	ep, err := vspc.DetectRESTAPI(ctx, u.Hostname(), []int{9, port}, opts)
	if err != nil || ep == nil || ep.Port != port {
		t.Fatalf("got %+v, %v", ep, err)
	}
	ep, err = vspc.DetectRESTAPI(ctx, "127.0.0.1", []int{9}, opts)
	if err != nil || ep != nil {
		t.Fatalf("closed port: got %+v, %v", ep, err)
	}
	var e *vspc.Error
	if _, err := vspc.DetectRESTAPI(ctx, "vspc/x", nil, opts); !errors.As(err, &e) || e.Kind != "argument" {
		t.Fatalf("bad host: %v", err)
	}
}

func TestSecond401IsSessionError(t *testing.T) {
	c := connect(t, newMock(t), "3.7")
	var e *vspc.Error
	_, err := c.Call(context.Background(), vspc.OpGetCompany, vspc.Params{"companyUid": "revoked"}, nil)
	if !errors.As(err, &e) || e.Kind != "session" || e.Status != 401 {
		t.Fatalf("got %v", err)
	}
}
