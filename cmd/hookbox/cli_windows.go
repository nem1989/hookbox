package main

import (
	"context"
	"fmt"
	"os"

	"golang.org/x/sys/windows"
)

var consoleKernel = windows.NewLazySystemDLL("kernel32.dll")
var attachConsole = consoleKernel.NewProc("AttachConsole")
var setConsoleCtrlHandler = consoleKernel.NewProc("SetConsoleCtrlHandler")
var lateConsole bool

func prepareCommandLine(options launchOptions, parseFailed bool) {
	// Desktop and SCM modes must stay detached. The graphical worker has
	// its own stdin/stdout pipes and must never attach to the GUI's parent.
	if options.service || options.desktopLocal || options.elevated != "" {
		return
	}
	if parseFailed || options.noGUI || options.check || options.generate ||
		options.initialize || options.reset || options.migrate || options.status ||
		options.readConfig || options.writeConfig || options.op != "" {
		lateConsole = attachParentConsole(options.noGUI)
	}
}

func attachParentConsole(foreground bool) bool {
	type standardHandle struct {
		id       uint32
		stream   **os.File
		device   string
		original windows.Handle
	}
	streams := []standardHandle{
		{id: windows.STD_INPUT_HANDLE, stream: &os.Stdin, device: "CONIN$"},
		{id: windows.STD_OUTPUT_HANDLE, stream: &os.Stdout, device: "CONOUT$"},
		{id: windows.STD_ERROR_HANDLE, stream: &os.Stderr, device: "CONOUT$"},
	}
	needsConsole := foreground
	for i := range streams {
		streams[i].original = usableStandardHandle(streams[i].id)
		needsConsole = needsConsole || streams[i].original == 0
	}
	if !needsConsole {
		return false
	}
	const attachParentProcess = 0xffffffff
	if ok, _, _ := attachConsole.Call(attachParentProcess); ok == 0 {
		return false
	}
	for _, std := range streams {
		if std.original != 0 {
			// AttachConsole may replace a process's standard handles.
			// Keep any redirection installed by the calling shell.
			_ = windows.SetStdHandle(std.id, std.original)
			continue
		}
		if handle := usableStandardHandle(std.id); handle != 0 {
			*std.stream = os.NewFile(uintptr(handle), std.device)
			continue
		}
		// STARTF_USESTDHANDLES can leave a handle null after attachment.
		if file, err := os.OpenFile(std.device, os.O_RDWR, 0); err == nil {
			*std.stream = file
			_ = windows.SetStdHandle(std.id, windows.Handle(file.Fd()))
		}
	}
	return true
}

func usableStandardHandle(id uint32) windows.Handle {
	h, err := windows.GetStdHandle(id)
	if err != nil || h == 0 || h == windows.InvalidHandle {
		return 0
	}
	if _, err := windows.GetFileType(h); err != nil {
		return 0
	}
	return h
}

func runWindowsForeground(start func(context.Context) error) error {
	if !lateConsole {
		return consoleRun(start)
	}
	// Attaching a console resets the control handler registered by Go at
	// process startup. Install one for the explicitly requested CLI server.
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	stopped := make(chan struct{})
	callback := windows.NewCallback(func(event uint32) uintptr {
		switch event {
		case windows.CTRL_C_EVENT, windows.CTRL_BREAK_EVENT:
			cancel()
		case windows.CTRL_CLOSE_EVENT, windows.CTRL_LOGOFF_EVENT, windows.CTRL_SHUTDOWN_EVENT:
			cancel()
			<-stopped
		default:
			return 0
		}
		return 1
	})
	if ok, _, err := setConsoleCtrlHandler.Call(callback, 1); ok == 0 {
		return fmt.Errorf("register Windows console control handler: %w", err)
	}
	defer func() {
		close(stopped)
		_, _, _ = setConsoleCtrlHandler.Call(callback, 0)
	}()
	return start(ctx)
}
