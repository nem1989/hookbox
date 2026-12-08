package admin

import (
	"errors"
	"github.com/nem1989/hookbox/internal/catalog"
	"github.com/nem1989/hookbox/internal/config"
	"github.com/nem1989/hookbox/internal/pluginhost"
	"reflect"
)

func secretRows(settings map[string]any, s pluginhost.Secret) ([]map[string]any, error) {
	if settings == nil {
		return nil, nil
	}
	if s.Collection == "" {
		return []map[string]any{settings}, nil
	}
	if settings[s.Collection] == nil {
		return nil, nil
	}
	rows, ok := settings[s.Collection].([]any)
	if !ok {
		return nil, errors.New("invalid credential collection")
	}
	result := make([]map[string]any, 0, len(rows))
	for _, v := range rows {
		r := catalog.Obj(v)
		if r == nil {
			return nil, errors.New("invalid credential record")
		}
		result = append(result, r)
	}
	return result, nil
}
func publicConfig(src []byte) ([]byte, error) {
	doc, e := config.Document(src, false)
	if e != nil {
		return nil, e
	}
	reg, e := pluginhost.Installed()
	if e != nil {
		return nil, e
	}
	changed := false
	for id, raw := range catalog.Obj(doc["plugins"]) {
		p := catalog.Obj(raw)
		settings := catalog.Obj(p["settings"])
		if len(settings) == 0 {
			continue
		}
		m := reg[id]
		if m == nil {
			p["settings"] = map[string]any{"$hookbox_retained": true}
			changed = true
			continue
		}
		for _, s := range m.Secrets {
			rows, e := secretRows(settings, s)
			if e != nil {
				return nil, e
			}
			for _, row := range rows {
				password, _ := row[s.Field].(string)
				delete(row, s.Field)
				row[s.Field+"_set"] = password != ""
				changed = true
			}
		}
	}
	if !changed {
		return src, nil
	}
	return catalog.ToYAML(doc)
}
func sameRecord(row, old map[string]any, s pluginhost.Secret) bool {
	if old == nil {
		return false
	}
	for _, k := range s.Bind {
		if !reflect.DeepEqual(row[k], old[k]) {
			return false
		}
	}
	if s.Origin != "" {
		a, _ := row[s.Origin].(string)
		b, _ := old[s.Origin].(string)
		if a == "" || a != b && (config.Origin(a) == "" || config.Origin(a) != config.Origin(b)) {
			return false
		}
	}
	return true
}
func restoreConfig(src, current []byte) ([]byte, error) {
	doc, e := config.Document(src, false)
	if e != nil {
		return nil, e
	}
	saved, e := config.Document(current, false)
	if e != nil {
		return nil, e
	}
	reg, e := pluginhost.Installed()
	if e != nil {
		return nil, e
	}
	changed := false
	for id, raw := range catalog.Obj(doc["plugins"]) {
		p := catalog.Obj(raw)
		settings := catalog.Obj(p["settings"])
		prior := catalog.Obj(catalog.Obj(saved["plugins"])[id])
		oldSettings := catalog.Obj(prior["settings"])
		if reflect.DeepEqual(settings, map[string]any{"$hookbox_retained": true}) {
			if prior == nil {
				return nil, errors.New("missing stored plugin settings")
			}
			p["settings"] = prior["settings"]
			changed = true
			continue
		}
		m := reg[id]
		if m == nil {
			continue
		}
		for _, s := range m.Secrets {
			rows, e := secretRows(settings, s)
			if e != nil {
				return nil, e
			}
			olds, e := secretRows(oldSettings, s)
			if e != nil {
				return nil, e
			}
			byID := map[string]map[string]any{}
			for _, r := range olds {
				key, _ := r[s.Identity].(string)
				byID[key] = r
			}
			for _, r := range rows {
				key, _ := r[s.Identity].(string)
				old := byID[key]
				marker, has := r[s.Field+"_set"]
				if has {
					if _, ok := marker.(bool); !ok {
						return nil, errors.New("invalid credential indicator")
					}
					delete(r, s.Field+"_set")
					changed = true
				}
				if value, exists := r[s.Field]; exists && value != "" {
					continue
				}
				oldValue, _ := old[s.Field].(string)
				if !has && oldValue == "" {
					continue
				}
				if !sameRecord(r, old, s) || oldValue == "" {
					if marker == false && oldValue == "" {
						continue
					}
					return nil, errors.New("a new credential is required for the changed connection")
				}
				r[s.Field] = oldValue
				changed = true
			}
		}
	}
	if !changed {
		return src, nil
	}
	return catalog.ToYAML(doc)
}
