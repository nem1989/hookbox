package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"strconv"
	"syscall"
	"time"

	"github.com/nem1989/hookbox/internal/admin"
	"github.com/nem1989/hookbox/internal/catalog"
	"github.com/nem1989/hookbox/internal/config"
	"github.com/nem1989/hookbox/internal/server"
	"golang.org/x/term"
)

func main() {
	var diagnostic bytes.Buffer
	options, err := parseOptions(os.Args[1:], &diagnostic)
	prepareCommandLine(options, err != nil)
	if diagnostic.Len() != 0 {
		_, _ = diagnostic.WriteTo(os.Stderr)
	}
	if err == nil {
		err = runOptions(options, os.Stdout)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		showStartupError(err)
		os.Exit(2)
	}
}

type launchOptions struct {
	file, panelAddr, op, elevated                                 string
	check, generate, initialize, reset, migrate                   bool
	service, noGUI, desktopLocal, status, readConfig, writeConfig bool
}

func run(args []string, out io.Writer) error {
	options, err := parseOptions(args, os.Stderr)
	if err != nil {
		return err
	}
	return runOptions(options, out)
}

func parseOptions(args []string, diagnostic io.Writer) (launchOptions, error) {
	flags := flag.NewFlagSet("hookbox", flag.ContinueOnError)
	flags.SetOutput(diagnostic)
	var o launchOptions
	flags.StringVar(&o.file, "config", "", "YAML configuration path")
	flags.BoolVar(&o.check, "check-config", false, "validate the YAML configuration and exit")
	flags.BoolVar(&o.migrate, "migrate-config", false, "move the YAML catalog to SQLite, keeping the original as a backup")
	flags.BoolVar(&o.initialize, "initialize-storage", false, "initialize SQLite and local administrator")
	flags.BoolVar(&o.reset, "set-admin-password", false, "reset the SQLite administrator password")
	flags.BoolVar(&o.generate, "generate-token", false, "generate a random token and SHA-256 digest")
	flags.StringVar(&o.panelAddr, "admin-listen", "", "override the management address from general.admin_port and general.admin_allow_remote")
	flags.BoolVar(&o.service, "service", false, "run under Windows Service Control Manager")
	flags.BoolVar(&o.noGUI, "no-gui", false, "run a foreground server")
	flags.BoolVar(&o.desktopLocal, "desktop-local", false, "run the Windows desktop session's server")
	flags.BoolVar(&o.status, "desktop-status", false, "query the installed Windows service and management address")
	flags.BoolVar(&o.readConfig, "desktop-config-read", false, "read the YAML configuration for the desktop editor")
	flags.BoolVar(&o.writeConfig, "desktop-config-write", false, "validate and save YAML while the server is stopped")
	flags.StringVar(&o.op, "service-op", "", "install, start, stop, or remove the Windows service")
	flags.StringVar(&o.elevated, "desktop-elevated", "", "open the elevated desktop service dialog")
	if err := flags.Parse(args); err != nil {
		return o, err
	}
	modes := 0
	for _, on := range []bool{o.check, o.generate, o.initialize, o.reset, o.migrate, o.service, o.noGUI, o.desktopLocal, o.status, o.readConfig, o.writeConfig, o.op != "", o.elevated != ""} {
		if on {
			modes++
		}
	}
	if flags.NArg() != 0 || modes > 1 {
		return o, errors.New("invalid arguments")
	}
	return o, nil
}

func runOptions(o launchOptions, out io.Writer) error {
	if o.generate {
		token, hash, err := generateToken()
		if err != nil {
			return err
		}
		return json.NewEncoder(out).Encode(map[string]string{"token": token, "sha256": hash})
	}
	return dispatch(o, out)
}

func generateToken() (string, string, error) {
	var raw [32]byte
	if _, err := rand.Read(raw[:]); err != nil {
		return "", "", err
	}
	token := base64.RawURLEncoding.EncodeToString(raw[:])
	hash := sha256.Sum256([]byte(token))
	return token, hex.EncodeToString(hash[:]), nil
}

func loadConfig(file string) (string, []byte, *config.Config, error) {
	path, err := filepath.Abs(file)
	if err != nil {
		return "", nil, nil, err
	}
	path, err = filepath.EvalSymlinks(path)
	if err != nil {
		return "", nil, nil, fmt.Errorf("cannot resolve configuration %q: %w", file, err)
	}
	f, err := os.Open(path)
	if err != nil {
		return "", nil, nil, err
	}
	b, err := io.ReadAll(io.LimitReader(f, config.MaxSize+1))
	f.Close()
	if err != nil {
		return "", nil, nil, err
	}
	c, err := config.Load(b, filepath.Dir(path))
	if err != nil {
		return "", nil, nil, fmt.Errorf("configuration error: %w", err)
	}
	return path, b, c, nil
}

