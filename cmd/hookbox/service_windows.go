package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"unsafe"

	"github.com/nem1989/hookbox/internal/desktop"
	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/svc"
)

const serviceName = "Hookbox"

var guiStartup bool

func dispatch(o launchOptions, out io.Writer) error {
	consoleUtility := o.check || o.migrate || o.initialize || o.reset
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	if consoleUtility || o.noGUI {
		if o.file == "" {
			o.file = "config.yaml"
		}
	} else if o.file == "" {
		o.file = filepath.Join(filepath.Dir(exe), "config.yaml")
	}
	o.file, err = filepath.Abs(o.file)
	if err != nil {
		return err
	}
	switch {
	case consoleUtility:
		return runServer(context.Background(), o, out, nil)
	case o.status:
		return reportDesktopStatus(o.file, out)
	case o.readConfig:
		return readDesktopConfig(o.file, out)
	case o.writeConfig:
		return saveDesktopConfig(o.file, os.Stdin)
	case o.op != "":
		return serviceOp(exe, o.file, o.op, os.Stdin, out)
	case o.elevated != "":
		return launchDesktop(exe, o.file, o.elevated)
	case o.desktopLocal:
		return runForeground(o, out)
	}
	isService, err := svc.IsWindowsService()
	if err != nil {
		return err
	}
	if isService {
		s := &service{start: func(ctx context.Context, ready func()) error {
			release, err := acquireRuntime()
			if err != nil {
				return err
			}
			defer release()
			return runServer(ctx, o, out, ready)
		}}
		if err := svc.Run(serviceName, s); err != nil {
			return err
		}
		return s.err
	}
	if o.service {
		return errors.New("--service requires the Windows Service Control Manager")
	}
	if o.noGUI {
		return runForeground(o, out)
	}

	// A damaged or missing explicit YAML is recoverable in the desktop editor.
	return launchDesktop(exe, o.file, "")
}

func launchDesktop(exe, file, elevated string) error {
	guiStartup = elevated == ""
	if err := detachConsole(); err != nil {
		return err
	}
	return desktop.Run(exe, file, elevated)
}

func runForeground(o launchOptions, out io.Writer) error {
	release, err := acquireRuntime()
	if err != nil {
		return err
	}
	defer release()
	installed, err := queryInstalled(false)
	if err != nil {
		return err
	}
	if installed.present {
		return errors.New("Hookbox is installed as a Windows service. Start it from the service menu.")
	}
	return runWindowsForeground(func(ctx context.Context) error {
		if !o.desktopLocal {
			return runServer(ctx, o, out, nil)
		}
		ctx, cancel := context.WithCancel(ctx)
		defer cancel()
		go func() { _, _ = io.Copy(io.Discard, os.Stdin); cancel() }()
		if err := ensureDesktopConfig(o.file); err != nil {
			return err
		}
		if ctx.Err() != nil {
			return nil
		}
		return runServer(ctx, o, out, nil)
	})
}

func acquireRuntime() (func(), error) {
	const modify = 0x0001
	// The same mutex covers desktop, headless, service startup and SCM installation,
	// across Windows login sessions and service accounts.
	sd, err := windows.SecurityDescriptorFromString("D:(A;;0x100001;;;AU)(A;;0x100001;;;SY)(A;;0x100001;;;LS)(A;;0x100001;;;NS)")
	if err != nil {
		return nil, err
	}
	attributes := windows.SecurityAttributes{Length: uint32(unsafe.Sizeof(windows.SecurityAttributes{})), SecurityDescriptor: sd}
	name := windows.StringToUTF16Ptr("Global\\Hookbox.Runtime.757BDA88")
	handle, err := windows.CreateMutexEx(&attributes, name, 0, windows.SYNCHRONIZE|modify)
	if err != nil && !errors.Is(err, windows.ERROR_ALREADY_EXISTS) {
		return nil, err
	}
	runtime.LockOSThread()
	state, err := windows.WaitForSingleObject(handle, 0)
	if err != nil || state != windows.WAIT_OBJECT_0 && state != windows.WAIT_ABANDONED {
		runtime.UnlockOSThread()
		_ = windows.CloseHandle(handle)
		if err != nil {
			return nil, err
		}
		return nil, errors.New("Hookbox is already running on this computer. Stop the active session first.")
	}
	return func() {
		_ = windows.ReleaseMutex(handle)
		_ = windows.CloseHandle(handle)
		runtime.UnlockOSThread()
	}, nil
}

var freeConsole = windows.NewLazySystemDLL("kernel32.dll").NewProc("FreeConsole")
var winUser = windows.NewLazySystemDLL("user32.dll")

func detachConsole() error {
	// When Explorer created the console just for Hookbox, detaching
	// closes it even if Windows Terminal is the console host.
	if ok, _, err := freeConsole.Call(); ok == 0 {
		return fmt.Errorf("detach Windows console: %w", err)
	}
	return nil
}

func showStartupError(err error) {
	if !guiStartup {
		return
	}
	message, _ := windows.UTF16PtrFromString(err.Error())
	title := windows.StringToUTF16Ptr("Hookbox")
	_, _, _ = winUser.NewProc("MessageBoxW").Call(0, uintptr(unsafe.Pointer(message)), uintptr(unsafe.Pointer(title)), 0x10)
}

type service struct {
	start func(context.Context, func()) error
	err   error
}

func (s *service) Execute(_ []string, requests <-chan svc.ChangeRequest, changes chan<- svc.Status) (bool, uint32) {
	state := svc.Status{State: svc.StartPending, WaitHint: 20000}
	changes <- state
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	ready := make(chan struct{})
	done := make(chan error, 1)
	go func() { done <- s.start(ctx, func() { close(ready) }) }()
	for {
		select {
		case <-ready:
			ready = nil
			if state.State == svc.StartPending {
				state = svc.Status{State: svc.Running, Accepts: svc.AcceptStop | svc.AcceptShutdown}
				changes <- state
			}
		case s.err = <-done:
			if s.err != nil {
				_, _ = fmt.Fprintln(os.Stderr, s.err)
				return false, uint32(windows.ERROR_SERVICE_SPECIFIC_ERROR)
			}
			return false, 0
		case req, open := <-requests:
			if !open {
				cancel()
				requests = nil
				continue
			}
			switch req.Cmd {
			case svc.Interrogate:
				changes <- state
			case svc.Stop, svc.Shutdown:
				state = svc.Status{State: svc.StopPending, WaitHint: 20000}
				changes <- state
				cancel()
			}
		}
	}
}
