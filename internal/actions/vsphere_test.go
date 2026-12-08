package actions

import (
	"context"
	"encoding/json"
	"encoding/pem"
	"fmt"
	"github.com/nem1989/hookbox/internal/config"
	"github.com/nem1989/hookbox/internal/plugintest"
	"github.com/nem1989/hookbox/internal/runner"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
)

func TestVSphereTLSWorkflow(t *testing.T) {
	plugintest.Install(t, "vsphere")
	for _, tc := range []struct {
		name, initial, op, version string
		matches                    int
		race                       bool
		code                       string
		posts                      int
		changed                    bool
	}{
		{"power on", "POWERED_OFF", "power_on", "8.0.3", 1, false, "", 1, true}, {"already on", "POWERED_ON", "power_on", "8.0", 1, false, "", 0, false}, {"power off", "POWERED_ON", "power_off", "8.0", 1, false, "", 1, true}, {"race", "POWERED_OFF", "power_on", "8.0", 1, true, "", 1, false}, {"ambiguous", "POWERED_OFF", "power_on", "8.0", 2, false, "vsphere_vm_ambiguous", 0, false}, {"not found", "POWERED_OFF", "power_on", "8.0", 0, false, "vsphere_vm_not_found", 0, false}, {"wrong version", "POWERED_OFF", "power_on", "7.0", 1, false, "vsphere_version", 0, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			state := tc.initial
			posts, logouts := 0, 0
			var counters sync.Mutex
			name := "Тест & VM"
			up := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				counters.Lock()
				defer counters.Unlock()
				if r.URL.Path == "/api/session" && r.Method == "POST" {
					u, p, _ := r.BasicAuth()
					if u != "tester" || p != "fixture" {
						t.Error("invalid login")
					}
					fmt.Fprint(w, `"session-id"`)
					return
				}
				if r.Header.Get("vmware-api-session-id") != "session-id" || r.Header.Get("Authorization") != "" {
					t.Error("incorrect session headers")
				}
				switch r.URL.Path {
				case "/api/session":
					if r.Method != "DELETE" {
						t.Error(r.Method)
					}
					logouts++
					w.WriteHeader(204)
				case "/api/appliance/system/version":
					json.NewEncoder(w).Encode(map[string]string{"version": tc.version})
				case "/api/vcenter/vm":
					if r.URL.Query().Get("names") != name {
						t.Error("lookup did not encode exact name")
					}
					matches := []map[string]string{}
					for i := 0; i < tc.matches; i++ {
						matches = append(matches, map[string]string{"name": name, "vm": "vm-47"})
					}
					json.NewEncoder(w).Encode(matches)
				case "/api/vcenter/vm/vm-47/power":
					if r.Method == "GET" {
						json.NewEncoder(w).Encode(map[string]string{"state": state})
						return
					}
					posts++
					if (tc.op == "power_on" && r.URL.Query().Get("action") != "start") || (tc.op == "power_off" && r.URL.Query().Get("action") != "stop") {
						t.Error("wrong power operation")
					}
					state = "POWERED_ON"
					if tc.op == "power_off" {
						state = "POWERED_OFF"
					}
					if tc.race {
						w.WriteHeader(400)
						fmt.Fprint(w, `{"error_type":"ALREADY_IN_DESIRED_STATE"}`)
					} else {
						w.WriteHeader(204)
					}
				default:
					t.Errorf("unexpected path %s", r.URL.Path)
					http.NotFound(w, r)
				}
			}))
			defer up.Close()
			dir := t.TempDir()
			if err := os.WriteFile(filepath.Join(dir, "ca.pem"), pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: up.Certificate().Raw}), 0600); err != nil {
				t.Fatal(err)
			}
			cfg, e := config.Load([]byte(fmt.Sprintf(`plugins:
  vsphere: {enabled: true, settings: {vcenters: [{id: lab, url: %s, username: tester, password: fixture, ca_file: ca.pem}]}}
webhook:
  test:
    actions: [{type: plugin, plugin: vsphere, settings: {vcenter: lab, operation: %s, vm_name_source: payload, vm_name_pointer: "/a~1b/0/name"}}]
security: {}`, up.URL, tc.op)), dir)
			if e != nil {
				t.Fatal(e)
			}
			res, e := Execute(context.Background(), cfg.Hooks["test"].Actions[0], json.RawMessage(`{"a/b":[{"name":"Тест & VM"}]}`), true)
			if tc.code != "" {
				if e == nil || e.(*Error).Code != tc.code {
					t.Fatal(e)
				}
			} else if e != nil || res["changed"] != tc.changed {
				t.Fatal(res, e)
			}
			counters.Lock()
			defer counters.Unlock()
			if posts != tc.posts || logouts != 1 {
				t.Fatalf("posts=%d logouts=%d", posts, logouts)
			}
		})
	}
}
func TestTemplateRequestIsolation(t *testing.T) {
	a := config.Action{Type: "command", Templates: true, Timeout: 1, MaxOutput: 100, Command: []string{"literal", "{{ payload.list[0]['ключ'] | urlencode }}", "{{payload.missing | default('no|value')}}", "{{payload.list | tojson}}"}}
	want := "x%20%26%20y"
	b, e := prepare(a, []byte(`{"list":[{"ключ":"x & y"}]}`))
	if e != nil || b.Command[1] != want || b.Command[2] != "no|value" || !strings.Contains(b.Command[3], "ключ") || !strings.Contains(a.Command[1], "{{") {
		t.Fatal(b.Command, e)
	}
	if got := runner.DecodeOutput([]byte{0xcf, 0xf0}, "cp1251"); got != "Пр" {
		t.Fatal(got)
	}
}
func TestDisabledPlugin(t *testing.T) {
	a := config.Action{Type: "plugin", Plugin: "python", Enabled: true, Templates: true}
	res, e := Execute(context.Background(), a, []byte("null"), false)
	if e != nil || res["reason"] != "plugin_disabled" {
		t.Fatal(res, e)
	}
}
