package desktop

import (
	"archive/zip"
	"bytes"
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestUnpackNestedRuntime(t *testing.T) {
	var out bytes.Buffer
	writer := zip.NewWriter(&out)
	if _, err := writer.Create("dotnet/"); err != nil {
		t.Fatal(err)
	}
	file, err := writer.Create("dotnet/host/fxr/10.0.9/hostfxr.dll")
	if err != nil {
		t.Fatal(err)
	}
	if _, err := file.Write([]byte("fixture")); err != nil {
		t.Fatal(err)
	}
	if err := writer.Close(); err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	if err := unpack(dir, out.Bytes()); err != nil {
		t.Fatal(err)
	}
	if contents, err := os.ReadFile(filepath.Join(dir, "dotnet", "host", "fxr", "10.0.9", "hostfxr.dll")); err != nil || string(contents) != "fixture" {
		t.Fatalf("nested file = %q, err=%v", contents, err)
	}
}

func TestUnpackRejectsWindowsEscapes(t *testing.T) {
	for _, name := range []string{"../outside", "dotnet/../outside", "C:/outside", `dotnet\..\outside`, "dotnet/file:stream", "dotnet/CON"} {
		t.Run(name, func(t *testing.T) {
			var data bytes.Buffer
			w := zip.NewWriter(&data)
			if _, err := w.Create(name); err != nil {
				t.Fatal(err)
			}
			if err := w.Close(); err != nil {
				t.Fatal(err)
			}
			if err := unpack(t.TempDir(), data.Bytes()); err == nil {
				t.Fatal("accepted unsafe archive entry")
			}
		})
	}
}

func TestLaunchRequiresBundledDesktop(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "HookboxDesktop.dll"), []byte("fixture"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := launchCommand(context.Background(), dir, false); err == nil {
		t.Fatal("accepted desktop DLL without any embedded runtime")
	}
}

func TestEmbeddedDesktopRuntime(t *testing.T) {
	if len(payload) == 0 {
		t.Skip("requires hookbox_desktop build tag")
	}
	dir := t.TempDir()
	if err := unpack(dir, payload); err != nil {
		t.Fatal(err)
	}
	t.Setenv("DOTNET_ROOT", filepath.Join(dir, "missing-global-runtime"))
	t.Setenv("DOTNET_ROOT_X64", filepath.Join(dir, "missing-global-runtime"))
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	cmd, err := launchCommand(ctx, dir, true, "--verify-runtime")
	if err != nil {
		t.Fatal(err)
	}
	output, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("desktop runtime probe failed: %v\n%s", err, output)
	}
	if filepath.Base(cmd.Path) == "dotnet.exe" {
		used := filepath.Clean(strings.TrimSpace(string(output)))
		privateRoot := filepath.Join(dir, "dotnet", "shared", "Microsoft.NETCore.App") + string(filepath.Separator)
		if !strings.HasPrefix(strings.ToLower(used), strings.ToLower(privateRoot)) {
			t.Fatalf("desktop used %q, expected runtime under %q", used, privateRoot)
		}
	}
}
