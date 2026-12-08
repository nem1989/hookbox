package admin

import (
	"bytes"
	"crypto/sha256"
	"crypto/subtle"
	"embed"
	"encoding/hex"
	"errors"
	"github.com/nem1989/hookbox/internal/catalog"
	"io"
	"io/fs"
	"net/http"
	"os"
	"path/filepath"
	"reflect"
	"strconv"
	"strings"
	"sync"

	"github.com/nem1989/hookbox/internal/config"
	"github.com/nem1989/hookbox/internal/pluginhost"
	"github.com/nem1989/hookbox/internal/server"
)

//go:embed static
var ui embed.FS

type panel struct {
	path, hash     string
	mu             sync.Mutex
	runtime        *Runtime
	initialGeneral any
}

func New(path, hash string, runtime ...*Runtime) (http.Handler, error) {
	key, err := hex.DecodeString(hash)
	if (err != nil || len(key) != sha256.Size) && !(hash == "" && len(runtime) > 0 && runtime[0].Store != nil) {
		return nil, errors.New("HOOKBOX_ADMIN_SHA256 must contain a SHA-256 hex digest")
	}
	p := &panel{path: path, hash: strings.ToLower(hash)}
	if len(runtime) > 0 {
		p.runtime = runtime[0]
		p.initialGeneral = generalSettings(p.runtime.seed)
		if p.runtime.Store != nil {
			if e := p.runtime.ensurePassword(); e != nil {
				return nil, e
			}
		}
	}
	files, err := fs.Sub(ui, "static")
	if err != nil {
		return nil, err
	}
	assets := http.FileServer(http.FS(files))
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("Referrer-Policy", "no-referrer")
		w.Header().Set("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
		if strings.HasPrefix(r.URL.Path, "/api/") || strings.HasPrefix(r.URL.Path, "/admin/api/") {
			w.Header().Set("Cache-Control", "no-store")
			if !p.sameOrigin(r) {
				http.Error(w, "Cross-origin administration denied", 403)
				return
			}
			if p.authRoute(w, r) {
				return
			}
			hasBearer := len(r.Header.Values("Authorization")) > 0
			authorized := hasBearer && p.hash != "" && subtle.ConstantTimeCompare([]byte(server.BearerHash(r)), []byte(p.hash)) == 1
			if !hasBearer && !authorized {
				authorized = p.sessionAuthorized(r)
				if !authorized {
					if _, csrf := p.session(r); csrf != "" {
						http.Error(w, "Missing or invalid CSRF token", 403)
						return
					}
				}
			}
			if !authorized {
				w.Header().Set("WWW-Authenticate", "Bearer")
				http.Error(w, "Administrator token required", 401)
				return
			}
			switch {
			case r.URL.Path == "/admin/api/config" || r.URL.Path == "/admin/api/tokens":
				p.legacy(w, r)
			case r.URL.Path == "/api/plugins":
				if r.Method != "GET" {
					http.Error(w, "Method not allowed", 405)
					return
				}
				registry, e := pluginhost.Installed()
				if e != nil {
					http.Error(w, "Cannot read plugin directory", 500)
					return
				}
				server.JSON(w, 200, registry.List())
			case r.URL.Path == "/api/config":
				p.config(w, r)
			case r.URL.Path == "/api/logs" || r.URL.Path == "/admin/api/logs":
				serveLogs(w, r)
			case strings.HasSuffix(r.URL.Path, "/discover"):
				p.discover(w, r)
			default:
				http.NotFound(w, r)
			}
			return
		}
		switch r.URL.Path {
		case "/admin", "/admin/":
			r.URL.Path = "/"
			assets.ServeHTTP(w, r)
		case "/", "/index.html", "/app.js", "/app.css":
			assets.ServeHTTP(w, r)
		default:
			http.NotFound(w, r)
		}
	}), nil
}

func readLimited(path string) ([]byte, fs.FileMode, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, 0, err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return nil, 0, err
	}
	b, err := io.ReadAll(io.LimitReader(f, config.MaxSize+1))
	if len(b) > config.MaxSize {
		return nil, 0, errors.New("configuration too large")
	}
	return b, info.Mode().Perm(), err
}

func tag(b []byte) string {
	s := sha256.Sum256(b)
	return `"` + hex.EncodeToString(s[:]) + `"`
}

