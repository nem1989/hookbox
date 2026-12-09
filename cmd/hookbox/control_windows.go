package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/nem1989/hookbox/internal/admin"
	"github.com/nem1989/hookbox/internal/catalog"
	"github.com/nem1989/hookbox/internal/config"
	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"
	"golang.org/x/sys/windows/svc"
	"golang.org/x/sys/windows/svc/mgr"
	"gopkg.in/yaml.v3"
)

type installedService struct {
	present bool
	state   svc.State
	command string
	pid     uint32
}

func queryInstalled(withConfig bool) (installedService, error) {
	scm, err := windows.OpenSCManager(nil, nil, windows.SC_MANAGER_CONNECT)
	if err != nil {
		return installedService{}, err
	}
	defer windows.CloseServiceHandle(scm)
	access := uint32(windows.SERVICE_QUERY_STATUS)
	if withConfig {
		access |= windows.SERVICE_QUERY_CONFIG
	}
	h, err := windows.OpenService(scm, windows.StringToUTF16Ptr(serviceName), access)
	if errors.Is(err, windows.ERROR_SERVICE_DOES_NOT_EXIST) {
		return installedService{}, nil
	}
	if err != nil {
		return installedService{}, err
	}
	s := &mgr.Service{Handle: h}
	defer s.Close()
	state, err := s.Query()
	if err != nil {
		return installedService{}, err
	}
	result := installedService{present: true, state: state.State, pid: state.ProcessId}
	if withConfig {
		cfg, err := s.Config()
		if err != nil {
			return installedService{}, err
		}
		result.command = cfg.BinaryPathName
	}
	return result, nil
}

func (s installedService) paths(fallback string) (string, string, error) {
	if !s.present {
		return fallback, "", nil
	}
	args, err := windows.DecomposeCommandLine(s.command)
	if err != nil || len(args) == 0 {
		return "", "", errors.New("invalid Hookbox service command line")
	}
	flags := flag.NewFlagSet("Hookbox", flag.ContinueOnError)
	flags.SetOutput(io.Discard)
	path := flags.String("config", filepath.Join(filepath.Dir(args[0]), "config.yaml"), "")
	panel := flags.String("admin-listen", "", "")
	_ = flags.Bool("service", false, "")
	_ = flags.Bool("no-gui", false, "")
	if err := flags.Parse(args[1:]); err != nil {
		return "", "", err
	}
	if !filepath.IsAbs(*path) {
		*path = filepath.Join(filepath.Dir(args[0]), *path)
	}
	return *path, *panel, nil
}

func reportDesktopStatus(fallback string, out io.Writer) error {
	s, err := queryInstalled(true)
	if err != nil {
		return err
	}
	file, override, err := s.paths(fallback)
	if err != nil {
		return err
	}
	state := map[svc.State]string{svc.Stopped: "stopped", svc.StartPending: "starting", svc.StopPending: "stopping", svc.Running: "running"}[s.state]
	if !s.present {
		state = "not_installed"
	} else if state == "" {
		state = "unknown"
	}
	return json.NewEncoder(out).Encode(struct {
		Installed bool   `json:"installed"`
		State     string `json:"state"`
		Panel     string `json:"panel_url"`
		Config    string `json:"config_path"`
		PID       uint32 `json:"pid"`
	}{s.present, state, configuredPanel(file, override), file, s.pid})
}

func configuredPanel(file, override string) string {
	var doc struct {
		General struct {
			Port int            `yaml:"admin_port"`
			SSL  map[string]any `yaml:"ssl"`
		} `yaml:"general"`
	}
	b, err := readYAML(file)
	if err != nil || yaml.Unmarshal(b, &doc) != nil {
		return ""
	}
	if doc.General.Port == 0 {
		doc.General.Port = 8081
	}
	port := strconv.Itoa(doc.General.Port)
	if override != "" {
		_, port, err = net.SplitHostPort(override)
		if err != nil {
			return ""
		}
	}
	scheme := "http"
	if len(doc.General.SSL) > 0 {
		scheme = "https"
	}
	return scheme + "://" + net.JoinHostPort("127.0.0.1", port) + "/"
}

