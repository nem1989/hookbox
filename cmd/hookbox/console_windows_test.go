package main

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"syscall"
	"testing"
	"unsafe"

	"golang.org/x/sys/windows"
)

func TestCommandLineAttachesWithRedirection(t *testing.T) {
	const stage = "HOOKBOX_TEST_CONSOLE_ATTACH"
	const marker = "Hookbox CLI stdout"
	switch os.Getenv(stage) {
	case "terminal":
		cmd := exec.Command(os.Args[0], "-test.run=^TestCommandLineAttachesWithRedirection$")
		cmd.Env = append(os.Environ(), stage+"=detached")
		cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: windows.DETACHED_PROCESS}
		output, err := cmd.CombinedOutput()
		if err != nil {
			t.Fatalf("detached fixture: %v\n%s", err, output)
		}
		if !bytes.Contains(output, []byte(marker)) {
			t.Fatalf("redirection was lost: %q", output)
		}
	case "detached":
		if consoleProcessCount() != 0 {
			t.Fatal("fixture starts with a console")
		}
		prepareCommandLine(launchOptions{desktopLocal: true}, false)
		prepareCommandLine(launchOptions{}, false)
		if consoleProcessCount() != 0 {
			t.Fatal("desktop mode attached to the console")
		}
		prepareCommandLine(launchOptions{noGUI: true}, false)
		if count := consoleProcessCount(); !lateConsole || count < 2 {
			t.Fatalf("command did not attach to its parent's console, processes=%d", count)
		}
		if _, err := fmt.Fprintln(os.Stdout, marker); err != nil {
			t.Fatal(err)
		}
	default:
		cmd := exec.Command(os.Args[0], "-test.run=^TestCommandLineAttachesWithRedirection$")
		cmd.Env = append(os.Environ(), stage+"=terminal")
		cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: windows.CREATE_NEW_CONSOLE, HideWindow: true}
		if output, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("terminal fixture: %v\n%s", err, output)
		}
	}
}

func consoleProcessCount() uintptr {
	getConsoleProcessList := consoleKernel.NewProc("GetConsoleProcessList")
	var processes [2]uint32
	count, _, _ := getConsoleProcessList.Call(uintptr(unsafe.Pointer(&processes[0])), uintptr(len(processes)))
	return count
}

func TestDesktopDetachesFromConsole(t *testing.T) {
	const child = "HOOKBOX_TEST_CONSOLE_CHILD"
	if os.Getenv(child) != "1" {
		cmd := exec.Command(os.Args[0], "-test.run=^TestDesktopDetachesFromConsole$")
		cmd.Env = append(os.Environ(), child+"=1")
		cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: windows.CREATE_NEW_CONSOLE, HideWindow: true}
		if output, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("console fixture: %v\n%s", err, output)
		}
		return
	}

	getConsoleProcessList := windows.NewLazySystemDLL("kernel32.dll").NewProc("GetConsoleProcessList")
	var processes [2]uint32
	if count, _, err := getConsoleProcessList.Call(uintptr(unsafe.Pointer(&processes[0])), uintptr(len(processes))); count == 0 {
		t.Fatalf("fixture was not attached to its console: %v", err)
	}
	if err := detachConsole(); err != nil {
		t.Fatal(err)
	}
	if count, _, _ := getConsoleProcessList.Call(uintptr(unsafe.Pointer(&processes[0])), uintptr(len(processes))); count != 0 {
		t.Fatalf("still attached to a console with %d processes", count)
	}
	// Shell and desktop-worker launches can already be detached.
	if err := detachConsole(); err != nil {
		t.Fatal(err)
	}
}
