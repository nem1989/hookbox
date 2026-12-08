package desktop

import (
	"archive/zip"
	"bytes"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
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
	if err := unpack(dir); err != nil {
		return err
	}
	args := []string{"--host", exe, "--config", config}
	if elevated != "" {
		args = append(args, "--elevated", elevated)
	}
	launch := filepath.Join(dir, "HookboxDesktop.exe")
	if _, err := os.Stat(launch); errors.Is(err, os.ErrNotExist) {
		programs, err := windows.KnownFolderPath(windows.FOLDERID_ProgramFiles, 0)
		if err != nil {
			return err
		}
		launch = filepath.Join(programs, "dotnet", "dotnet.exe")
		args = append([]string{filepath.Join(dir, "HookboxDesktop.dll")}, args...)
	}
	cmd := exec.Command(launch, args...)
	cmd.Dir = dir
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: windows.CREATE_NO_WINDOW}
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("Windows desktop: %w", err)
	}
	return nil
}

func unpack(dir string) error {
	archive, err := zip.NewReader(bytes.NewReader(payload), int64(len(payload)))
	if err != nil {
		return err
	}
	for _, file := range archive.File {
		if !filepath.IsLocal(file.Name) || filepath.Base(file.Name) != file.Name || !file.Mode().IsRegular() {
			return fmt.Errorf("invalid file in embedded desktop: %q", file.Name)
		}
		src, err := file.Open()
		if err != nil {
			return err
		}
		dest, err := os.OpenFile(filepath.Join(dir, file.Name), os.O_CREATE|os.O_WRONLY|os.O_EXCL, 0600)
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
