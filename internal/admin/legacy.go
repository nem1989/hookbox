package admin

import (
	"encoding/json"
	"errors"
	"github.com/nem1989/hookbox/internal/catalog"
	"github.com/nem1989/hookbox/internal/config"
	"github.com/nem1989/hookbox/internal/pluginhost"
	"github.com/nem1989/hookbox/internal/server"
	"net/http"
)

func (p *panel) legacy(w http.ResponseWriter, r *http.Request) {
	if p.runtime == nil || p.runtime.Store == nil {
		http.NotFound(w, r)
		return
	}
	rt := p.runtime
	p.mu.Lock()
	defer p.mu.Unlock()
	tokenRoute := r.URL.Path == "/admin/api/tokens"
	if (tokenRoute && r.Method != "POST") || (!tokenRoute && r.Method != "GET" && r.Method != "PUT") {
		http.Error(w, "Method not allowed", 405)
		return
	}
	seed, _, e := readLimited(p.path)
	if e != nil {
		http.Error(w, "Cannot read configuration", 500)
		return
	}
	b, rev, e := rt.Store.Read(seed)
	if e != nil {
		http.Error(w, "Catalog unavailable", 503)
		return
	}
	public, e := publicConfig(b)
	if e != nil {
		http.Error(w, "Invalid catalog", 500)
		return
	}
	doc, e := config.Document(public, false)
	if e != nil {
		http.Error(w, "Invalid catalog", 500)
		return
	}
	var issued string
	if r.Method != "GET" {
		var body struct {
			Revision *int64         `json:"revision"`
			Webhook  map[string]any `json:"webhook"`
			Security map[string]any `json:"security"`
			Plugins  map[string]any `json:"plugins"`
			Name     string         `json:"name"`
			User     string         `json:"user"`
			Roles    []string       `json:"roles"`
			Enabled  *bool          `json:"enabled"`
		}
		dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, config.MaxSize))
		dec.UseNumber()
		dec.DisallowUnknownFields()
		if dec.Decode(&body) != nil || body.Revision == nil {
			http.Error(w, "Invalid catalog request", 422)
			return
		}
		if *body.Revision != rev {
			http.Error(w, "Catalog changed", 409)
			return
		}
		if tokenRoute {
			security := catalog.Obj(doc["security"])
			tokens := catalog.Obj(security["tokens"])
			if tokens == nil {
				tokens = map[string]any{}
				security["tokens"] = tokens
			}
			if _, ok := tokens[body.Name]; ok {
				http.Error(w, "Token already exists", 409)
				return
			}
			issued, e = nonce()
			if e != nil {
				http.Error(w, "Cannot issue token", 500)
				return
			}
			enabled := body.Enabled == nil || *body.Enabled
			tokens[body.Name] = map[string]any{"user": body.User, "roles": body.Roles, "enabled": enabled, "sha256": digest(issued)}
		} else {
			if body.Webhook == nil || body.Security == nil {
				http.Error(w, "Missing webhook or security section", 422)
				return
			}
			doc["webhook"], doc["security"] = body.Webhook, body.Security
			if body.Plugins != nil {
				doc["plugins"] = body.Plugins
			}
		}
		raw, e := catalog.ToYAML(doc)
		if e == nil {
			raw, e = restoreConfig(raw, b)
		}
		if e != nil {
			http.Error(w, "Invalid catalog credentials", 422)
			return
		}
		cfg, e := config.Load(raw, rt.dir)
		if e != nil || !rt.distinct(cfg) {
			http.Error(w, "Invalid catalog settings", 422)
			return
		}
		incoming, e := config.Document(raw, false)
		if e != nil {
			http.Error(w, "Invalid catalog", 422)
			return
		}
		if e = rt.Store.Save(incoming, rev); e != nil {
			if errors.Is(e, catalog.Conflict) {
				http.Error(w, "Catalog changed", 409)
			} else {
				http.Error(w, "Cannot write catalog", 503)
			}
			return
		}
		rev++
		rt.publish(cfg, seed, rev)
		public, e = publicConfig(raw)
		if e != nil {
			http.Error(w, "Cannot read saved catalog", 500)
			return
		}
		doc, e = config.Document(public, false)
		if e != nil {
			http.Error(w, "Invalid saved catalog", 500)
			return
		}
	}
	doc["revision"] = rev
	reg, e := pluginhost.Installed()
	if e != nil {
		http.Error(w, "Plugin catalog unavailable", 500)
		return
	}
	doc["plugin_catalog"] = reg.List()
	if issued != "" {
		doc["token"] = issued
	}
	server.JSON(w, 200, doc)
}
