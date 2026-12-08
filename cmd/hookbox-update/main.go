// hookbox-update publishes a locally built server or a packaged server binary.
package main

import (
	"archive/zip"
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

var serverFile = func() string {
	if runtime.GOOS == "windows" {
		return "hookbox.exe"
	}
	return "hookbox"
}()

func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(2)
	}
}
func run(args []string) error {
	flags := flag.NewFlagSet("hookbox-update", flag.ContinueOnError)
	archive := flags.String("zip", "", "trusted binary release ZIP")
	git := flags.Bool("git", false, "build upstream of the current clean source checkout")
	restore := flags.Bool("restore", false, "restore the previous server binary")
	dir := flags.String("project-dir", "", "installed directory (defaults to updater directory)")
	source := flags.String("source-dir", ".", "source checkout for git mode")
	svc := flags.String("service", "", "stop and restart this service if currently running")
	if e := flags.Parse(args); e != nil {
		return e
	}
	modes := 0
	for _, v := range []bool{*archive != "", *git, *restore} {
		if v {
			modes++
		}
	}
	if modes != 1 || flags.NArg() != 0 {
		return errors.New("select one of --zip FILE, --git or --restore")
	}
	if *dir == "" {
		exe, e := os.Executable()
		if e != nil {
			return e
		}
		*dir = filepath.Dir(exe)
	}
	root, e := filepath.Abs(*dir)
	if e != nil {
		return e
	}
	root, e = filepath.EvalSymlinks(root)
	if e != nil {
		return e
	}
	installed := filepath.Join(root, serverFile)
	if e = regular(installed); e != nil {
		return e
	}
	lock := filepath.Join(root, ".hookbox-update.lock")
	f, e := os.OpenFile(lock, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if e != nil {
		return errors.New("another update is in progress or the installation is read-only")
	}
	f.Close()
	defer os.Remove(lock)
	stage, e := os.MkdirTemp(root, ".hookbox-update-")
	if e != nil {
		return e
	}
	defer os.RemoveAll(stage)
	next := filepath.Join(stage, serverFile)
	backup := filepath.Join(root, serverFile+".previous")
	switch {
	case *restore:
		e = copyFile(backup, next)
	case *git:
		e = buildGit(*source, next)
	default:
		e = unpack(*archive, next)
	}
	if e != nil {
		return e
	}
	cfg := filepath.Join(root, "config.yaml")
	if e = regular(cfg); e != nil {
		return e
	}
	if e = checkCandidate(root, next, cfg); e != nil {
		return errors.New("candidate server did not validate the installed configuration")
	}
	old := filepath.Join(stage, "previous")
	if e = copyFile(installed, old); e != nil {
		return e
	}
	running := false
	if *svc != "" {
		running, e = serviceRunning(*svc)
		if e != nil {
			return e
		}
		if running {
			if e = serviceState(*svc, false); e != nil {
				return e
			}
		}
	}
	if e = os.Rename(old, backup); e == nil {
		e = os.Rename(next, installed)
	}
	if e != nil {
		if running {
			e = errors.Join(e, serviceState(*svc, true))
		}
		return e
	}
	if running {
		if startErr := serviceState(*svc, true); startErr != nil {
			if stopErr := serviceState(*svc, false); stopErr != nil {
				return errors.Join(startErr, stopErr)
			}
			rb := filepath.Join(stage, "rollback")
			if e = copyFile(backup, rb); e == nil {
				e = os.Rename(rb, installed)
			}
			if e == nil {
				e = serviceState(*svc, true)
			}
			return errors.Join(startErr, e)
		}
	}
	fmt.Println("Installed:", installed)
	fmt.Println("Previous server:", backup)
	return nil
}
func regular(p string) error {
	i, e := os.Lstat(p)
	if e != nil {
		return e
	}
	if !i.Mode().IsRegular() {
		return fmt.Errorf("expected a regular file at %s", p)
	}
	return nil
}
func copyFile(from, to string) error {
	if e := regular(from); e != nil {
		return e
	}
	f, e := os.Open(from)
	if e != nil {
		return e
	}
	defer f.Close()
	return writeFile(to, f)
}
func writeFile(to string, r io.Reader) error {
	f, e := os.OpenFile(to, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0755)
	if e != nil {
		return e
	}
	n, e := io.Copy(f, io.LimitReader(r, 256<<20+1))
	if n > 256<<20 {
		e = errors.New("binary exceeds 256 MiB")
	}
	if e == nil {
		e = f.Sync()
	}
	return errors.Join(e, f.Close())
}
func unpack(zipPath, out string) error {
	z, e := zip.OpenReader(zipPath)
	if e != nil {
		return e
	}
	defer z.Close()
	var found *zip.File
	seen := map[string]bool{}
	for _, f := range z.File {
		s := strings.TrimSuffix(f.Name, "/")
		parts := strings.Split(s, "/")
		if s == "" || path.Clean(s) != s || s == ".." || strings.HasPrefix(s, "../") || strings.HasPrefix(s, "/") || strings.ContainsAny(s, "\\:\x00") || f.Mode()&os.ModeSymlink != 0 {
			return errors.New("invalid release archive path")
		}
		key := strings.ToLower(s)
		if seen[key] {
			return errors.New("duplicate archive path")
		}
		seen[key] = true
		for _, p := range parts {
			switch strings.ToLower(p) {
			case "config.yaml", "data", ".env", ".git", ".venv", ".hookbox-token", ".hookbox-admin-password":
				return errors.New("release contains local application data")
			}
		}
		if !f.FileInfo().IsDir() && len(parts) <= 2 && parts[len(parts)-1] == serverFile {
			if found != nil || f.UncompressedSize64 == 0 || f.UncompressedSize64 > 256<<20 {
				return errors.New("invalid server binary in ZIP")
			}
			found = f
		}
	}
	if found == nil {
		return errors.New("release ZIP does not contain " + serverFile)
	}
	r, e := found.Open()
	if e != nil {
		return e
	}
	defer r.Close()
	return writeFile(out, r)
}
func checkCandidate(root, next, cfg string) error {
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()
	cmd := exec.CommandContext(ctx, next, "--config", cfg, "--check-config")
	cmd.Dir = root
	if os.Getenv("HOOKBOX_PLUGIN_DIR") == "" {
		cmd.Env = append(cmd.Environ(), "HOOKBOX_PLUGIN_DIR="+filepath.Join(root, "plugins"))
	}
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	return cmd.Run()
}
func command(dir, name string, args ...string) error {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Minute)
	defer cancel()
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Dir = dir
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	return cmd.Run()
}
func gitOutput(dir string, args ...string) (string, error) {
	cmd := exec.Command("git", args...)
	cmd.Dir = dir
	b, e := cmd.Output()
	return strings.TrimSpace(string(b)), e
}
func buildGit(source, out string) error {
	state, e := gitOutput(source, "status", "--porcelain", "--untracked-files=no")
	if e != nil || state != "" {
		return errors.New("git mode requires a clean source checkout")
	}
	if e = command(source, "git", "fetch"); e != nil {
		return e
	}
	commit, e := gitOutput(source, "rev-parse", "--verify", "@{upstream}^{commit}")
	if e != nil {
		return errors.New("branch has no upstream")
	}
	if _, e = gitOutput(source, "merge-base", "--is-ancestor", "HEAD", commit); e != nil {
		return errors.New("upstream is not a fast-forward")
	}
	tmp, e := os.MkdirTemp("", "hookbox-update-source-")
	if e != nil {
		return e
	}
	defer os.RemoveAll(tmp)
	if e = command(source, "git", "worktree", "add", "--detach", tmp, commit); e != nil {
		return e
	}
	defer command(source, "git", "worktree", "remove", "--force", tmp)
	web := filepath.Join(tmp, "web")
	npm := "npm"
	var prefix []string
	if runtime.GOOS == "windows" {
		nodePath, err := exec.LookPath("node.exe")
		if err != nil {
			return err
		}
		npm = nodePath
		cli := filepath.Join(filepath.Dir(nodePath), "node_modules", "npm", "bin", "npm-cli.js")
		if err = regular(cli); err != nil {
			return err
		}
		prefix = []string{cli}
	}
	runNpm := func(args ...string) error { return command(web, npm, append(prefix, args...)...) }
	if e = runNpm("install", "--no-audit", "--no-fund"); e != nil {
		return e
	}
	if e = runNpm("run", "build"); e != nil {
		return e
	}
	if e = command(tmp, "go", "test", "./..."); e != nil {
		return e
	}
	build := []string{"build", "-trimpath", "-o", out}
	if runtime.GOOS == "windows" {
		payload := filepath.Join(tmp, "internal", "desktop", "payload.zip")
		if e = command(tmp, "powershell.exe", "-NoProfile", "-File", "deploy/go/build-desktop.ps1", "-OutputFile", payload); e != nil {
			return e
		}
		build = append(build, "-tags", "hookbox_desktop", "-ldflags=-H=windowsgui")
	}
	return command(tmp, "go", append(build, "./cmd/hookbox")...)
}
