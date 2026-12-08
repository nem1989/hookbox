package scriptplugin

import (
	"encoding/json"
	"errors"
	"reflect"
	"testing"

	"github.com/nem1989/hookbox/sdk"
)

func TestInterpreterDelegatesExecution(t *testing.T) {
	tests := []struct {
		id         string
		settings   json.RawMessage
		action     json.RawMessage
		executable string
		filename   string
		absolute   string
		args       []string
		env        map[string]string
		cwd        string
		encoding   string
	}{
		{
			id:         "python",
			settings:   json.RawMessage(`{"versions":[{"id":"test","executable":"C:/Python/python.exe","output_encoding":"cp1251"}],"cwd":"settings","env":{"VALUE":"settings"}}`),
			action:     json.RawMessage(`{"version":"test","script_path":"example.py","cwd":"action","stdin_from_payload":true,"arguments":["a & b"],"env":{"VALUE":"action"}}`),
			executable: "C:/Python/python.exe",
			filename:   "example.py",
			absolute:   `C:\Config Dir\example.py`,
			args:       []string{"-u", "--", `C:\Config Dir\example.py`, "a & b"},
			env:        map[string]string{"PYTHONIOENCODING": "cp1251", "VALUE": "action"},
			cwd:        "action",
			encoding:   "cp1251",
		},
		{
			id:         "powershell",
			settings:   json.RawMessage(`{"versions":[{"id":"test","executable":"/opt/pwsh/pwsh"}],"cwd":"settings"}`),
			action:     json.RawMessage(`{"version":"test","script_path":"test.ps1","stdin_from_payload":true,"parameters":[{"name":"Name","value":"a & b"}]}`),
			executable: "/opt/pwsh/pwsh",
			filename:   "test.ps1",
			absolute:   "/etc/hookbox/test.ps1",
			args:       []string{"-NoProfile", "-NonInteractive", "-File", "/etc/hookbox/test.ps1", "-Name:a & b"},
			env:        map[string]string{},
			cwd:        "settings",
			encoding:   "utf-8",
		},
	}
	for _, tt := range tests {
		t.Run(tt.id, func(t *testing.T) {
			q := sdk.Request{Operation: "execute", Settings: tt.settings, Action: tt.action,
				Active: true, Payload: json.RawMessage(`{"value":"Привет 😀"}`), Expose: true}
			var ops []string
			host := func(op string, input, output any) error {
				ops = append(ops, op)
				switch op {
				case "resolve_path":
					if path := input.(sdk.PathRequest).Path; path != tt.filename {
						t.Fatalf("unexpected path: %q", path)
					}
					output.(*sdk.PathResponse).Path = tt.absolute
				case "run_command":
					cmd := input.(sdk.CommandRequest)
					want := append([]string{tt.executable}, tt.args...)
					if !reflect.DeepEqual(cmd.Command, want) ||
						!reflect.DeepEqual(cmd.Env, tt.env) || cmd.Cwd != tt.cwd || cmd.Encoding != tt.encoding || !cmd.Stdin {
						t.Fatalf("unexpected command: %#v", cmd)
					}
					if string(cmd.Payload) != `{"value":"\u041f\u0440\u0438\u0432\u0435\u0442 \ud83d\ude00"}` {
						t.Fatalf("unexpected JSON stdin: %q", cmd.Payload)
					}
					*output.(*sdk.CommandResult) = sdk.CommandResult{Stdout: "out", Stderr: "err", Truncated: true}
				default:
					t.Fatalf("unexpected operation: %q", op)
				}
				return nil
			}

			response := handle(tt.id, q, host)
			if response.Error != nil || response.Result["output_truncated"] != true ||
				response.Output["stdout"] != "out" || response.Output["stderr"] != "err" {
				t.Fatal(response)
			}
			if !reflect.DeepEqual(ops, []string{"resolve_path", "run_command"}) {
				t.Fatalf("host calls: %v", ops)
			}
			q.Expose = false
			if response := handle(tt.id, q, host); response.Error != nil || response.Output != nil {
				t.Fatalf("unexpected public output: %#v", response)
			}
		})
	}
}

func TestInterpreterValidationDoesNotCallHost(t *testing.T) {
	host := func(string, any, any) error {
		t.Fatal("validation called the host")
		return nil
	}
	req := sdk.Request{Operation: "validate_settings", Settings: json.RawMessage(`{"arguments":["-c"]}`)}
	if got := handle("python", req, host); got.Error == nil || got.Error.Code != "plugin_configuration" {
		t.Fatal(got)
	}
}

func TestInterpreterPassesThroughHostError(t *testing.T) {
	cause := &sdk.Error{Code: "action_timeout", Message: "Action exceeded its timeout.", Status: 504}
	if got := commandFailure(errors.Join(cause)); got.Error != cause {
		t.Fatal(got)
	}
}
