package vspc_test

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strconv"
	"testing"
	"time"

	"github.com/Cenvora/veeam-spc/go/vspc"
	"github.com/Cenvora/veeam-spc/go/vspc/models"
)

func ptr[T any](v T) *T { return &v }

func uid(i int) string { return fmt.Sprintf("00000000-0000-0000-0000-%012d", i) }

// typedMock serves five companies in the VSPC envelope ({data, meta:{pagingInfo}}),
// company creation, and one active alarm whose JSON strays from the spec.
func typedMock(t *testing.T) string {
	t.Helper()
	send := func(w http.ResponseWriter, status int, body any) {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(status)
		out, _ := json.Marshal(body)
		_, _ = w.Write(out)
	}
	company := func(i int) map[string]any {
		return map[string]any{"instanceUid": uid(i), "name": "company " + strconv.Itoa(i), "status": "Active"}
	}
	mux := http.NewServeMux()
	mux.HandleFunc("POST /api/v3/token", func(w http.ResponseWriter, r *http.Request) {
		send(w, 200, map[string]any{"access_token": "t1", "refresh_token": "r1", "token_type": "bearer", "expires_in": 3600})
	})
	mux.HandleFunc("GET /api/v3/organizations/companies", func(w http.ResponseWriter, r *http.Request) {
		offset, _ := strconv.Atoi(r.URL.Query().Get("offset"))
		items := []map[string]any{}
		for i := offset; i < min(offset+2, 5); i++ { // server caps pages at 2
			items = append(items, company(i))
		}
		send(w, 200, map[string]any{"data": items, "meta": map[string]any{"pagingInfo": map[string]any{"total": 5, "count": len(items), "offset": offset}}})
	})
	mux.HandleFunc("GET /api/v3/organizations/companies/{id}", func(w http.ResponseWriter, r *http.Request) {
		for i := range 5 {
			if r.PathValue("id") == uid(i) {
				send(w, 200, map[string]any{"data": company(i)})
				return
			}
		}
		send(w, 404, map[string]any{"errors": []map[string]any{{"message": "no such company", "type": "error", "code": 404}}})
	})
	mux.HandleFunc("POST /api/v3/organizations/companies", func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		org, _ := body["organizationInput"].(map[string]any)
		send(w, 200, map[string]any{"data": map[string]any{"instanceUid": uid(170), "name": org["name"], "status": "Creating"}})
	})
	mux.HandleFunc("GET /api/v3/alarms/active/{id}", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"data":{"instanceUid":"` + r.PathValue("id") + `","repeatCount":"x","area":"FutureArea",` +
			`"lastActivation":{"time":"2026-01-02T03:04:05.123","message":"m"},"extra":{"a":1}}}`))
	})
	srv := httptest.NewServer(mux)
	t.Cleanup(srv.Close)
	return srv.URL
}

func typedConnect(t *testing.T, srv string, onMismatch func(op string, err error)) *vspc.Client {
	t.Helper()
	c, err := vspc.Connect(context.Background(), vspc.Config{
		BaseURL: srv, Username: "svc", Password: "pw", APIVersion: "3.7", OnSpecMismatch: onMismatch,
	})
	if err != nil {
		t.Fatal(err)
	}
	return c
}

func TestTypedGet(t *testing.T) {
	c := typedConnect(t, typedMock(t), nil)
	r, err := c.GetCompany(context.Background(), uid(3), nil)
	if err != nil {
		t.Fatal(err)
	}
	co := r.Data
	if co == nil || *co.InstanceUid != uid(3) || *co.Name != "company 3" || *co.Status != models.CompanyStatusActive || co.ResellerUid != nil {
		t.Fatalf("company %+v", co)
	}
	var apiErr *vspc.Error
	if _, err := c.GetCompany(context.Background(), uid(99), nil); !errors.As(err, &apiErr) || apiErr.Status != 404 {
		t.Fatalf("want a 404 *vspc.Error, got %v", err)
	}
}

func TestTypedAllAndPage(t *testing.T) {
	c := typedConnect(t, typedMock(t), nil)
	all, err := c.GetCompaniesAll(context.Background(), &vspc.GetCompaniesParams{Offset: ptr(int64(3))})
	if err != nil {
		t.Fatal(err)
	}
	if len(all) != 2 || *all[0].InstanceUid != uid(3) || *all[1].InstanceUid != uid(4) { // paging starts at the given offset
		t.Fatalf("companies %+v", all)
	}
	page, err := c.GetCompanies(context.Background(), &vspc.GetCompaniesParams{Offset: ptr(int64(2)), Limit: ptr(int64(2))})
	if err != nil {
		t.Fatal(err)
	}
	if len(page.Data) != 2 || *page.Data[0].InstanceUid != uid(2) || page.Meta == nil || *page.Meta.PagingInfo.Total != 5 {
		t.Fatalf("page %+v", page)
	}
}

func TestTypedBody(t *testing.T) {
	c := typedConnect(t, typedMock(t), nil)
	r, err := c.CreateCompany(context.Background(), &models.CompanyInput{
		OrganizationInput: &models.OrganizationInput{Name: ptr("Acme")},
	}, nil)
	if err != nil {
		t.Fatal(err)
	}
	if *r.Data.InstanceUid != uid(170) || *r.Data.Name != "Acme" || *r.Data.Status != models.CompanyStatusCreating {
		t.Fatalf("created %+v", r.Data)
	}
}

// A server that strays from the spec: a string where a number belongs, an enum
// value the spec does not list, a timestamp without a zone and an unknown field.
// Everything else must still decode.
func TestTypedToleratesSpecDrift(t *testing.T) {
	var mismatches []string
	c := typedConnect(t, typedMock(t), func(op string, err error) { mismatches = append(mismatches, op+": "+err.Error()) })
	r, err := c.GetActiveAlarm(context.Background(), uid(7), nil)
	if err != nil {
		t.Fatal(err)
	}
	a := r.Data
	if a == nil || *a.InstanceUid != uid(7) || (a.RepeatCount != nil && *a.RepeatCount != 0) || *a.Area != "FutureArea" || *a.LastActivation.Message != "m" {
		t.Fatalf("alarm %+v", a)
	}
	want := time.Date(2026, 1, 2, 3, 4, 5, 123e6, time.UTC)
	if !a.LastActivation.Time.Equal(want) {
		t.Fatalf("time %v", a.LastActivation.Time)
	}
	if len(mismatches) != 1 {
		t.Fatalf("mismatches %v", mismatches)
	}
}
