package pluginhost

import (
	"bytes"
	"context"
	"encoding/json"
	"regexp"
	"time"
	"unicode/utf8"

	"github.com/nem1989/hookbox/internal/runner"
	"github.com/nem1989/hookbox/sdk"
)

var protocolError = &runner.Error{Code: "plugin_protocol", Message: "Invalid plugin response.", Status: 502}
var pluginFailed = &runner.Error{Code: "plugin_failed", Message: "Plugin failed.", Status: 502}
var errorCode = regexp.MustCompile(`^[a-z][a-z0-9_]{0,63}$`)

func (m *Manifest) Call(parent context.Context, req sdk.Request) (sdk.Response, error) {
	req.API = sdk.Version
	if len(req.Settings) == 0 {
		req.Settings = json.RawMessage("{}")
	}
	if req.Timeout <= 0 {
		req.Timeout = 5
	}
	data, err := json.Marshal(req)
	if err != nil || len(data) > maxTransfer || m.module == nil {
		return sdk.Response{}, protocolError
	}
	limit := int64(256 << 10)
	if req.Operation == "execute" {
		limit += 12 * max(0, min(req.MaxOutput, int64(2<<20)))
	}

	ctx, cancel := context.WithTimeout(parent, time.Duration(req.Timeout*float64(time.Second)))
	defer cancel()
	call := &invocation{manifest: m, request: req}
	defer call.close()
	ctx = context.WithValue(ctx, invocationKey{}, call)
	rt, err := engine()
	if err != nil {
		return sdk.Response{}, pluginFailed
	}
	mod, err := rt.InstantiateModule(ctx, m.module, guestConfig.WithNanosleep(func(ns int64) {
		timer := time.NewTimer(time.Duration(ns))
		defer timer.Stop()
		select {
		case <-timer.C:
		case <-ctx.Done():
		}
	}))
	if err != nil {
		return sdk.Response{}, failed(ctx)
	}
	defer mod.Close(context.Background())
	if init := mod.ExportedFunction("_initialize"); init != nil {
		if _, err := init.Call(ctx); err != nil {
			return sdk.Response{}, failed(ctx)
		}
	}
	pointers, err := mod.ExportedFunction("hookbox_alloc").Call(ctx, uint64(len(data)))
	if err != nil {
		return sdk.Response{}, failed(ctx)
	}
	if pointers[0] == 0 || !mod.Memory().Write(uint32(pointers[0]), data) {
		return sdk.Response{}, protocolError
	}
	call.active = true
	results, err := mod.ExportedFunction("hookbox_call").Call(ctx, pointers[0], uint64(len(data)))
	call.active = false
	if err != nil || ctx.Err() != nil {
		return sdk.Response{}, failed(ctx)
	}
	ptr, size := uint32(results[0]>>32), uint32(results[0])
	if ptr == 0 || size == 0 || int64(size) > limit {
		return sdk.Response{}, protocolError
	}
	response, ok := mod.Memory().Read(ptr, size)
	if !ok {
		return sdk.Response{}, protocolError
	}
	return decodeResponse(response)
}

func failed(ctx context.Context) error {
	if ctx.Err() != nil {
		return runner.ContextError(ctx)
	}
	return pluginFailed
}

func decodeResponse(data []byte) (sdk.Response, error) {
	var response sdk.Response
	if !utf8.Valid(data) || !json.Valid(data) {
		return response, protocolError
	}
	d := json.NewDecoder(bytes.NewReader(data))
	d.UseNumber()
	if d.Decode(&response) != nil || response.API != sdk.Version {
		return response, protocolError
	}
	if failure := response.Error; failure != nil {
		if !errorCode.MatchString(failure.Code) || failure.Status < 400 || failure.Status > 599 || failure.Message == "" || len(failure.Message) > 1024 {
			return response, protocolError
		}
		return response, &runner.Error{Code: failure.Code, Message: failure.Message, Status: failure.Status}
	}
	return response, nil
}
