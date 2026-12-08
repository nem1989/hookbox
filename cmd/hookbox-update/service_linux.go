package main

import (
	"errors"
	"os/exec"
	"strings"
)

func serviceRunning(name string) (bool, error) {
	cmd := exec.Command("systemctl", "show", "--property=ActiveState", "--value", "--", name)
	b, e := cmd.Output()
	if e != nil {
		return false, e
	}
	switch strings.TrimSpace(string(b)) {
	case "active":
		return true, nil
	case "inactive", "failed":
		return false, nil
	}
	return false, errors.New("service is changing state")
}
func serviceState(name string, on bool) error {
	action := "stop"
	if on {
		action = "start"
	}
	return command(".", "systemctl", action, "--", name)
}
