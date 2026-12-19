package vspc_test

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Cenvora/veeam-spc/go/vspc"
)

type mock struct {
	*httptest.Server
	logins atomic.Int32
	// clientVersion is the X-Client-Version of the last company request.
	clientVersion atomic.Value
}

func newMock(t *testing.T) *mock {
	m := &mock{}
	companies := make([]map[string]string, 5)
	for i := range companies {
		companies[i] = map[string]string{"instanceUid": fmt.Sprintf("c%d", i), "name": fmt.Sprintf("company %d", i)}
	}
	send := func(w http.ResponseWriter, status int, v any) {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(status)
		_ = json.NewEncoder(w).Encode(v)
	}
	fail := func(w http.ResponseWriter, status int, code int, msg string) {
		send(w, status, map[string]any{"data": nil, "errors": []map[string]any{{"message": msg, "type": "error", "code": code}}})
	}
	authed := func(w http.ResponseWriter, r *http.Request) bool {
		if r.Header.Get("Authorization") != "Bearer t1" {
			fail(w, 401, 1000, "not authenticated")
			return false
		}
		return true
	}
	mux := http.NewServeMux()
	mux.HandleFunc("POST /api/v3/token", func(w http.ResponseWriter, r *http.Request) {
		_ = r.ParseForm()
		if r.PostForm.Get("grant_type") != "password" || r.PostForm.Get("username") != "svc" {
			send(w, 400, map[string]any{"error": "invalid_grant", "error_description": "bad credentials"})
			return
		}
		m.logins.Add(1)
		send(w, 200, map[string]any{"access_token": "t1", "refresh_token": "r1", "token_type": "bearer", "expires_in": 3600})
	})
	mux.HandleFunc("GET /api/v3/about", func(w http.ResponseWriter, r *http.Request) {
		if authed(w, r) {
			send(w, 200, map[string]any{"data": map[string]any{"serverVersion": "9.1.0.30713"}})
		}
	})
	mux.HandleFunc("GET /api/v3/organizations/companies", func(w http.ResponseWriter, r *http.Request) {
		if !authed(w, r) {
			return
		}
		m.clientVersion.Store(r.Header.Get("X-Client-Version"))
		offset, _ := strconv.Atoi(r.URL.Query().Get("offset"))
		end := min(offset+2, len(companies)) // server caps pages at 2
		send(w, 200, map[string]any{
			"data": companies[offset:end],
			"meta": map[string]any{"pagingInfo": map[string]any{"total": len(companies), "count": end - offset, "offset": offset}},
		})
	})
	mux.HandleFunc("GET /api/v3/organizations/companies/{id}", func(w http.ResponseWriter, r *http.Request) {
		if r.PathValue("id") == "revoked" {
			fail(w, 401, 1000, "session revoked")
			return
		}
		if !authed(w, r) {
			return
		}
		for _, c := range companies {
			if c["instanceUid"] == r.PathValue("id") {
				send(w, 200, map[string]any{"data": c})
				return
			}
		}
		fail(w, 404, 1040, "company "+r.PathValue("id")+" not found")
	})
	mux.HandleFunc("POST /api/v3/organizations/companies", func(w http.ResponseWriter, r *http.Request) {
		if !authed(w, r) {
			return
		}
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		body["instanceUid"] = "new"
		send(w, 200, map[string]any{"data": body})
	})
	m.Server = httptest.NewServer(mux)
	t.Cleanup(m.Close)
	return m
}

func connect(t *testing.T, m *mock, version string) *vspc.Client {
	t.Helper()
	c, err := vspc.Connect(context.Background(), vspc.Config{BaseURL: m.URL, Username: "svc", Password: "pw", APIVersion: version})
	if err != nil {
		t.Fatalf("connect: %v", err)
	}
	return c
}

func TestVersion(t *testing.T) {
	core, versions, err := vspc.Version()
	if err != nil {
		t.Fatal(err)
	}
	if core == "" || versions[len(versions)-1] != vspc.KnownVersions[len(vspc.KnownVersions)-1] {
		t.Fatalf("core %q versions %v", core, versions)
	}
}

func TestDetectsVersionFromServerRelease(t *testing.T) {
	m := newMock(t)
	c := connect(t, m, "")
	if c.APIVersion() != "3.6.1" { // VSPC 9.1
		t.Fatalf("api version %q", c.APIVersion())
	}
	if _, err := c.CallAll(context.Background(), vspc.OpGetCompanies, nil); err != nil {
		t.Fatal(err)
	}
	if got := m.clientVersion.Load(); got != "3.6.1" {
		t.Fatalf("X-Client-Version %v", got)
	}
}

func TestCallInto(t *testing.T) {
	c := connect(t, newMock(t), "3.7")
	if c.APIVersion() != "3.7" {
		t.Fatalf("api version %q", c.APIVersion())
	}
	var res struct {
		Data struct{ InstanceUID, Name string }
	}
	if err := c.CallInto(context.Background(), vspc.OpGetCompany, vspc.Params{"companyUid": "c3"}, nil, &res); err != nil {
		t.Fatal(err)
	}
	if res.Data.InstanceUID != "c3" || res.Data.Name != "company 3" {
		t.Fatalf("company %+v", res)
	}
}

func TestCallAllFollowsPages(t *testing.T) {
	c := connect(t, newMock(t), "3.7")
	items, err := c.CallAll(context.Background(), vspc.OpGetCompanies, nil)
	if err != nil {
		t.Fatal(err)
	}
	if len(items) != 5 || !strings.Contains(string(items[4]), `"c4"`) {
		t.Fatalf("items %s", items)
	}
}

