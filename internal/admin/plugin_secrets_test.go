package admin

import (
	"bytes"
	"os"
	"path/filepath"
	"testing"

	"github.com/nem1989/hookbox/internal/plugintest"
)

func TestThirdPartySecretBinding(t *testing.T) {
	root := plugintest.InstallExample(t, "greeting")
	folder := filepath.Join(root, "greeting")
	manifest := `{"api_version":2,"id":"greeting","name":"Greeting","entrypoint":"plugin.wasm","secrets":[{"field":"api_key","bind":["account"]}]}`
	if e := os.WriteFile(filepath.Join(folder, "plugin.json"), []byte(manifest), 0600); e != nil {
		t.Fatal(e)
	}
	cfg := []byte("plugins: {greeting: {enabled: false, settings: {api_key: fixture-value, account: fixture-account}}}")
	public, e := publicConfig(cfg)
	if e != nil || bytes.Contains(public, []byte("fixture-value")) || !bytes.Contains(public, []byte("api_key_set")) {
		t.Fatal("redaction", e)
	}
	saved, e := restoreConfig(public, cfg)
	if e != nil || !bytes.Contains(saved, []byte("fixture-value")) {
		t.Fatal("retention", e)
	}
	if _, e := restoreConfig(bytes.ReplaceAll(public, []byte("fixture-account"), []byte("different")), cfg); e == nil {
		t.Fatal("reused a bound credential after changing the account")
	}
	t.Setenv("HOOKBOX_PLUGIN_DIR", t.TempDir())
	public, e = publicConfig(cfg)
	if e != nil || bytes.Contains(public, []byte("fixture-value")) {
		t.Fatal("missing plugin disclosed settings")
	}
	saved, e = restoreConfig(public, cfg)
	if e != nil || !bytes.Contains(saved, []byte("fixture-value")) {
		t.Fatal("missing plugin lost settings", e)
	}
}
