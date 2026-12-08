package pluginhost

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

func TestManifestDiscoveryAndBoundaries(t *testing.T) {
	root := t.TempDir()
	r, e := Scan(root)
	if e != nil || len(r) != 0 {
		t.Fatal(r, e)
	}
	dir := filepath.Join(root, "widget")
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	entry := "plugin.wasm"
	if e = os.WriteFile(filepath.Join(dir, entry), fixtureWASM(t), 0600); e != nil {
		t.Fatal(e)
	}
	for _, tc := range []struct {
		id, path      string
		api           int
		valid, loaded bool
	}{
		{"widget", entry, 2, true, true},
		{"widget", "../other.wasm", 2, false, false},
		{"wrong", entry, 2, false, false},
		{"widget", "missing.wasm", 2, false, false},
		{"widget", "provider.exe", 2, false, false},
		{"widget", "provider.exe", 1, true, false},
	} {
		b, _ := json.Marshal(map[string]any{"api_version": tc.api, "id": tc.id, "name": "Widget", "entrypoint": tc.path})
		if e = os.WriteFile(filepath.Join(dir, "plugin.json"), b, 0600); e != nil {
			t.Fatal(e)
		}
		r, e = Scan(root)
		if (e == nil) != tc.valid {
			t.Fatal(tc, e)
		}
		if e == nil && (r["widget"] != nil) != tc.loaded {
			t.Fatal("unexpected legacy or WASM descriptor")
		}
	}
}