func TestBody(t *testing.T) {
	c := connect(t, newMock(t), "3.7")
	raw, err := c.Call(context.Background(), vspc.OpCreateCompany, nil, map[string]string{"name": "acme"})
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(raw), `"instanceUid":"new"`) || !strings.Contains(string(raw), `"acme"`) {
		t.Fatalf("got %s", raw)
	}
}

func TestErrors(t *testing.T) {
	c := connect(t, newMock(t), "3.5.1")
	ctx := context.Background()
	var e *vspc.Error

	_, err := c.Call(ctx, vspc.OpGetCompany, vspc.Params{"companyUid": "nope"}, nil)
	if !errors.As(err, &e) || e.Kind != "api" || e.Status != 404 || !strings.Contains(e.Message, "company nope not found") {
		t.Fatalf("api error: %#v", err)
	}
	_, err = c.Call(ctx, vspc.OpGetActiveUiProxySessions, nil, nil)
	if !errors.As(err, &e) || e.Kind != "not_in_version" {
		t.Fatalf("not in version: %#v", err)
	}
	_, err = c.Call(ctx, vspc.OpGetCompany, nil, nil)
	if !errors.As(err, &e) || e.Kind != "argument" {
		t.Fatalf("missing arg: %#v", err)
	}
	_, err = vspc.Connect(ctx, vspc.Config{BaseURL: "http://127.0.0.1:9", Username: "x", Password: "y", APIVersion: "3.7"})
	if !errors.As(err, &e) || e.Kind != "transport" {
		t.Fatalf("closed port: %#v", err)
	}
}

func TestConcurrentAndLogout(t *testing.T) {
	m := newMock(t)
	c := connect(t, m, "3.7")
	var wg sync.WaitGroup
	for i := range 50 {
		wg.Go(func() {
			if _, err := c.Call(context.Background(), vspc.OpGetCompany, vspc.Params{"companyUid": fmt.Sprintf("c%d", i%5)}, nil); err != nil {
				t.Error(err)
			}
		})
	}
	wg.Wait()
	if n := m.logins.Load(); n != 1 {
		t.Fatalf("%d logins for 50 concurrent calls", n)
	}
	if err := c.Logout(context.Background()); err != nil {
		t.Fatal(err)
	}
	var e *vspc.Error
	if _, err := c.Call(context.Background(), vspc.OpGetCompany, vspc.Params{"companyUid": "c0"}, nil); !errors.As(err, &e) || e.Kind != "argument" {
		t.Fatalf("call after logout: %v", err)
	}
}

func TestSupports(t *testing.T) {
	for _, c := range []struct {
		version, op, param string
		want               bool
	}{
		{"3.7", "GetCompanies", "limit", true},
		{"3.5.1", "GetCompanyPermissions", "", true},
		{"3.7", "GetCompanyPermissions", "", false},
		{"3.6", "GetActiveUiProxySessions", "", false},
		{"x", "GetCompanies", "", false},
	} {
		got, err := vspc.Supports(c.version, c.op, c.param)
		if err != nil || got != c.want {
			t.Errorf("Supports(%q, %q, %q) = %v, %v; want %v", c.version, c.op, c.param, got, err, c.want)
		}
	}
}

func TestRedirectsRefusedByDefault(t *testing.T) {
	var hits atomic.Int32
	target := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		_, _ = w.Write([]byte(`{"data":{}}`))
	}))
	defer target.Close()
	front := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, target.URL+"/internal", http.StatusFound)
	}))
	defer front.Close()
	c, err := vspc.Connect(context.Background(), vspc.Config{BaseURL: front.URL, APIKey: "k", APIVersion: "3.7"})
	if err != nil {
		t.Fatalf("connect with a pinned version makes no request: %v", err)
	}
	_, err = c.Call(context.Background(), "GetAboutInformation", nil, nil)
	var e *vspc.Error
	if !errors.As(err, &e) || e.Status != http.StatusFound {
		t.Fatalf("want the 302 reported as an error, got %#v", err)
	}
	if hits.Load() != 0 {
		t.Fatalf("redirect target was requested %d times", hits.Load())
	}
}

func TestMaxResponseBytes(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"data":{"pad":"` + strings.Repeat("x", 4096) + `"}}`))
	}))
	defer srv.Close()
	call := func(max int64) error {
		c, err := vspc.Connect(context.Background(), vspc.Config{BaseURL: srv.URL, APIKey: "k", APIVersion: "3.7", MaxResponseBytes: max})
		if err != nil {
			t.Fatal(err)
		}
		_, err = c.Call(context.Background(), "GetAboutInformation", nil, nil)
		return err
	}
	var e *vspc.Error
	if err := call(1024); !errors.As(err, &e) || !strings.Contains(e.Message, "limit") {
		t.Fatalf("over the cap: %#v", err)
	}
	if err := call(0); err != nil {
		t.Fatalf("default cap should allow 4 KiB: %v", err)
	}
	if err := call(-1); err != nil {
		t.Fatalf("negative means unlimited: %v", err)
	}
}

func TestTimeoutCode(t *testing.T) {
	done := make(chan struct{})
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		select {
		case <-done:
		case <-time.After(5 * time.Second):
		}
	}))
	defer srv.Close()
	defer close(done)
	c, err := vspc.Connect(context.Background(), vspc.Config{BaseURL: srv.URL, APIKey: "k", APIVersion: "3.7", Timeout: 300 * time.Millisecond})
	if err != nil {
		t.Fatal(err)
	}
	_, err = c.Call(context.Background(), "GetAboutInformation", nil, nil)
	var e *vspc.Error
	if !errors.As(err, &e) || e.Kind != "transport" || e.Code != "timeout" {
		t.Fatalf("want transport/timeout, got %#v", err)
	}
}
