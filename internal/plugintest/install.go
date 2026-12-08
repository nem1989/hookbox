// Package plugintest builds real plugin packages for integration tests.
package plugintest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"testing"
)

func Install(t *testing.T, ids ...string) string {
	t.Helper()
	return install(t, "plugins", ids...)
}

func InstallExample(t *testing.T, id string) string {
	t.Helper()
	return install(t, "examples/plugins", id)
}

func install(t *testing.T, source string, ids ...string) string {
	t.Helper()
	_, here, _, _ := runtime.Caller(0)
	repo := filepath.Join(filepath.Dir(here), "..", "..")
	root := t.TempDir()
	for _, id := range ids {
		dir := filepath.Join(root, id)
		if e := os.Mkdir(dir, 0700); e != nil {
			t.Fatal(e)
		}
		b, e := os.ReadFile(filepath.Join(repo, source, id, "plugin.json"))
		if e != nil {
			t.Fatal(e)
		}
		if e = os.WriteFile(filepath.Join(dir, "plugin.json"), b, 0600); e != nil {
			t.Fatal(e)
		}
		module := filepath.Join(dir, "plugin.wasm")
		cmd := exec.Command("go", "build", "-trimpath", "-buildmode=c-shared", "-o", module, "./"+source+"/"+id)
		cmd.Dir = repo
		cmd.Env = append(os.Environ(), "GOOS=wasip1", "GOARCH=wasm", "CGO_ENABLED=0")
		if b, e := cmd.CombinedOutput(); e != nil {
			t.Fatalf("build %s: %v: %s", id, e, b)
		}
	}
	t.Setenv("HOOKBOX_PLUGIN_DIR", root)
	return root
}
