package vspc

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
)

// decodeTolerant decodes raw into out. A value whose JSON type differs from the
// spec's (a string where a number belongs, say) is left at its zero value and
// reported to the client's OnSpecMismatch hook; encoding/json still fills in
// every other field. Any other decoding error is returned.
func decodeTolerant(c *Client, op string, raw json.RawMessage, out any) error {
	if len(raw) == 0 {
		return nil
	}
	err := json.Unmarshal(raw, out)
	var typeErr *json.UnmarshalTypeError
	if errors.As(err, &typeErr) {
		if c.onMismatch != nil {
			c.onMismatch(op, err)
		} else {
			slog.Warn("vspc: response does not match the API spec", "op", op, "err", err)
		}
		return nil
	}
	return err
}

func callTyped[T any](ctx context.Context, c *Client, op string, params Params, body any) (T, error) {
	var out T
	raw, err := c.Call(ctx, op, params, body)
	if err != nil {
		return out, err
	}
	return out, decodeTolerant(c, op, raw, &out)
}

func callAllTyped[T any](ctx context.Context, c *Client, op string, params Params) ([]T, error) {
	items, err := c.CallAll(ctx, op, params)
	if err != nil {
		return nil, err
	}
	out := make([]T, len(items))
	for i, raw := range items {
		if err := decodeTolerant(c, op, raw, &out[i]); err != nil {
			return nil, err
		}
	}
	return out, nil
}

// Ptr returns a pointer to v, for the optional fields of the generated
// <Name>Params and model structs: &vspc.GetCompaniesParams{Limit: vspc.Ptr(int64(50))}.
func Ptr[T any](v T) *T { return &v }
