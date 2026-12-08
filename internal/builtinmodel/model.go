// Package builtinmodel validates the configuration inside the shipped modules.
package builtinmodel

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"
)

var nameRE = regexp.MustCompile(`^[a-zA-Z0-9][A-Za-z0-9_.-]*$`)

func strict(b []byte, v any) error {
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	return d.Decode(v)
}
func validURL(s string) bool {
	u, e := url.Parse(s)
	if e != nil || u.Hostname() == "" || u.User != nil || u.Fragment != "" || (u.Scheme != "http" && u.Scheme != "https") || strings.ContainsAny(s, " \t\r\n") {
		return false
	}
	if p := u.Port(); p != "" {
		v, e := strconv.Atoi(p)
		return e == nil && v >= 1 && v <= 65535
	}
	return true
}
func Origin(raw string) string {
	if !validURL(raw) || strings.ContainsAny(raw, "?#%\\") {
		return ""
	}
	u, e := url.Parse(raw)
	if e != nil || u.Scheme != "https" || (u.Path != "" && u.Path != "/") {
		return ""
	}
	host := strings.ToLower(u.Hostname())
	if strings.Contains(host, ":") {
		host = "[" + host + "]"
	}
	if p := u.Port(); p != "" && p != "443" {
		host += ":" + p
	}
	return "https://" + host
}

type Plugin struct {
	Enabled     bool            `json:"enabled"`
	Settings    json.RawMessage `json:"settings"`
	Centers     []Center        `json:"-"`
	Interpreter Interpreter     `json:"-"`
}
type Center struct {
	ID       string `json:"id"`
	Name     string `json:"name"`
	URL      string `json:"url"`
	Username string `json:"username"`
	Password string `json:"password"`
	CA       string `json:"ca_file"`
	Verify   *bool  `json:"verify_tls"`
}
type Version struct {
	ID         string `json:"id"`
	Name       string `json:"name"`
	Executable string `json:"executable"`
	Encoding   string `json:"output_encoding"`
}
type Interpreter struct {
	Versions  []Version         `json:"versions"`
	Arguments []string          `json:"arguments"`
	Cwd       string            `json:"cwd"`
	Env       map[string]string `json:"env"`
}
type Parameter struct {
	Name  string `json:"name"`
	Value string `json:"value"`
}
type PluginAction struct {
	Center     string            `json:"vcenter"`
	Operation  string            `json:"operation"`
	Source     string            `json:"vm_name_source"`
	Name       *string           `json:"vm_name"`
	Pointer    *string           `json:"vm_name_pointer"`
	Version    string            `json:"version"`
	Script     string            `json:"script_path"`
	Cwd        string            `json:"cwd"`
	Stdin      bool              `json:"stdin_from_payload"`
	Args       []string          `json:"arguments"`
	Env        map[string]string `json:"env"`
	Parameters []Parameter       `json:"parameters"`
}

type Config struct{ Plugins map[string]*Plugin }
type Action struct {
	Plugin    string
	Enabled   bool
	Settings  json.RawMessage
	Detail    PluginAction
	Provider  *Plugin
	Timeout   float64
	MaxOutput int64
}

func VMName(s string) bool {
	return strings.TrimSpace(s) != "" && utf8.RuneCountInString(s) <= 1024 && strings.IndexFunc(s, unicode.IsControl) < 0
}
func fields(b json.RawMessage, allowed string) error {
	if len(b) == 0 {
		return nil
	}
	var m map[string]json.RawMessage
	if json.Unmarshal(b, &m) != nil || m == nil {
		return errors.New("expected settings object")
	}
	keys := strings.Fields(allowed)
	for k := range m {
		if !slices.Contains(keys, k) {
			return errors.New("unknown plugin setting")
		}
	}
	return nil
}
func validEnv(env map[string]string) bool {
	for k, v := range env {
		if k == "" || strings.ContainsAny(k, "=\x00") || strings.ContainsRune(v, 0) {
			return false
		}
	}
	return true
}
func validArgs(id string, args []string) bool {
	ps := map[string][]string{"-executionpolicy": strings.Fields("allsigned bypass default remotesigned restricted undefined unrestricted"), "-inputformat": {"text", "xml"}, "-outputformat": {"text"}, "-windowstyle": strings.Fields("normal minimized maximized hidden")}
	for i := 0; i < len(args); i++ {
		v := args[i]
		if id == "python" {
			if slices.Contains(strings.Fields("-u -B -s -S -P -q -O -OO"), v) {
				continue
			}
			if i+1 == len(args) {
				return false
			}
			i++
			if v == "-X" && slices.Contains(strings.Fields("utf8 utf8=1 dev faulthandler tracemalloc"), args[i]) || v == "-W" && args[i] != "" && !strings.HasPrefix(args[i], "-") && !strings.ContainsRune(args[i], 0) {
				continue
			}
			return false
		}
		v = strings.ToLower(v)
		if slices.Contains(strings.Fields("-nologo -noprofile -noninteractive -sta -mta"), v) {
			continue
		}
		if i+1 == len(args) || !slices.Contains(ps[v], strings.ToLower(args[i+1])) {
			return false
		}
		i++
	}
	return true
}

