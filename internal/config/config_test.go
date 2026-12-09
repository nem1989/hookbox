package config

import (
	"path/filepath"
	"strings"
	"testing"
)

const fixture = "webhook:\n  test:\n    actions:\n      - type: command\n        command: [echo, '${ARG}']\nsecurity:\n  roles:\n    r: [test]\n"

func TestListenerPorts(t *testing.T) {
	for _, test := range []struct {
		name string
		general string
		webhook, admin int
	}{
		{"legacy defaults", "{}", 8080, 8081},
		{"legacy custom webhook", "{port: 8090}", 8090, 8081},
		{"independent", "{port: 8090, admin_port: 8091}", 8090, 8091},
		{"admin only", "{admin_port: 65535}", 8080, 65535},
		{"lowest port", "{admin_port: 1}", 8080, 1},
		{"zero", "{admin_port: 0}", 0, 0},
		{"negative", "{admin_port: -1}", 0, 0},
		{"overflow", "{admin_port: 65536}", 0, 0},
		{"invalid type", "{admin_port: '8081'}", 0, 0},
	} {
		t.Run(test.name, func(t *testing.T) {
			raw := []byte("general: " + test.general + "\nwebhook: {}\nsecurity: {}\n")
			cfg, err := Load(raw, t.TempDir())
			if test.admin == 0 {
				if err == nil { t.Fatal("expected invalid port to be rejected") }
				return
			}
			if err != nil { t.Fatal(err) }
			if cfg.General.Port != test.webhook || cfg.General.AdminPort != test.admin {
				t.Fatalf("got webhook port %d and management port %d", cfg.General.Port, cfg.General.AdminPort)
			}
		})
	}
}

func TestAdminAllowRemote(t *testing.T) {
	for _, tt := range []struct {
		name, general string
		want, invalid bool
	}{
		{name: "legacy", general: "{}"},
		{name: "loopback", general: "{admin_allow_remote: false}"},
		{name: "network", general: "{admin_allow_remote: true}", want: true},
		{name: "invalid type", general: "{admin_allow_remote: 'true'}", invalid: true},
	} {
		t.Run(tt.name, func(t *testing.T) {
			cfg, err := Load([]byte("general: "+tt.general+"\nwebhook: {}\nsecurity: {}\n"), t.TempDir())
			if tt.invalid {
				if err == nil {
					t.Fatal("expected a non-boolean value to be rejected")
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			if cfg.General.AdminAllowRemote != tt.want {
				t.Fatalf("admin_allow_remote = %v, want %v", cfg.General.AdminAllowRemote, tt.want)
			}
		})
	}
}

func TestConfiguration(t *testing.T) {
	t.Setenv("ARG","value: [1]")
	dir:=t.TempDir()
	cfg,err:=Load([]byte(fixture),dir)
	if err!=nil {t.Fatal(err)}
	h:=cfg.Hooks["test"]
	if h.Path!="/hooks/test" || !h.Enabled || h.Actions[0].Cwd!=filepath.Clean(dir) || h.Actions[0].Command[1]!="value: [1]" { t.Fatal("incorrect defaults or expansion") }
	for _,bad:=range []string{
		fixture+"security: {}\n",
		strings.Replace(fixture,"type: command","type: command\n        url: https://example.org",1),
		strings.Replace(fixture,"r: [test]","r: [missing]",1),
		fixture+"---\n{}\n",
	}{if _,err:=Load([]byte(bad),dir);err==nil {t.Error("accepted invalid configuration")}}
}
