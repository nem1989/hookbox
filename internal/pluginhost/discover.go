package pluginhost

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
)

func discoverInterpreters(id, base string) []map[string]string {
	var candidates []string
	if id == "powershell" {
		candidates = []string{"pwsh", "powershell"}
		if runtime.GOOS == "windows" {
			more, _ := filepath.Glob(filepath.Join(os.Getenv("ProgramFiles"), "PowerShell", "*", "pwsh.exe"))
			candidates = append(candidates, more...)
		}
	} else {
		candidates = []string{"python3", "python", filepath.Join(base, ".venv", "bin", "python"), filepath.Join(base, ".venv", "Scripts", "python.exe"), filepath.Join(base, "venv", "Scripts", "python.exe")}
		if runtime.GOOS == "windows" {
			more, _ := filepath.Glob(filepath.Join(os.Getenv("LOCALAPPDATA"), "Programs", "Python", "Python*", "python.exe"))
			candidates = append(candidates, more...)
		}
	}
	versions := []map[string]string{}
	seen := map[string]bool{}
	for _, c := range candidates {
		path, err := exec.LookPath(c)
		if err != nil || !filepath.IsAbs(path) || strings.Contains(strings.ToLower(path), "\\microsoft\\windowsapps\\") {
			continue
		}
		key := path
		if runtime.GOOS == "windows" {
			key = strings.ToLower(key)
		}
		if seen[key] {
			continue
		}
		seen[key] = true
		versions = append(versions, map[string]string{
			"id":   fmt.Sprintf("%s-%d", id, len(versions)+1),
			"name": filepath.Base(path), "executable": path, "output_encoding": "utf-8",
		})
	}
	return versions
}
