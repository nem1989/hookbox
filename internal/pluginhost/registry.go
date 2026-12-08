// Package pluginhost loads locally installed manifests. Reading a manifest never executes its entrypoint.
package pluginhost

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"

	"github.com/nem1989/hookbox/sdk"
	"github.com/tetratelabs/wazero"
)

type Secret struct {
	Collection string   `json:"collection,omitempty"`
	Field      string   `json:"field"`
	Identity   string   `json:"identity,omitempty"`
	Bind       []string `json:"bind,omitempty"`
	Origin     string   `json:"origin,omitempty"`
}
type Manifest struct {
	API         int            `json:"api_version"`
	ID          string         `json:"id"`
	Name        string         `json:"name"`
	Category    string         `json:"category,omitempty"`
	Entry       string         `json:"entrypoint"`
	Permissions []string       `json:"permissions,omitempty"`
	Validate    bool           `json:"validate,omitempty"`
	Discover    bool           `json:"can_discover,omitempty"`
	Settings    map[string]any `json:"default_settings,omitempty"`
	Action      map[string]any `json:"default_action,omitempty"`
	Form        *Form          `json:"form,omitempty"`
	Templates   []string       `json:"template_fields,omitempty"`
	Secrets     []Secret       `json:"secrets,omitempty"`
	module      wazero.CompiledModule
}
type Registry map[string]*Manifest

var identifier = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$`)
var cache struct {
	sync.Mutex
	root  string
	items Registry
}

func Installed() (Registry, error) {
	root := os.Getenv("HOOKBOX_PLUGIN_DIR")
	if root == "" {
		exe, e := os.Executable()
		if e != nil {
			return nil, e
		}
		root = filepath.Join(filepath.Dir(exe), "plugins")
	}
	if !filepath.IsAbs(root) {
		return nil, errors.New("HOOKBOX_PLUGIN_DIR must be absolute")
	}
	cache.Lock()
	defer cache.Unlock()
	if cache.root == root && cache.items != nil {
		return cache.items, nil
	}
	r, e := Scan(root)
	if e == nil {
		cache.root = root
		cache.items = r
	}
	return r, e
}
func Scan(root string) (Registry, error) {
	items := Registry{}
	entries, err := os.ReadDir(root)
	if os.IsNotExist(err) {
		return items, nil
	}
	if err != nil {
		return nil, err
	}
	seen := map[string]bool{}
	for _, dir := range entries {
		if !dir.IsDir() {
			continue
		}
		base := filepath.Join(root, dir.Name())
		manifestFile := filepath.Join(base, "plugin.json")
		st, e := os.Lstat(manifestFile)
		if os.IsNotExist(e) {
			continue
		}
		if e != nil || !st.Mode().IsRegular() || st.Size() > 256<<10 {
			return nil, fmt.Errorf("invalid plugin manifest in %s", dir.Name())
		}
		b, e := os.ReadFile(manifestFile)
		if e != nil {
			return nil, e
		}
		var version struct {
			API int `json:"api_version"`
		}
		if json.Unmarshal(b, &version) == nil && version.API == 1 {
			// A legacy executable package is never available to the loader.
			continue
		}
		m := new(Manifest)
		d := json.NewDecoder(strings.NewReader(string(b)))
		d.DisallowUnknownFields()
		if d.Decode(m) != nil || d.Decode(new(any)) != io.EOF || m.API != sdk.Version || !identifier.MatchString(m.ID) || m.ID != dir.Name() || strings.TrimSpace(m.Name) == "" || m.ID == "command" || m.ID == "http" || seen[strings.ToLower(m.ID)] {
			return nil, fmt.Errorf("invalid plugin manifest in %s (expected api_version %d and matching id)", dir.Name(), sdk.Version)
		}
		if m.Form != nil {
			if e := validateFields(m.Form.Settings, 0); e != nil {
				return nil, fmt.Errorf("plugin %s: %w", m.ID, e)
			}
			if e := validateFields(m.Form.Action, 0); e != nil {
				return nil, fmt.Errorf("plugin %s: %w", m.ID, e)
			}
		}
		if !validKey(m.ID) {
			return nil, errors.New("invalid plugin id")
		}
		if m.Category == "" {
			m.Category = "action"
		}
		if e = m.resolve(base); e != nil {
			return nil, fmt.Errorf("plugin %s: %w", m.ID, e)
		}
		seen[strings.ToLower(m.ID)] = true
		items[m.ID] = m
	}
	return items, nil
}
func (m *Manifest) resolve(base string) error {
	if !filepath.IsLocal(m.Entry) || filepath.Ext(m.Entry) != ".wasm" || strings.ContainsAny(m.Entry, "\\:\x00") {
		return errors.New("entrypoint must be a local .wasm file")
	}
	entry := filepath.Join(base, filepath.FromSlash(m.Entry))
	real, e := filepath.EvalSymlinks(entry)
	if e != nil {
		return errors.New("entrypoint is missing")
	}
	dir, e := filepath.EvalSymlinks(base)
	if e != nil {
		return e
	}
	rel, e := filepath.Rel(dir, real)
	if e != nil || !filepath.IsLocal(rel) {
		return errors.New("entrypoint outside package")
	}
	info, e := os.Stat(real)
	if e != nil || !info.Mode().IsRegular() || info.Size() > maxModuleBytes {
		return errors.New("invalid entrypoint")
	}
	for _, permission := range m.Permissions {
		if !validPermission(permission) {
			return fmt.Errorf("unknown permission %q", permission)
		}
	}
	for _, s := range m.Secrets {
		if !identifier.MatchString(s.Field) || s.Collection != "" && (!identifier.MatchString(s.Collection) || !identifier.MatchString(s.Identity)) {
			return errors.New("invalid secret declaration")
		}
	}
	m.module, e = compileModule(real)
	return e
}
func (r Registry) List() []*Manifest {
	ids := make([]string, 0, len(r))
	for id := range r {
		ids = append(ids, id)
	}
	slices.Sort(ids)
	list := make([]*Manifest, 0, len(r))
	for _, id := range ids {
		list = append(list, r[id])
	}
	return list
}
