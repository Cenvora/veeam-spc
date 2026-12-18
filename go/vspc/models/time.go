package models

import (
	"bytes"
	"encoding/json"
	"time"
)

// Time is a date-time field. It decodes RFC 3339 timestamps with or without a zone
// (a server may omit it; such values are read as UTC). A value that is not a
// timestamp leaves the zero Time and keeps the original text in Raw, so one odd
// field never fails a whole response.
type Time struct {
	time.Time
	Raw string
}

var layouts = []string{
	time.RFC3339Nano,
	"2006-01-02T15:04:05.999999999",
	"2006-01-02 15:04:05.999999999Z07:00",
	"2006-01-02 15:04:05.999999999",
	"2006-01-02",
}

// UnmarshalJSON implements json.Unmarshaler. It never returns an error.
func (t *Time) UnmarshalJSON(b []byte) error {
	if bytes.Equal(b, []byte("null")) {
		return nil
	}
	var s string
	if json.Unmarshal(b, &s) != nil {
		t.Raw = string(b)
		return nil
	}
	t.Raw = s
	for _, layout := range layouts {
		if v, err := time.Parse(layout, s); err == nil {
			t.Time = v
			return nil
		}
	}
	return nil
}

// MarshalJSON implements json.Marshaler: RFC 3339, the original text if it did not
// parse, or null for a zero Time.
func (t Time) MarshalJSON() ([]byte, error) {
	if t.Time.IsZero() {
		if t.Raw == "" {
			return []byte("null"), nil
		}
		return json.Marshal(t.Raw)
	}
	return json.Marshal(t.Time.Format(time.RFC3339Nano))
}

// NewTime wraps a time.Time for use in a request body.
func NewTime(v time.Time) *Time { return &Time{Time: v} }
