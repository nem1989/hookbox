package scriptplugin

import (
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"strings"
	"unicode/utf16"

	"github.com/nem1989/hookbox/internal/builtinmodel"
	"github.com/nem1989/hookbox/sdk"
)

func asciiJSON(p json.RawMessage) json.RawMessage {
	var out strings.Builder
	for _, r := range string(p) {
		if r < 128 {
			out.WriteRune(r)
		} else {
			for _, w := range utf16.Encode([]rune{r}) {
				fmt.Fprintf(&out, "\\u%04x", w)
			}
		}
	}
	return json.RawMessage(out.String())
}

func Handle(id string, q sdk.Request) sdk.Response {
	return handle(id, q, sdk.CallHost)
}

type hostCall func(operation string, input, output any) error

func handle(id string, q sdk.Request, host hostCall) sdk.Response {
	if q.Operation == "discover" {
		var discovered sdk.DiscoverResponse
		if err := host("discover_interpreters", sdk.DiscoverRequest{Plugin: id}, &discovered); err != nil {
			return commandFailure(err)
		}
		return sdk.Response{Result: map[string]any{"versions": discovered.Versions, "plugin": id}}
	}
	a, err := builtinmodel.Prepare(id, q.Settings, q.Action, q.Active)
	if err != nil {
		return sdk.Failure("plugin_configuration", err.Error(), 422)
	}
	switch q.Operation {
	case "validate_settings", "validate_action":
		return sdk.Response{}
	case "execute":
		return executeScript(id, q, a, host)
	default:
		return sdk.Failure("plugin_operation", "Unknown plugin operation.", 422)
	}
}

func executeScript(id string, q sdk.Request, action builtinmodel.Action, host hostCall) sdk.Response {
	detail, settings := action.Detail, action.Provider.Interpreter
	for _, version := range settings.Versions {
		if version.ID != detail.Version {
			continue
		}
		var resolved sdk.PathResponse
		if err := host("resolve_path", sdk.PathRequest{Path: detail.Script}, &resolved); err != nil {
			return commandFailure(err)
		}
		cmd := prepareCommand(id, detail, settings, version, resolved.Path)
		if detail.Stdin {
			cmd.Payload = asciiJSON(q.Payload)
		}
		var result sdk.CommandResult
		if err := host("run_command", cmd, &result); err != nil {
			return commandFailure(err)
		}
		response := sdk.Response{Result: map[string]any{
			"exit_code": result.ExitCode, "output_truncated": result.Truncated,
		}}
		if q.Expose {
			response.Output = map[string]any{"stdout": result.Stdout, "stderr": result.Stderr}
		}
		return response
	}
	return sdk.Failure("plugin_unavailable", "Interpreter is unavailable.", 502)
}

func prepareCommand(id string, detail builtinmodel.PluginAction, settings builtinmodel.Interpreter, version builtinmodel.Version, script string) sdk.CommandRequest {
	command := append([]string{version.Executable}, settings.Arguments...)
	env := map[string]string{}
	if id == "python" {
		command = append(command, "--", script)
		command = append(command, detail.Args...)
		env["PYTHONIOENCODING"] = version.Encoding
		maps.Copy(env, settings.Env)
		maps.Copy(env, detail.Env)
	} else {
		command = append(command, "-File", script)
		for _, parameter := range detail.Parameters {
			command = append(command, "-"+parameter.Name+":"+parameter.Value)
		}
	}
	cwd := detail.Cwd
	if cwd == "" {
		cwd = settings.Cwd
	}
	return sdk.CommandRequest{
		Command: command, Cwd: cwd, Env: env, Stdin: detail.Stdin, Encoding: version.Encoding,
	}
}

func commandFailure(err error) sdk.Response {
	var failure *sdk.Error
	if errors.As(err, &failure) {
		return sdk.Response{Error: failure}
	}
	return sdk.Failure("command_failed", "Script failed.", 502)
}
