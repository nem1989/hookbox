package actions

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/nem1989/hookbox/internal/config"
	"github.com/nem1989/hookbox/internal/plugintest"
	"github.com/nem1989/hookbox/sdk"
)

func TestRealInterpreters(t *testing.T) {
	plugintest.Install(t, "python", "powershell")
	for _, id := range []string{"powershell", "python"} {
		t.Run(id, func(t *testing.T) {
			exe := id
			if runtime.GOOS != "windows" {
				if id == "powershell" {
					exe = "pwsh"
				} else {
					exe = "python3"
				}
			}
			if id == "powershell" {
				if _, e := exec.LookPath("pwsh"); e == nil {
					exe = "pwsh"
				}
			}
			path, e := exec.LookPath(exe)
			if e != nil {
				t.Skip("interpreter is not installed")
			}
			dir := t.TempDir()
			settings := map[string]any{"version": "test", "stdin_from_payload": true}
			var script string
			if id == "python" {
				settings["script_path"] = "example.py"
				settings["arguments"] = []string{"{{ payload.name }}"}
				settings["env"] = map[string]string{"HOOKBOX_FIXTURE": "test"}
				script = "import sys, json, os\nprint(json.dumps([sys.argv[1], json.load(sys.stdin)['name'], os.environ['HOOKBOX_FIXTURE']], ensure_ascii=False))"
			} else {
				settings["script_path"] = "example.ps1"
				settings["parameters"] = []any{map[string]string{"name": "Name", "value": "{{ payload.name }}"}}
				script = "param([string]$Name)\n[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)\n[Console]::Write($Name)"
			}
			scriptFile := filepath.Join(dir, settings["script_path"].(string))
			if e = os.WriteFile(scriptFile, []byte(script), 0600); e != nil {
				t.Fatal(e)
			}
			doc := map[string]any{"plugins": map[string]any{id: map[string]any{"enabled": true, "settings": map[string]any{"versions": []any{map[string]string{"id": "test", "executable": path}}}}}, "webhook": map[string]any{"test": map[string]any{"actions": []any{map[string]any{"type": "plugin", "plugin": id, "templates_enabled": true, "settings": settings}}}}, "security": map[string]any{}}
			data, _ := json.Marshal(doc)
			cfg, e := config.Load(data, dir)
			if e != nil {
				t.Fatal(e)
			}
			discovered, e := cfg.Installed[id].Call(context.Background(), sdk.Request{
				Operation: "discover", BaseDir: dir,
			})
			if e != nil {
				t.Fatal(e)
			}
			versions, ok := discovered.Result["versions"].([]any)
			if !ok || len(versions) == 0 {
				t.Fatalf("installed %s not discovered through the host: %v", id, discovered.Result)
			}
			action := cfg.Hooks["test"].Actions[0]
			payload := []byte(`{"name":"Тест & VM"}`)
			r, e := Execute(context.Background(), action, payload, true)
			if e != nil {
				t.Fatal(e)
			}
			if !strings.Contains(r["stdout"].(string), "Тест & VM") || r["plugin"] != id || r["status"] != "ok" {
				t.Fatal(r)
			}
			if id == "python" {
				if e := os.WriteFile(scriptFile, []byte("import time\ntime.sleep(20)\n"), 0600); e != nil {
					t.Fatal(e)
				}
				action.Timeout = 1
				ctx, cancel := context.WithTimeout(context.Background(), 6*time.Second)
				defer cancel()
				_, err := Execute(ctx, action, payload, false)
				var actionErr *Error
				if !errors.As(err, &actionErr) || actionErr.Code != "action_timeout" || ctx.Err() != nil {
					t.Fatalf("interpreter timeout was not enforced by the host: %v", err)
				}
			}
		})
	}
}
