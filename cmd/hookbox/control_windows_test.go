package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"

	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/svc"
)

func TestServiceConfigPaths(t *testing.T) {
	exe := `C:\Program Files\Hookbox\hookbox.exe`
	config := `D:\Hookbox config\two ports.yaml`
	for _, args := range [][]string{
		{exe, "--service", "--config", config},
		{exe, "--config", config, "--admin-listen", "127.0.0.1:7087"},
	} {
		s := installedService{present: true, command: windows.ComposeCommandLine(args)}
		got, _, err := s.paths("")
		if err != nil || got != config {
			t.Fatalf("configuration: %q, err=%v", got, err)
		}
	}
	s := installedService{present: true, command: windows.ComposeCommandLine([]string{exe, "--service"})}
	if got, _, err := s.paths(""); err != nil || got != filepath.Join(filepath.Dir(exe), "config.yaml") {
		t.Fatalf("default configuration: %q, err=%v", got, err)
	}
}

func TestNormalizeServiceAccount(t *testing.T) {
	for _, c := range []struct{ input, account, password string }{
		{"", `NT AUTHORITY\LocalService`, ""},
		{"networkservice", `NT AUTHORITY\NetworkService`, ""},
		{"LocalSystem", "LocalSystem", ""},
		{"listener", `.\listener`, "fixture"},
		{`LAB\listener`, `LAB\listener`, "fixture"},
	} {
		got, err := normalizeAccount(serviceAccount{c.input, "fixture"})
		if err != nil || got != (serviceAccount{c.account, c.password}) {
			t.Fatalf("account %q: %#v %v", c.input, got, err)
		}
	}
}

func TestRuntimeExclusion(t *testing.T) {
	release, err := acquireRuntime()
	if err != nil {
		t.Fatal(err)
	}
	duplicate := make(chan error, 1)
	go func() {
		unlock, err := acquireRuntime()
		if err == nil {
			unlock()
		}
		duplicate <- err
	}()
	if err := <-duplicate; err == nil {
		t.Error("another process thread acquired the runtime mutex")
	}
	release()
	release, err = acquireRuntime()
	if err != nil {
		t.Fatal(err)
	}
	release()
}

func TestOfflineYAMLChecksRevisionAndValidation(t *testing.T) {
	s, err := queryInstalled(false)
	if err != nil {
		t.Fatal(err)
	}
	if s.present && s.state != svc.Stopped {
		t.Skip("an installed Hookbox service is active")
	}
	file := filepath.Join(t.TempDir(), "config.yaml")
	var original bytes.Buffer
	if err := readDesktopConfig(file, &original); err != nil {
		t.Fatal(err)
	}
	digest := fmt.Sprintf("%x", sha256.Sum256(original.Bytes()))
	const changed = "general: {port: 17001, admin_port: 17002, admin_allow_remote: true}\nwebhook: {}\nsecurity: {}\n"
	save := func(version, src string) error {
		request, _ := json.Marshal(map[string]string{"sha256": version, "yaml": src})
		return saveDesktopConfig(file, bytes.NewReader(request))
	}
	if err := save(digest, "general: [\n"); err == nil {
		t.Fatal("saved invalid YAML")
	}
	if err := save(digest, changed); err != nil {
		t.Fatal(err)
	}
	if err := save(digest, original.String()); err == nil {
		t.Fatal("saved stale YAML")
	}
	if got, _ := os.ReadFile(file); string(got) != changed {
		t.Fatalf("unexpected YAML: %s", got)
	}
	if got := configuredPanel(file, ""); got != "http://127.0.0.1:17002/" {
		t.Fatal(got)
	}
}

func TestServiceReportsRunningAfterReady(t *testing.T) {
	bound := make(chan struct{})
	service := &service{start: func(ctx context.Context, ready func()) error {
		<-bound
		ready()
		<-ctx.Done()
		return nil
	}}
	requests := make(chan svc.ChangeRequest, 1)
	changes := make(chan svc.Status, 4)
	done := make(chan uint32, 1)
	go func() { _, code := service.Execute(nil, requests, changes); done <- code }()
	wait := func(want svc.State) {
		t.Helper()
		select {
		case got := <-changes:
			if got.State != want {
				t.Fatalf("state %d, want %d", got.State, want)
			}
		case <-time.After(3 * time.Second):
			t.Fatal("missing service status")
		}
	}
	wait(svc.StartPending)
	close(bound)
	wait(svc.Running)
	requests <- svc.ChangeRequest{Cmd: svc.Stop}
	wait(svc.StopPending)
	select {
	case code := <-done:
		if code != 0 {
			t.Fatal(code)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("service failed to stop")
	}
}
