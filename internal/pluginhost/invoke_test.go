package pluginhost

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"testing"

	"github.com/nem1989/hookbox/internal/runner"
	"github.com/nem1989/hookbox/sdk"
)

func fixtureWASM(t *testing.T) []byte {
	t.Helper()
	module := filepath.Join(t.TempDir(), "fixture.wasm")
	cmd := exec.Command("go", "build", "-trimpath", "-buildmode=c-shared", "-o", module, "./testdata/fixture")
	cmd.Env = append(os.Environ(), "GOOS=wasip1", "GOARCH=wasm", "CGO_ENABLED=0")
	if b, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("build fixture: %v: %s", err, b)
	}
	data, err := os.ReadFile(module)
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func TestWASMProtocolFailuresAndCapabilities(t *testing.T) {
	module, err := compileWASM(fixtureWASM(t))
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		name, operation, code string
		timeout               float64
		permissions           []string
	}{
		{"trap", "execute", "plugin_failed", 5, nil},
		{"limit", "execute", "plugin_protocol", 5, nil},
		{"cpu", "execute", "action_timeout", .5, nil},
		{"sleep", "execute", "action_timeout", .5, nil},
		{"structured", "execute", "no_item", 5, nil},
		{"command", "execute", "plugin_permission", 5, nil},
		{"command", "validate_action", "plugin_permission", 5, []string{"run_command"}},
	} {
		t.Run(tc.name+"/"+tc.operation, func(t *testing.T) {
			m := Manifest{module: module, Permissions: tc.permissions}
			_, err := m.Call(context.Background(), sdk.Request{
				Operation: tc.operation, BaseDir: t.TempDir(), Timeout: tc.timeout, MaxOutput: 16,
				Action: json.RawMessage(`"` + tc.name + `"`),
			})
			var failure *runner.Error
			if !errors.As(err, &failure) || failure.Code != tc.code {
				t.Fatalf("want %s, got %v", tc.code, err)
			}
		})
	}
	for _, input := range []string{
		`{"api_version":1}`, `{"api_version":2} {}`, `{"api_version":2,"error":{"status":200}}`,
	} {
		if _, err := decodeResponse([]byte(input)); !errors.Is(err, protocolError) {
			t.Fatalf("accepted %s", input)
		}
	}
	if _, err := compileWASM([]byte("not a module")); err == nil {
		t.Fatal("accepted non-WASM file")
	}
}
