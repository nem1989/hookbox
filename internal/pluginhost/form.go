package pluginhost

import (
	"errors"
	"slices"
)

type Option struct {
	Value string `json:"value"`
	Label string `json:"label"`
}
type Condition struct {
	Key     string `json:"key"`
	Value   string `json:"value"`
	Default string `json:"default,omitempty"`
}
type Field struct {
	Key         string     `json:"key"`
	Label       string     `json:"label"`
	Type        string     `json:"type"`
	Required    bool       `json:"required,omitempty"`
	Default     any        `json:"default,omitempty"`
	Placeholder string     `json:"placeholder,omitempty"`
	Options     []Option   `json:"options,omitempty"`
	From        string     `json:"from,omitempty"`
	Fields      []Field    `json:"fields,omitempty"`
	Add         string     `json:"add,omitempty"`
	Discovery   bool       `json:"discovery,omitempty"`
	When        *Condition `json:"when,omitempty"`
}
type Summary struct {
	Label      string `json:"label"`
	Collection string `json:"collection"`
	Detail     string `json:"detail"`
}
type Form struct {
	Settings      []Field  `json:"settings"`
	Action        []Field  `json:"action"`
	Summary       *Summary `json:"summary,omitempty"`
	ActionSummary string   `json:"action_summary,omitempty"`
}

func validKey(s string) bool {
	return identifier.MatchString(s) && !slices.Contains([]string{"constructor", "prototype", "__proto__"}, s)
}
func validateFields(fields []Field, depth int) error {
	if depth > 8 {
		return errors.New("plugin form is too deeply nested")
	}
	seen := map[string]bool{}
	for _, f := range fields {
		if !validKey(f.Key) || seen[f.Key] || f.Label == "" || !slices.Contains([]string{"text", "select", "password", "boolean", "lines", "list"}, f.Type) {
			return errors.New("invalid plugin form field")
		}
		seen[f.Key] = true
		if f.Type == "list" {
			if err := validateFields(f.Fields, depth+1); err != nil {
				return err
			}
		} else if len(f.Fields) > 0 {
			return errors.New("only list fields may have nested fields")
		}
		if f.From != "" && !validKey(f.From) || f.When != nil && !validKey(f.When.Key) {
			return errors.New("invalid plugin form reference")
		}
		if f.Type == "select" {
			values := map[string]bool{}
			for _, o := range f.Options {
				if o.Value == "" || o.Label == "" || values[o.Value] {
					return errors.New("invalid plugin form option")
				}
				values[o.Value] = true
			}
		}
	}
	return nil
}
