package pluginhost

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"path/filepath"
	"slices"
	"strings"

	"github.com/nem1989/hookbox/internal/runner"
	"github.com/nem1989/hookbox/sdk"
	"github.com/tetratelabs/wazero/api"
)

type invocationKey struct{}

type invocation struct {
	manifest   *Manifest
	request    sdk.Request
	active     bool
	reply      []byte
	transports map[string]*http.Transport
}

func (s *invocation) close() {
	for _, transport := range s.transports {
		transport.CloseIdleConnections()
	}
}

func validPermission(permission string) bool {
	switch permission {
	case "resolve_path", "discover_interpreters", "run_command", "http":
		return true
	default:
		return false
	}
}

func hostCall(ctx context.Context, module api.Module, ptr, size uint32) uint32 {
	s, _ := ctx.Value(invocationKey{}).(*invocation)
	if s == nil || !s.active || ctx.Err() != nil {
		return 0
	}
	s.reply = nil
	if size == 0 || size > maxTransfer {
		return 0
	}
	data, ok := module.Memory().Read(ptr, size)
	if !ok {
		return 0
	}
	var req struct {
		Operation string          `json:"operation"`
		Input     json.RawMessage `json:"input"`
	}
	if json.Unmarshal(data, &req) != nil {
		return 0
	}
	var response struct {
		Result any        `json:"result,omitempty"`
		Error  *sdk.Error `json:"error,omitempty"`
	}
	response.Result, response.Error = s.invoke(ctx, req.Operation, req.Input)
	reply, err := json.Marshal(response)
	if err != nil || len(reply) > maxTransfer {
		return 0
	}
	s.reply = reply
	return uint32(len(reply))
}

func hostRead(ctx context.Context, module api.Module, ptr, size uint32) uint32 {
	s, _ := ctx.Value(invocationKey{}).(*invocation)
	if s == nil || !s.active || len(s.reply) == 0 || uint32(len(s.reply)) > size || !module.Memory().Write(ptr, s.reply) {
		return 0
	}
	n := uint32(len(s.reply))
	s.reply = nil
	return n
}

var invalidInput = &sdk.Error{Code: "invalid_host_input", Message: "Invalid Hookbox capability request.", Status: 422}
var permissionDenied = &sdk.Error{Code: "plugin_permission", Message: "Plugin capability is not allowed for this operation.", Status: 403}

func (s *invocation) invoke(ctx context.Context, op string, input json.RawMessage) (any, *sdk.Error) {
	if !slices.Contains(s.manifest.Permissions, op) {
		return nil, permissionDenied
	}
	switch op {
	case "resolve_path":
		var req sdk.PathRequest
		if json.Unmarshal(input, &req) != nil || req.Path == "" || strings.ContainsRune(req.Path, 0) {
			return nil, invalidInput
		}
		return sdk.PathResponse{Path: s.resolvePath(req.Path)}, nil
	case "discover_interpreters":
		if s.request.Operation != "discover" {
			return nil, permissionDenied
		}
		var req sdk.DiscoverRequest
		if json.Unmarshal(input, &req) != nil || req.Plugin != "python" && req.Plugin != "powershell" {
			return nil, invalidInput
		}
		return sdk.DiscoverResponse{Versions: discoverInterpreters(req.Plugin, s.request.BaseDir)}, nil
	case "run_command":
		if s.request.Operation != "execute" {
			return nil, permissionDenied
		}
		var req sdk.CommandRequest
		if json.Unmarshal(input, &req) != nil || len(req.Command) == 0 {
			return nil, invalidInput
		}
		return s.runCommand(ctx, req)
	case "http":
		if s.request.Operation != "execute" {
			return nil, permissionDenied
		}
		var req sdk.HTTPRequest
		if json.Unmarshal(input, &req) != nil {
			return nil, invalidInput
		}
		return s.https(ctx, req)
	default:
		return nil, permissionDenied
	}
}

func (s *invocation) resolvePath(path string) string {
	if path == "" {
		return s.request.BaseDir
	}
	if filepath.IsAbs(path) {
		return filepath.Clean(path)
	}
	return filepath.Join(s.request.BaseDir, path)
}

func (s *invocation) runCommand(ctx context.Context, req sdk.CommandRequest) (any, *sdk.Error) {
	out, err := runner.RunCommand(ctx, runner.Command{
		Command:   req.Command,
		Cwd:       s.resolvePath(req.Cwd),
		Env:       req.Env,
		Stdin:     req.Stdin,
		Timeout:   s.request.Timeout,
		MaxOutput: max(0, min(s.request.MaxOutput, 2<<20)),
		Encoding:  req.Encoding,
	}, req.Payload)
	if err != nil {
		var detailed *runner.Error
		if errors.As(err, &detailed) {
			return nil, &sdk.Error{Code: detailed.Code, Message: detailed.Message, Status: detailed.Status}
		}
		return nil, &sdk.Error{Code: "command_failed", Message: "Script failed.", Status: 502}
	}
	return sdk.CommandResult{ExitCode: out.ExitCode, Stdout: out.Stdout, Stderr: out.Stderr, Truncated: out.Truncated}, nil
}
