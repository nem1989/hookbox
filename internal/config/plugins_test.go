package config

import (
	"github.com/nem1989/hookbox/internal/plugintest"
	"strings"
	"testing"
)

func TestGroupsAndInterpreterSettings(t *testing.T) {
	plugintest.Install(t, "python")
	source := `webhook:
  sample:
    groups: [infra]
    allowed_methods: [PATCH]
    actions: [{type: plugin, plugin: python, settings: {version: v3, script_path: test.py}}]
security:
  roles: {r: {groups: [infra]}}
plugins:
  python: {enabled: true, settings: {versions: [{id: v3, executable: '/opt/python/bin/python'}], arguments: [-u]}}
`
	// Windows can inspect a Linux catalog before deployment.
	c, e := Load([]byte(source), t.TempDir())
	if e != nil {
		t.Fatal(e)
	}
	if c.Hooks["sample"].Methods[0] != "PATCH" || c.Security.GroupRoles["r"][0] != "infra" {
		t.Fatal("legacy role or methods lost")
	}
	for _, bad := range [][2]string{{"arguments: [-u]", "arguments: [-m]"}, {"version: v3", "version: typo"}, {"script_path: test.py", "script_path: test.cmd"}, {"r: {groups: [infra]}", "r: {groups: [other]}"}} {
		if _, e := Load([]byte(strings.Replace(source, bad[0], bad[1], 1)), "."); e == nil {
			t.Fatal(bad)
		}
	}
}