func runServer(ctx context.Context, o launchOptions, out io.Writer, ready func()) error {
	path, b, c, err := loadConfig(o.file)
	if err != nil {
		return err
	}
	if o.check {
		if err = catalog.CheckExisting(filepath.Dir(path), c.General.DatabasePath, b); err != nil {
			return fmt.Errorf("catalog validation: %w", err)
		}
		_, err = fmt.Fprintln(out, "Configuration is valid")
		return err
	}
	levels := map[string]slog.Level{"debug": slog.LevelDebug, "warning": slog.LevelWarn, "error": slog.LevelError, "critical": slog.LevelError + 4}
	slog.SetDefault(slog.New(admin.Capture{Handler: slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: levels[c.General.Level]})}))
	if (o.initialize || o.reset || o.migrate) && c.General.DatabasePath == "" {
		c.General.DatabasePath = "data/hookbox.sqlite3"
	}
	hash := os.Getenv("HOOKBOX_ADMIN_SHA256")
	var token string
	if o.desktopLocal && (!c.General.AdminAllowRemote || hash == "") {
		token, hash, err = generateToken()
		if err != nil {
			return err
		}
	}
	rt, err := admin.OpenRuntime(path, b, c, hash)
	if err != nil {
		return err
	}
	defer rt.Close()
	if o.reset {
		fmt.Fprint(os.Stderr, "New administrator password: ")
		pass, e := term.ReadPassword(int(os.Stdin.Fd()))
		fmt.Fprintln(os.Stderr)
		if e != nil {
			return e
		}
		fmt.Fprint(os.Stderr, "Repeat password: ")
		again, e := term.ReadPassword(int(os.Stdin.Fd()))
		fmt.Fprintln(os.Stderr)
		if e != nil {
			return e
		}
		if !bytes.Equal(pass, again) {
			return errors.New("passwords do not match")
		}
		return rt.ResetPassword(string(pass))
	}
	if o.initialize || o.migrate {
		if e := rt.InitializeAdmin(); e != nil {
			return e
		}
		if o.migrate {
			if e := rt.Retire(path, b); e != nil {
				return e
			}
		}
		fmt.Fprintln(out, "Storage initialized:", rt.DatabaseFile)
		return nil
	}
	c = rt.Snapshot()
	if c == nil {
		return errors.New("catalog unavailable")
	}
	var panel http.Handler
	if hash != "" || rt.Store != nil {
		if o.panelAddr == "" || o.desktopLocal {
			host := "127.0.0.1"
			if c.General.AdminAllowRemote {
				host = ""
			}
			o.panelAddr = net.JoinHostPort(host, strconv.Itoa(c.General.AdminPort))
		}
		for _, t := range c.Security.Tokens {
			if equalHash(t.Hash, hash) {
				return errors.New("management and webhook tokens must be distinct")
			}
		}
		panel, err = admin.New(path, hash, rt)
		if err != nil {
			return err
		}
	}
	return serveReady(ctx, c, panel, o.panelAddr, rt.Snapshot, func() {
		if o.desktopLocal {
			scheme := "http"
			if c.General.SSL != nil {
				scheme = "https"
			}
			address := net.JoinHostPort("127.0.0.1", strconv.Itoa(c.General.AdminPort))
			_ = json.NewEncoder(out).Encode(struct {
				PanelURL string `json:"panel_url"`
				Token    string `json:"token,omitempty"`
			}{scheme + "://" + address + "/", token})
		}
		if ready != nil {
			ready()
		}
	})
}

func equalHash(first, second string) bool {
	a, err := hex.DecodeString(first)
	if err != nil {
		return false
	}
	b, err := hex.DecodeString(second)
	return err == nil && string(a) == string(b)
}

func consoleRun(start func(context.Context) error) error {
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	return start(ctx)
}

func serve(ctx context.Context, c *config.Config, panel http.Handler, panelAddr string, snapshots ...func() *config.Config) error {
	snapshot := func() *config.Config { return c }
	if len(snapshots) > 0 {
		snapshot = snapshots[0]
	}
	return serveReady(ctx, c, panel, panelAddr, snapshot, nil)
}

func serveReady(ctx context.Context, c *config.Config, panel http.Handler, panelAddr string, snapshot func() *config.Config, ready func()) error {
	type endpoint struct {
		addr string
		h    http.Handler
	}
	serverCtx, stop := context.WithCancel(ctx)
	defer stop()
	list := []endpoint{{net.JoinHostPort(c.General.Host, strconv.Itoa(c.General.Port)), server.NewDynamicHooks(serverCtx, c, snapshot)}}
	if panel != nil {
		list = append(list, endpoint{panelAddr, panel})
	}
	var certs *tls.Config
	if ssl := c.General.SSL; ssl != nil {
		cert, err := tls.LoadX509KeyPair(ssl.Cert, ssl.Key)
		if err != nil {
			return errors.New("cannot load TLS certificate and key")
		}
		certs = &tls.Config{Certificates: []tls.Certificate{cert}, MinVersion: tls.VersionTLS12}
	}
	var listeners []net.Listener
	for _, item := range list {
		l, err := net.Listen("tcp", item.addr)
		if err != nil {
			return err
		}
		defer l.Close()
		if certs != nil {
			l = tls.NewListener(l, certs)
		}
		listeners = append(listeners, l)
	}
	done := make(chan error, len(list))
	servers := make([]*http.Server, 0, len(list))
	for i, item := range list {
		srv := &http.Server{Handler: item.h, ReadHeaderTimeout: 10 * time.Second, IdleTimeout: time.Minute,
			BaseContext: func(net.Listener) context.Context { return serverCtx }}
		if i > 0 {
			srv.ReadTimeout = 30 * time.Second
		}
		servers = append(servers, srv)
		slog.Info("listening", "address", listeners[i].Addr().String(), "management", i > 0)
		go func(l net.Listener) { done <- srv.Serve(l) }(listeners[i])
	}
	if ready != nil && ctx.Err() == nil {
		ready()
	}
	var serveErr error
	select {
	case <-ctx.Done():
	case serveErr = <-done:
	}
	stop()
	shutdown, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	for _, srv := range servers {
		if err := srv.Shutdown(shutdown); err != nil {
			_ = srv.Close()
		}
	}
	return serveErr
}