func (p *panel) config(w http.ResponseWriter, r *http.Request) {
	if r.Method != "GET" && r.Method != "PUT" {
		w.Header().Set("Allow", "GET, PUT")
		http.Error(w, "Method not allowed", 405)
		return
	}
	var src []byte
	var err error
	if r.Method == "PUT" {
		src, err = io.ReadAll(http.MaxBytesReader(w, r.Body, config.MaxSize))
		if err != nil {
			http.Error(w, "Invalid configuration body or size", 413)
			return
		}

	}
	p.mu.Lock()
	defer p.mu.Unlock()
	current, mode, err := readLimited(p.path)
	if err != nil {
		http.Error(w, "Cannot read configuration", 500)
		return
	}
	seed := current
	rev := int64(0)
	var db *catalog.Store
	if p.runtime != nil {
		db = p.runtime.Store
	}
	if db != nil {
		current, rev, err = db.Read(seed)
		if err != nil {
			http.Error(w, "Cannot read catalog", 500)
			return
		}
	}
	versionOf := func(data []byte, revision int64) string {
		if db == nil {
			return tag(data)
		}
		return tag(append(append([]byte(nil), data...), []byte(strconv.FormatInt(revision, 10))...))
	}
	version := versionOf(current, rev)
	if r.Method == "GET" {
		w.Header().Set("ETag", version)
		w.Header().Set("Content-Type", "text/plain; charset=utf-8")
		if p.runtime != nil {
			w.Header().Set("X-Hookbox-Restart-Required", strconv.FormatBool(!reflect.DeepEqual(p.initialGeneral, generalSettings(seed))))
		}
		if db != nil {
			w.Header().Set("X-Hookbox-Catalog", "sqlite")
		}
		view, e := publicConfig(current)
		if e != nil {
			http.Error(w, "Invalid configuration", 500)
			return
		}
		_, _ = w.Write(view)
		return
	}
	if r.Header.Get("If-Match") != version {
		http.Error(w, "Configuration changed. Reload before saving.", 412)
		return
	}
	src, err = restoreConfig(src, current)
	if err != nil {
		http.Error(w, err.Error(), 422)
		return
	}
	cfg, err := config.Load(src, filepath.Dir(p.path))
	if err != nil {
		http.Error(w, err.Error(), 422)
		return
	}
	for _, t := range cfg.Security.Tokens {
		if t.Hash == p.hash {
			http.Error(w, "Management and webhook tokens must be distinct", 422)
			return
		}
	}
	if db != nil {
		doc, _ := config.Document(src, false)
		old, _ := config.Document(current, false)
		if !reflect.DeepEqual(doc["general"], old["general"]) {
			deleteGeneral := func(m map[string]any) map[string]any {
				res := map[string]any{}
				for k, v := range m {
					if k != "general" {
						res[k] = v
					}
				}
				return res
			}
			if !reflect.DeepEqual(deleteGeneral(doc), deleteGeneral(old)) {
				http.Error(w, "Save server settings and catalog changes separately.", 422)
				return
			}
			raw, _ := config.Document(seed, false)
			raw["general"] = doc["general"]
			next, e := catalog.ToYAML(raw)
			if e != nil || replaceConfig(p.path, next, mode) != nil {
				http.Error(w, "Cannot save server settings", 500)
				return
			}
			seed = next
		} else if !reflect.DeepEqual(old, doc) {
			if e := db.Save(doc, rev); e != nil {
				if errors.Is(e, catalog.Conflict) {
					http.Error(w, "Catalog changed. Reload before saving.", 412)
				} else {
					http.Error(w, "Cannot save catalog", 500)
				}
				return
			}
		}
		src, rev, err = db.Read(seed)
		if err != nil {
			http.Error(w, "Cannot read saved catalog", 500)
			return
		}
	} else if !bytes.Equal(src, current) {
		if err := replaceConfig(p.path, src, mode); err != nil {
			http.Error(w, "Cannot save configuration", 500)
			return
		}
	}
	if p.runtime != nil {
		p.runtime.publish(cfg, seed, rev)
	}
	w.Header().Set("ETag", versionOf(src, rev))
	w.WriteHeader(http.StatusNoContent)
}

func generalSettings(seed []byte) any {
	doc, _ := config.Document(seed, false)
	if len(catalog.Obj(doc["general"])) == 0 {
		return nil
	}
	return doc["general"]
}

func replaceConfig(path string, b []byte, mode fs.FileMode) error {
	f, err := os.CreateTemp(filepath.Dir(path), ".hookbox-config-*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	if _, err = f.Write(b); err == nil {
		err = f.Chmod(mode)
	}
	if err == nil {
		err = f.Sync()
	}
	closeErr := f.Close()
	if err != nil {
		return err
	}
	if closeErr != nil {
		return closeErr
	}
	return installConfig(f.Name(), path)
}