var windowsPath = regexp.MustCompile(`^(?:[A-Za-z]:[\\/]|\\\\[^\\]+\\[^\\]+)`)
var paramName = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*$`)

func (c *Config) validateProviders() error {
	for id, p := range c.Plugins {
		if p == nil || !nameRE.MatchString(id) {
			return errors.New("invalid plugin")
		}
		b := p.Settings
		if len(b) == 0 {
			b = []byte("{}")
		}
		seen := map[string]bool{}
		switch id {
		case "vsphere":
			var settings struct {
				Centers []Center `json:"vcenters"`
			}
			if err := strict(b, &settings); err != nil {
				return errors.New("invalid vSphere settings")
			}
			for i := range settings.Centers {
				v := &settings.Centers[i]
				key := strings.ToLower(v.ID)
				v.URL = Origin(v.URL)
				if seen[key] || !nameRE.MatchString(v.ID) || len(v.ID) > 128 || v.URL == "" || strings.TrimSpace(v.Username) == "" || strings.Contains(v.Username, ":") || strings.IndexFunc(v.Username, unicode.IsControl) >= 0 || v.Password == "" || len(v.Password) > 16384 || strings.ContainsRune(v.Password, 0) || v.Verify != nil && !*v.Verify {
					return errors.New("invalid vCenter connection")
				}
				seen[key] = true
			}
			p.Centers = settings.Centers
		case "python", "powershell":
			it := Interpreter{}
			allow := "versions arguments cwd"
			if id == "python" {
				allow += " env"
				it.Arguments = []string{"-u"}
			} else {
				it.Arguments = []string{"-NoProfile", "-NonInteractive"}
			}
			if fields(b, allow) != nil || strict(b, &it) != nil || !validArgs(id, it.Arguments) || !validEnv(it.Env) {
				return fmt.Errorf("invalid %s interpreter settings", id)
			}
			for i := range it.Versions {
				v := &it.Versions[i]
				k := strings.ToLower(v.ID)
				if v.Encoding == "" {
					v.Encoding = "utf-8"
				}
				if seen[k] || !nameRE.MatchString(v.ID) || !slices.Contains([]string{"utf-8", "cp866", "cp1251"}, v.Encoding) || (!filepath.IsAbs(v.Executable) && !strings.HasPrefix(v.Executable, "/") && !windowsPath.MatchString(v.Executable)) || strings.ContainsRune(v.Executable, 0) || slices.Contains(strings.Fields(".bat .cmd .ps1 .py .pyw .sh"), strings.ToLower(filepath.Ext(v.Executable))) {
					return errors.New("invalid interpreter version")
				}
				seen[k] = true
			}
			p.Interpreter = it
		default:
			if p.Enabled {
				return errors.New("unknown enabled plugin")
			}
		}
	}
	return nil
}
func (a *Action) validatePlugin() error {
	if !nameRE.MatchString(a.Plugin) {
		return errors.New("invalid plugin identifier")
	}
	var d PluginAction
	b := a.Settings
	if len(b) == 0 {
		b = []byte("{}")
	}
	active := a.Enabled && a.Provider != nil && a.Provider.Enabled
	switch a.Plugin {
	case "vsphere":
		d.Source = "manual"
		if fields(b, "vcenter operation vm_name_source vm_name vm_name_pointer") != nil || strict(b, &d) != nil || !nameRE.MatchString(d.Center) || !slices.Contains([]string{"power_on", "power_off"}, d.Operation) {
			return errors.New("invalid vSphere action")
		}
		if d.Source == "manual" {
			if d.Name == nil || !VMName(*d.Name) || d.Pointer != nil {
				return errors.New("expected a VM name")
			}
		} else if d.Source != "payload" || d.Name != nil || d.Pointer == nil || !validPointer(*d.Pointer) {
			return errors.New("expected a JSON pointer for VM name")
		}
		if active && !slices.ContainsFunc(a.Provider.Centers, func(v Center) bool { return v.ID == d.Center }) {
			return errors.New("unknown vCenter")
		}
	case "python", "powershell":
		allow := "version script_path cwd stdin_from_payload"
		ext := ".ps1"
		if a.Plugin == "python" {
			ext = ".py"
			allow += " env arguments"
		} else {
			allow += " parameters"
		}
		if fields(b, allow) != nil || strict(b, &d) != nil || !nameRE.MatchString(d.Version) || !strings.EqualFold(filepath.Ext(d.Script), ext) || strings.ContainsRune(d.Script, 0) || !validEnv(d.Env) {
			return errors.New("invalid script settings")
		}
		if active && !slices.ContainsFunc(a.Provider.Interpreter.Versions, func(v Version) bool { return v.ID == d.Version }) {
			return errors.New("unknown interpreter version")
		}
		seen := map[string]bool{}
		for _, p := range d.Parameters {
			k := strings.ToLower(p.Name)
			if seen[k] || !paramName.MatchString(p.Name) || strings.ContainsRune(p.Value, 0) {
				return errors.New("invalid script parameter")
			}
			seen[k] = true
		}
		for _, v := range d.Args {
			if strings.ContainsRune(v, 0) {
				return errors.New("invalid script argument")
			}
		}
	}
	a.Detail = d
	return nil
}
func validPointer(p string) bool {
	if len(p) > 2048 || strings.Count(p, "/") > 64 || strings.IndexFunc(p, unicode.IsControl) >= 0 || p != "" && p[0] != '/' {
		return false
	}
	for i := 0; i < len(p); i++ {
		if p[i] == '~' {
			i++
			if i == len(p) || p[i] != '0' && p[i] != '1' {
				return false
			}
		}
	}
	return true
}

func Prepare(id string, settings, action json.RawMessage, active bool) (Action, error) {
	p := &Plugin{Enabled: active, Settings: settings}
	c := Config{Plugins: map[string]*Plugin{id: p}}
	a := Action{Plugin: id, Settings: action, Enabled: true, Provider: p}
	if err := c.validateProviders(); err != nil {
		return a, err
	}
	if action != nil {
		if err := a.validatePlugin(); err != nil {
			return a, err
		}
	}
	return a, nil
}