func serviceOp(exe, file, op string, in io.Reader, out io.Writer) error {
	if !windows.GetCurrentProcessToken().IsElevated() {
		return errors.New("this operation requires an elevated Windows administrator")
	}
	scm, err := mgr.Connect()
	if err != nil {
		return err
	}
	defer scm.Disconnect()
	switch op {
	case "install":
		release, err := acquireRuntime()
		if err != nil {
			return err
		}
		defer release()
		return installService(scm, exe, file, in, out)
	case "start", "stop", "remove":
		s, err := scm.OpenService(serviceName)
		if err != nil {
			return err
		}
		defer s.Close()
		if op == "start" {
			return startService(s)
		}
		if err := stopService(s); err != nil {
			return err
		}
		if op == "remove" {
			return s.Delete()
		}
		return nil
	default:
		return errors.New("unknown service operation")
	}
}

type serviceAccount struct {
	Account  string `json:"account"`
	Password string `json:"password"`
}

func normalizeAccount(a serviceAccount) (serviceAccount, error) {
	a.Account = strings.TrimSpace(a.Account)
	switch strings.ToLower(a.Account) {
	case "", "localservice", `nt authority\localservice`, `nt authority\local service`:
		a = serviceAccount{Account: `NT AUTHORITY\LocalService`}
	case "networkservice", `nt authority\networkservice`, `nt authority\network service`:
		a = serviceAccount{Account: `NT AUTHORITY\NetworkService`}
	case "localsystem", `nt authority\system`:
		a = serviceAccount{Account: "LocalSystem"}
	default:
		if !strings.ContainsAny(a.Account, "\\@") {
			a.Account = `.\` + a.Account
		}
		if strings.ContainsRune(a.Account, 0) || strings.ContainsRune(a.Password, 0) {
			return serviceAccount{}, errors.New("invalid service account")
		}
	}
	return a, nil
}

func installService(scm *mgr.Mgr, exe, file string, in io.Reader, out io.Writer) error {
	var credential serviceAccount
	if err := json.NewDecoder(io.LimitReader(in, 16<<10)).Decode(&credential); err != nil {
		return fmt.Errorf("invalid service credentials: %w", err)
	}
	credential, err := normalizeAccount(credential)
	if err != nil {
		return err
	}
	if err := ensureDesktopConfig(file); err != nil {
		return err
	}
	file, yaml, cfg, err := loadConfig(file)
	if err != nil {
		return err
	}
	if err := catalog.CheckExisting(filepath.Dir(file), cfg.General.DatabasePath, yaml); err != nil {
		return err
	}

	token, hash := "", os.Getenv("HOOKBOX_ADMIN_SHA256")
	if hash == "" {
		token, hash, err = generateToken()
		if err != nil {
			return err
		}
	}
	s, err := scm.CreateService(serviceName, exe, mgr.Config{
		DisplayName: serviceName, Description: "Hookbox webhook listener",
		ServiceStartName: credential.Account, Password: credential.Password,
		StartType: mgr.StartAutomatic, SidType: windows.SERVICE_SID_TYPE_UNRESTRICTED,
	}, "--service", "--config", file)
	if err != nil {
		return err
	}
	defer s.Close()
	success := false
	defer func() {
		if !success {
			_ = s.Delete()
		}
	}()
	if err := setServiceEnvironment(hash); err != nil {
		return err
	}
	if err := grantServiceFiles(exe, file, cfg.General.DatabasePath); err != nil {
		return err
	}
	if err := json.NewEncoder(out).Encode(struct {
		Token string `json:"token,omitempty"`
	}{token}); err != nil {
		return err
	}
	success = true
	return nil
}

func setServiceEnvironment(hash string) error {
	key, err := registry.OpenKey(registry.LOCAL_MACHINE, `SYSTEM\CurrentControlSet\Services\`+serviceName, registry.SET_VALUE)
	if err != nil {
		return err
	}
	defer key.Close()
	env := []string{"HOOKBOX_ADMIN_SHA256=" + hash}
	if path := os.Getenv("HOOKBOX_PLUGIN_DIR"); path != "" && filepath.IsAbs(path) {
		env = append(env, "HOOKBOX_PLUGIN_DIR="+path)
	}
	return key.SetStringsValue("Environment", env)
}

func startService(s *mgr.Service) error {
	state, err := s.Query()
	if err != nil || state.State == svc.Running {
		return err
	}
	if state.State == svc.Stopped {
		if err := s.Start(); err != nil {
			return err
		}
	}
	return waitForService(s, svc.Running)
}

func stopService(s *mgr.Service) error {
	state, err := s.Query()
	if err != nil || state.State == svc.Stopped {
		return err
	}
	if state.State == svc.StartPending {
		if err := waitForService(s, svc.Running); err != nil {
			latest, queryErr := s.Query()
			if queryErr == nil && latest.State == svc.Stopped {
				return nil
			}
			return err
		}
	}
	if state.State != svc.StopPending {
		if _, err := s.Control(svc.Stop); err != nil && !errors.Is(err, windows.ERROR_SERVICE_NOT_ACTIVE) {
			return err
		}
	}
	return waitForService(s, svc.Stopped)
}

func waitForService(s *mgr.Service, target svc.State) error {
	ctx, cancel := context.WithTimeout(context.Background(), 35*time.Second)
	defer cancel()
	tick := time.NewTicker(120 * time.Millisecond)
	defer tick.Stop()
	for {
		state, err := s.Query()
		if err != nil {
			return err
		}
		if state.State == target {
			return nil
		}
		if target == svc.Running && state.State == svc.Stopped {
			return fmt.Errorf("Hookbox service failed to start (Windows error %d). Check the YAML, port availability and permissions.", state.Win32ExitCode)
		}
		select {
		case <-ctx.Done():
			return errors.New("timed out waiting for the Hookbox service")
		case <-tick.C:
		}
	}
}

func grantServiceFiles(exe, file, database string) error {
	sid, _, _, err := windows.LookupSID("", `NT SERVICE\`+serviceName)
	if err != nil {
		return err
	}
	const fileWrite = windows.FILE_GENERIC_READ | windows.FILE_GENERIC_WRITE | windows.DELETE
	const createInDirectory = windows.FILE_GENERIC_READ | windows.FILE_GENERIC_EXECUTE | windows.FILE_WRITE_DATA
	configDir := filepath.Dir(file)
	type permission struct {
		path                string
		access, inheritance uint32
	}
	rules := []permission{
		{exe, windows.FILE_GENERIC_READ | windows.FILE_GENERIC_EXECUTE, 0},
		{configDir, createInDirectory, 0},
		{file, fileWrite | windows.WRITE_DAC, 0},
	}
	plugins := os.Getenv("HOOKBOX_PLUGIN_DIR")
	if plugins == "" {
		plugins = filepath.Join(filepath.Dir(exe), "plugins")
	}
	if info, e := os.Stat(plugins); e == nil && info.IsDir() {
		rules = append(rules, permission{plugins, windows.FILE_GENERIC_READ | windows.FILE_GENERIC_EXECUTE, windows.SUB_CONTAINERS_AND_OBJECTS_INHERIT})
	}
	if database == "" {
		candidate := filepath.Join(configDir, "data", "hookbox.sqlite3")
		if _, e := os.Stat(candidate); e == nil {
			database = candidate
		}
	}
	if database != "" {
		if !filepath.IsAbs(database) {
			database = filepath.Join(configDir, database)
		}
		dir := filepath.Dir(database)
		if err := os.MkdirAll(dir, 0700); err != nil {
			return err
		}
		rules = append(rules, permission{dir, createInDirectory, 0})
		for _, path := range []string{database, database + "-wal", database + "-shm"} {
			if _, e := os.Stat(path); e == nil {
				rules = append(rules, permission{path, fileWrite, 0})
			}
		}
	}
	for _, rule := range rules {
		if err := grantAccess(rule.path, sid, rule.access, rule.inheritance); err != nil {
			return fmt.Errorf("service permissions for %s: %w", rule.path, err)
		}
	}
	return nil
}

func grantAccess(path string, sid *windows.SID, permissions, inheritance uint32) error {
	sd, err := windows.GetNamedSecurityInfo(path, windows.SE_FILE_OBJECT, windows.DACL_SECURITY_INFORMATION)
	if err != nil {
		return err
	}
	old, _, err := sd.DACL()
	if err != nil {
		return err
	}
	entry := windows.EXPLICIT_ACCESS{
		AccessPermissions: windows.ACCESS_MASK(permissions), AccessMode: windows.GRANT_ACCESS, Inheritance: inheritance,
		Trustee: windows.TRUSTEE{TrusteeForm: windows.TRUSTEE_IS_SID, TrusteeType: windows.TRUSTEE_IS_USER, TrusteeValue: windows.TrusteeValueFromSID(sid)},
	}
	if old == nil {
		return nil
	} // A null DACL already allows access.
	acl, err := windows.ACLFromEntries([]windows.EXPLICIT_ACCESS{entry}, old)
	if err != nil {
		return err
	}
	if acl == nil {
		return errors.New("empty ACL")
	}
	return windows.SetNamedSecurityInfo(path, windows.SE_FILE_OBJECT, windows.DACL_SECURITY_INFORMATION, nil, nil, acl, nil)
}

const defaultYAML = "general:\n  host: 127.0.0.1\n  port: 8080\n  admin_port: 8081\n  admin_allow_remote: false\n  log_level: info\nwebhook: {}\nsecurity: {}\n"

func readYAML(file string) ([]byte, error) {
	f, err := os.Open(file)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	b, err := io.ReadAll(io.LimitReader(f, config.MaxSize+1))
	if err == nil && len(b) > config.MaxSize {
		err = errors.New("configuration exceeds its size limit")
	}
	return b, err
}

func exampleFor(file string) ([]byte, error) {
	b, err := readYAML(filepath.Join(filepath.Dir(file), "config.example.yaml"))
	if errors.Is(err, os.ErrNotExist) {
		return []byte(defaultYAML), nil
	}
	return b, err
}

func ensureDesktopConfig(file string) error {
	if _, err := os.Stat(file); !errors.Is(err, os.ErrNotExist) {
		return err
	}
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	if !strings.EqualFold(filepath.Join(filepath.Dir(exe), "config.yaml"), file) {
		return os.ErrNotExist
	}
	b, err := exampleFor(file)
	if err != nil {
		return err
	}
	if _, err := config.Load(b, filepath.Dir(file)); err != nil {
		return err
	}
	return createYAML(file, b)
}

func createYAML(file string, b []byte) error {
	f, err := os.CreateTemp(filepath.Dir(file), ".hookbox-new-*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	_, writeErr := f.Write(b)
	if writeErr == nil {
		writeErr = f.Sync()
	}
	closeErr := f.Close()
	if err := errors.Join(writeErr, closeErr); err != nil {
		return err
	}
	src, err := windows.UTF16PtrFromString(f.Name())
	if err != nil {
		return err
	}
	dst, err := windows.UTF16PtrFromString(file)
	if err != nil {
		return err
	}
	return windows.MoveFileEx(src, dst, windows.MOVEFILE_WRITE_THROUGH)
}

func readDesktopConfig(file string, out io.Writer) error {
	b, err := readYAML(file)
	if errors.Is(err, os.ErrNotExist) {
		b, err = exampleFor(file)
	}
	if err != nil {
		return err
	}
	_, err = out.Write(b)
	return err
}

func saveDesktopConfig(file string, in io.Reader) error {
	var edit struct {
		SHA  string `json:"sha256"`
		YAML string `json:"yaml"`
	}
	if err := json.NewDecoder(io.LimitReader(in, 6*config.MaxSize+4096)).Decode(&edit); err != nil {
		return err
	}
	release, err := acquireRuntime()
	if err != nil {
		return err
	}
	defer release()
	installed, err := queryInstalled(false)
	if err != nil {
		return err
	}
	if installed.present && installed.state != svc.Stopped {
		return errors.New("stop the Hookbox service before editing its YAML")
	}
	current, err := readYAML(file)
	exists := !errors.Is(err, os.ErrNotExist)
	if !exists {
		current, err = exampleFor(file)
	}
	if err != nil {
		return err
	}
	if !strings.EqualFold(edit.SHA, fmt.Sprintf("%x", sha256.Sum256(current))) {
		return errors.New("configuration has changed since it was opened")
	}
	abs := file
	if exists {
		abs, err = filepath.EvalSymlinks(file)
		if err != nil {
			return err
		}
	}
	b := []byte(edit.YAML)
	cfg, err := config.Load(b, filepath.Dir(abs))
	if err != nil {
		return err
	}
	if err := catalog.CheckExisting(filepath.Dir(abs), cfg.General.DatabasePath, b); err != nil {
		return err
	}
	if !exists {
		return createYAML(abs, b)
	}
	return admin.ReplaceYAMLFile(abs, b)
}
