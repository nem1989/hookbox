package config

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/nem1989/hookbox/internal/pluginhost"
	"github.com/nem1989/hookbox/sdk"
	"net/url"
	"strings"
)

type Plugin struct {
	Enabled    bool                 `json:"enabled"`
	Settings   json.RawMessage      `json:"settings"`
	Definition *pluginhost.Manifest `json:"-"`
}

func (s *Security) UnmarshalJSON(b []byte) error {
	var data struct {
		Roles  map[string]json.RawMessage `json:"roles"`
		Users  map[string]*User           `json:"users"`
		Tokens map[string]*Token          `json:"tokens"`
	}
	if err := strict(b, &data); err != nil {
		return err
	}
	s.Users, s.Tokens = data.Users, data.Tokens
	s.Roles = map[string][]string{}
	s.GroupRoles = map[string][]string{}
	for id, row := range data.Roles {
		var role struct {
			Hooks  []string `json:"webhooks"`
			Groups []string `json:"groups"`
		}
		if len(row) > 0 && row[0] == '[' {
			if err := strict(row, &role.Hooks); err != nil {
				return err
			}
		} else if err := strict(row, &role); err != nil || string(row) == "null" {
			return errors.New("invalid role")
		}
		s.Roles[id] = role.Hooks
		s.GroupRoles[id] = role.Groups
	}
	return nil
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
func validActionURL(s string, templates bool) bool {
	if !templates || !strings.Contains(s, "{{") {
		return validURL(s)
	}
	// Only the path and query can depend on a webhook payload.
	mark := strings.Index(s, "{{")
	start := strings.Index(s, "://")
	if start < 0 {
		return false
	}
	path := strings.IndexAny(s[start+3:], "/?")
	return path >= 0 && mark > start+3+path && validURL(s[:mark]+"x")
}
func (a *Action) ValidateRendered() error { return a.validate(a.Base) }

func (c *Config) validateProviders(dir string) error {
	installed, e := pluginhost.Installed()
	if e != nil {
		return e
	}
	c.Installed = installed
	for id, p := range c.Plugins {
		if p == nil || !nameRE.MatchString(id) {
			return errors.New("invalid plugin")
		}
		p.Definition = installed[id]
		if p.Definition == nil {
			if p.Enabled {
				return fmt.Errorf("enabled plugin %s is not installed", id)
			}
			continue
		}
		if len(p.Settings) > 0 && p.Settings[0] != '{' {
			return fmt.Errorf("plugin %s settings must be an object", id)
		}
		if p.Definition.Validate {
			_, e := p.Definition.Call(context.Background(), sdk.Request{Operation: "validate_settings", Settings: p.Settings, BaseDir: dir, Active: p.Enabled})
			if e != nil {
				return fmt.Errorf("plugin %s: %w", id, e)
			}
		}
	}
	return nil
}
func (a *Action) validatePlugin(dir string) error {
	if !nameRE.MatchString(a.Plugin) {
		return errors.New("invalid plugin id")
	}
	if len(a.Settings) == 0 {
		a.Settings = json.RawMessage("{}")
	}
	if a.Settings[0] != '{' {
		return errors.New("plugin action settings must be an object")
	}
	if a.Definition != nil && a.Definition.Validate {
		var settings json.RawMessage
		active := a.Enabled && a.Provider != nil && a.Provider.Enabled
		if a.Provider != nil {
			settings = a.Provider.Settings
		}
		_, e := a.Definition.Call(context.Background(), sdk.Request{Operation: "validate_action", BaseDir: dir, Settings: settings, Action: a.Settings, Active: active})
		return e
	}
	return nil
}
