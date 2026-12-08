package actions

import (
	"bytes"
	"encoding/json"
	"errors"
	"github.com/nem1989/hookbox/internal/config"
	"log/slog"
	"net/url"
	"regexp"
	"strconv"
	"strings"
)

var templateInvalid = &Error{Code: "template_validation", Message: "Rendered action settings are invalid.", Status: 422}
var pathPart = regexp.MustCompile(`^(?:\.\s*([\pL_][\pL\pN_]*)|\[\s*(?:(0|[1-9][0-9]{0,8})|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'))\s*\])`)
var opening = regexp.MustCompile(`\{[\{%#]`)

type renderer struct {
	payload                                 any
	remaining, expressions, warnings, nodes int
	err                                     error
}

func splitExpr(s, delim string) (string, string, bool) {
	var q byte
	for i := 0; i < len(s); i++ {
		if q != 0 {
			if s[i] == '\\' {
				i++
				continue
			}
			if s[i] == q {
				q = 0
			}
			continue
		}
		if s[i] == '\'' || s[i] == '"' {
			q = s[i]
			continue
		}
		if strings.HasPrefix(s[i:], delim) {
			return s[:i], s[i+len(delim):], true
		}
	}
	return s, "", false
}
func literal(s string) (any, bool) {
	s = strings.TrimSpace(s)
	if len(s) > 1 && s[0] == '\'' && s[len(s)-1] == '\'' {
		s = "\"" + strings.ReplaceAll(strings.ReplaceAll(s[1:len(s)-1], "\\'", "'"), "\"", "\\\"") + "\""
	}
	switch s {
	case "None":
		s = "null"
	case "True":
		s = "true"
	case "False":
		s = "false"
	}
	if !json.Valid([]byte(s)) || s[0] == '{' || s[0] == '[' {
		return nil, false
	}
	var v any
	d := json.NewDecoder(strings.NewReader(s))
	d.UseNumber()
	returnValue := d.Decode(&v) == nil
	return v, returnValue
}
func scalar(v any) (string, bool) {
	switch x := v.(type) {
	case string:
		return x, true
	case json.Number:
		return string(x), true
	case bool:
		return strconv.FormatBool(x), true
	}
	return "", false
}
func (r *renderer) eval(expr string) (string, bool) {
	first, rest, has := splitExpr(expr, "|")
	s := strings.TrimSpace(first)
	var v any
	ok := true
	if strings.HasPrefix(s, "payload") {
		v = r.payload
		s = strings.TrimSpace(s[7:])
		for depth := 0; s != ""; depth++ {
			m := pathPart.FindStringSubmatch(s)
			if m == nil || depth >= 64 {
				return "", false
			}
			s = strings.TrimSpace(s[len(m[0]):])
			if m[2] != "" {
				n, _ := strconv.Atoi(m[2])
				a, yes := v.([]any)
				if yes && n < len(a) {
					v = a[n]
				} else {
					v = nil
					ok = false
				}
			} else {
				k := m[1]
				if k == "" {
					str, valid := literal(m[3])
					if !valid {
						return "", false
					}
					k = str.(string)
				}
				obj, _ := v.(map[string]any)
				v, ok = obj[k]
			}
		}
	} else {
		v, ok = literal(s)
		if !ok {
			return "", false
		}
	}
	for n := 0; has; n++ {
		if n >= 16 {
			return "", false
		}
		var f string
		f, rest, has = splitExpr(rest, "|")
		f = strings.TrimSpace(f)
		switch {
		case strings.HasPrefix(f, "default(") && strings.HasSuffix(f, ")"):
			d, valid := literal(f[8 : len(f)-1])
			if !valid {
				return "", false
			}
			if !ok || v == nil {
				v = d
				ok = true
			}
		case f == "tojson":
			if !ok {
				return "", false
			}
			var b bytes.Buffer
			e := json.NewEncoder(&b)
			e.SetEscapeHTML(false)
			if e.Encode(v) != nil || b.Len() > r.remaining+1 {
				return "", false
			}
			v = strings.TrimSuffix(b.String(), "\n")
		case f == "urlencode" || f == "string":
			if !ok {
				return "", false
			}
			x, valid := scalar(v)
			if !valid {
				return "", false
			}
			if f == "urlencode" {
				x = strings.ReplaceAll(url.QueryEscape(x), "+", "%20")
			}
			v = x
		default:
			return "", false
		}
	}
	if !ok {
		return "", false
	}
	return scalar(v)
}
func (r *renderer) text(s string) string {
	var out strings.Builder
	add := func(v string) {
		r.remaining -= len(v)
		if r.remaining < 0 {
			r.err = templateInvalid
			return
		}
		out.WriteString(v)
	}
	for r.err == nil {
		pos := opening.FindStringIndex(s)
		if pos == nil {
			add(s)
			break
		}
		add(s[:pos[0]])
		tag := s[pos[0]:pos[1]]
		s = s[pos[1]:]
		r.expressions++
		if r.expressions > 512 {
			r.err = templateInvalid
			break
		}
		delim := map[string]string{"{{": "}}", "{%": "%}", "{#": "#}"}[tag]
		expr, rest, closed := splitExpr(s, delim)
		s = rest
		val, ok := "", false
		if closed && tag == "{{" && len(expr) <= 4096 {
			val, ok = r.eval(expr)
		}
		if !ok && r.warnings < 32 {
			slog.Warn("invalid or missing action template value")
			r.warnings++
		}
		add(val)
	}
	return out.String()
}
func (r *renderer) walk(v any, depth int) any {
	r.nodes++
	if r.nodes > 10000 || depth > 64 || r.err != nil {
		r.err = templateInvalid
		return nil
	}
	switch x := v.(type) {
	case string:
		return r.text(x)
	case []any:
		for i := range x {
			x[i] = r.walk(x[i], depth+1)
		}
	case map[string]any:
		m := map[string]any{}
		for k, v := range x {
			key := r.text(k)
			if _, exists := m[key]; exists {
				r.err = templateInvalid
				return nil
			}
			m[key] = r.walk(v, depth+1)
		}
		return m
	}
	return v
}
func (r *renderer) raw(b json.RawMessage) (json.RawMessage, error) {
	if len(b) == 0 {
		return b, nil
	}
	var v any
	d := json.NewDecoder(bytes.NewReader(b))
	d.UseNumber()
	if d.Decode(&v) != nil {
		return nil, templateInvalid
	}
	return json.Marshal(r.walk(v, 0))
}
func (r *renderer) mapping(m map[string]string) map[string]string {
	res := map[string]string{}
	for k, v := range m {
		key := r.text(k)
		if _, ok := res[key]; ok {
			r.err = templateInvalid
		}
		res[key] = r.text(v)
	}
	return res
}
func prepare(a config.Action, payload json.RawMessage) (config.Action, error) {
	r := renderer{remaining: 1 << 20}
	dec := json.NewDecoder(bytes.NewReader(payload))
	dec.UseNumber()
	if dec.Decode(&r.payload) != nil {
		return a, templateInvalid
	}
	var err error
	switch a.Type {
	case "command":
		a.Command = append([]string(nil), a.Command...)
		for i := 1; i < len(a.Command); i++ {
			a.Command[i] = r.text(a.Command[i])
		}
		a.Env = r.mapping(a.Env)
	case "http":
		a.URL = r.text(a.URL)
		a.Headers = r.mapping(a.Headers)
		a.Body, err = r.raw(a.Body)
	case "plugin":
		// Provider credentials, endpoints and executable selectors stay bound to the administrator's entry.
		var data map[string]json.RawMessage
		if json.Unmarshal(a.Settings, &data) != nil {
			return a, templateInvalid
		}
		if a.Definition == nil {
			return a, templateInvalid
		}
		for _, k := range a.Definition.Templates {
			if b, ok := data[k]; ok {
				data[k], err = r.raw(b)
				if err != nil {
					return a, templateInvalid
				}
			}
		}
		a.Settings, err = json.Marshal(data)
	}
	a.Templates = false
	if errors.Join(err, r.err) != nil || a.Type != "plugin" && a.ValidateRendered() != nil {
		return a, templateInvalid
	}
	return a, nil
}
