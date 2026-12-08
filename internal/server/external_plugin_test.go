package server

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"

	"github.com/nem1989/hookbox/internal/config"
	"github.com/nem1989/hookbox/internal/plugintest"
)

func TestThirdPartyWASMViaWebhook(t *testing.T) {
	plugintest.InstallExample(t, "greeting")
	src := fmt.Sprintf(`plugins: {greeting: {enabled: true, settings: {prefix: Hello}}}
webhook:
  greet: {actions: [{type: plugin, plugin: greeting, templates_enabled: true, settings: {name: '{{ payload.name }}'}}]}
security:
  roles: {r: [greet]}
  users: {u: {roles: [r]}}
  tokens: {t: {user: u, sha256: "%x"}}`, sha256.Sum256([]byte("example-token")))
	c, e := config.Load([]byte(src), t.TempDir())
	if e != nil {
		t.Fatal(e)
	}
	handler := NewHooks(context.Background(), c)
	call := func(token, name string) *httptest.ResponseRecorder {
		payload, _ := json.Marshal(map[string]string{"name": name})
		r := httptest.NewRequest("POST", "/hooks/greet", strings.NewReader(string(payload)))
		r.Header.Set("Authorization", "Bearer "+token)
		r.Header.Set("Content-Type", "application/json")
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, r)
		return w
	}
	if w := call("denied", "Дмитрий"); w.Code != 401 {
		t.Fatal(w.Code)
	}
	var pending sync.WaitGroup
	for _, name := range []string{"Дмитрий", "Zoë", "Михаил", "李"} {
		pending.Add(1)
		go func() {
			defer pending.Done()
			w := call("example-token", name)
			var response struct{ Results []map[string]any }
			if e := json.Unmarshal(w.Body.Bytes(), &response); e != nil || w.Code != 200 || len(response.Results) != 1 || response.Results[0]["greeting"] != "Hello, "+name+"!" || response.Results[0]["plugin"] != "greeting" {
				t.Errorf("greeting for %q: status=%d body=%s err=%v", name, w.Code, w.Body, e)
			}
		}()
	}
	pending.Wait()
	// The same Hookbox executable can also run with an empty installation.
	t.Setenv("HOOKBOX_PLUGIN_DIR", t.TempDir())
	if _, e = config.Load([]byte(src), t.TempDir()); e == nil {
		t.Fatal("missing enabled package accepted")
	}
	if _, e = config.Load([]byte(strings.Replace(src, "enabled: true", "enabled: false", 1)), t.TempDir()); e != nil {
		t.Fatal(e)
	}
}
