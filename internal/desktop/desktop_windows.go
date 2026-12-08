package desktop

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"unsafe"

	"golang.org/x/sys/windows"
)

func Run(exe, config, elevated string) error {
	if len(payload) == 0 {
		return errors.New("this development binary has no Windows desktop. Build with build-windows.ps1 or use --no-gui")
	}
	dir, err := stagingDirectory(elevated != "")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)
	if err := unpack(dir, payload); err != nil {
		return err
	}
	args := []string{"--host", exe, "--config", config}
	if elevated != "" {
		args = append(args, "--elevated", elevated)
	}
	cmd, err := launchCommand(context.Background(), dir, elevated != "", args...)
	if err != nil {
		return err
	}
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("Windows desktop: %w", err)
	}
	return nil
}

func launchCommand(ctx context.Context, dir string, elevated bool, args ...string) (*exec.Cmd, error) {
	launch := filepath.Join(dir, "HookboxDesktop.exe")
	runtimeRoot := ""
	if info, err := os.Stat(launch); errors.Is(err, os.ErrNotExist) {
		runtimeRoot = filepath.Join(dir, "dotnet")
		launch = filepath.Join(runtimeRoot, "dotnet.exe")
		dll := filepath.Join(dir, "HookboxDesktop.dll")
		for _, required := range []string{launch, dll} {
			info, err := os.Stat(required)
			if err != nil || !info.Mode().IsRegular() {
				return nil, fmt.Errorf("Windows desktop package is missing %s", filepath.Base(required))
			}
		}
		args = append([]string{dll}, args...)
	} else if err != nil {
		return nil, err
	} else if !info.Mode().IsRegular() {
		return nil, errors.New("invalid Windows desktop executable")
	}
	cmd := exec.CommandContext(ctx, launch, args...)
	cmd.Dir = dir
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: windows.CREATE_NO_WINDOW}
	for _, entry := range os.Environ() {
		if !elevated || !runtimeOverride(entry) {
			cmd.Env = append(cmd.Env, entry)
		}
	}
	cmd.Env = append(cmd.Env, "DOTNET_BUNDLE_EXTRACT_BASE_DIR="+filepath.Join(dir, "apphost"))
	if runtimeRoot != "" {
		cmd.Env = append(cmd.Env, "DOTNET_ROOT="+runtimeRoot, "DOTNET_ROOT_X64="+runtimeRoot)
	}
	return cmd, nil
}

func runtimeOverride(entry string) bool {
	name, _, _ := strings.Cut(entry, "=")
	name = strings.ToUpper(name)
	for _, prefix := range []string{"DOTNET_", "CORECLR_", "COREHOST_", "COMPLUS_", "COR_"} {
		if strings.HasPrefix(name, prefix) {
			return true
		}
	}
	return false
}

func unpack(dir string, data []byte) error {
	archive, err := zip.NewReader(bytes.NewReader(data), int64(len(data)))
	if err != nil {
		return err
	}
	for _, file := range archive.File {
		name := strings.TrimSuffix(file.Name, "/")
		if !fs.ValidPath(name) || name == "." || strings.ContainsAny(name, `\:`) || !filepath.IsLocal(filepath.FromSlash(name)) {
			return fmt.Errorf("invalid file in embedded desktop: %q", file.Name)
		}
		path := filepath.Join(dir, filepath.FromSlash(name))
		if file.Mode().IsDir() {
			if err := os.MkdirAll(path, 0700); err != nil {
				return err
			}
			continue
		}
		if !file.Mode().IsRegular() {
			return fmt.Errorf("invalid file type in embedded desktop: %q", file.Name)
		}
		if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			return err
		}
		src, err := file.Open()
		if err != nil {
			return err
		}
		dest, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_EXCL, 0600)
		if err != nil {
			src.Close()
			return err
		}
		_, writeErr := io.Copy(dest, src)
		if err := errors.Join(writeErr, src.Close(), dest.Close()); err != nil {
			return err
		}
	}
	return nil
}

func stagingDirectory(elevated bool) (string, error) {
	if !elevated {
		return os.MkdirTemp("", "Hookbox-desktop-")
	}
	if !windows.GetCurrentProcessToken().IsElevated() {
		return "", errors.New("service management requires administrator rights")
	}
	root, err := windows.KnownFolderPath(windows.FOLDERID_ProgramData, 0)
	if err != nil {
		return "", err
	}
	var suffix [16]byte
	if _, err := rand.Read(suffix[:]); err != nil {
		return "", err
	}
	dir := filepath.Join(root, fmt.Sprintf("Hookbox-desktop-%x", suffix))
	name, err := windows.UTF16PtrFromString(dir)
	if err != nil {
		return "", err
	}
	// With consent elevation the split-token user is the same person. An
	// Administrators-only directory also needs an Administrators group owner
	// to prevent the unelevated owner from changing the DACL.
	sd, err := windows.SecurityDescriptorFromString("O:BAD:P(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)")
	if err != nil {
		return "", err
	}
	attrs := windows.SecurityAttributes{Length: uint32(unsafe.Sizeof(windows.SecurityAttributes{})), SecurityDescriptor: sd}
	err = windows.CreateDirectory(name, &attrs)
	runtime.KeepAlive(sd)
	if err != nil {
		return "", err
	}
	return dir, nil
}
