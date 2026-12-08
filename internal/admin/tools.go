package admin

import (
	"context"
	"github.com/nem1989/hookbox/internal/pluginhost"
	"github.com/nem1989/hookbox/internal/server"
	"github.com/nem1989/hookbox/sdk"
	"log/slog"
	"net/http"

	"path/filepath"

	"slices"
	"strconv"
	"strings"
	"sync"
	"time"
)

// Only allow-listed application fields enter the management log.
type logEntry struct {
	ID        int64  `json:"id"`
	Timestamp string `json:"timestamp"`
	Level     string `json:"level"`
	Message   string `json:"message"`
}

var journal struct {
	sync.Mutex
	seq     int64
	entries [1000]logEntry
}

type Capture struct{ slog.Handler }

func (h Capture) Handle(ctx context.Context, r slog.Record) error {
	msg := r.Message
	r.Attrs(func(a slog.Attr) bool {
		if slices.Contains([]string{"webhook", "request_id", "status", "management", "address"}, a.Key) {
			msg += " " + a.Key + "=" + a.Value.String()
		}
		return true
	})
	journal.Lock()
	journal.seq++
	journal.entries[(journal.seq-1)%1000] = logEntry{journal.seq, r.Time.UTC().Format(time.RFC3339Nano), r.Level.String(), msg}
	journal.Unlock()
	return h.Handler.Handle(ctx, r)
}
func serveLogs(w http.ResponseWriter, r *http.Request) {
	if r.Method != "GET" {
		http.Error(w, "Method not allowed", 405)
		return
	}
	q := r.URL.Query()
	limit := int64(200)
	var after int64
	for k, values := range q {
		if len(values) != 1 {
			http.Error(w, "Invalid log query", 422)
			return
		}
		v, e := strconv.ParseInt(values[0], 10, 64)
		if e != nil || v < 0 {
			http.Error(w, "Invalid log query", 422)
			return
		}
		switch k {
		case "limit":
			if v < 1 || v > 1000 {
				http.Error(w, "Invalid log limit", 422)
				return
			}
			limit = v
		case "after_id":
			after = v
		default:
			http.Error(w, "Invalid log query", 422)
			return
		}
	}
	journal.Lock()
	seq := journal.seq
	entries := []logEntry{}
	if after < seq {
		for i := max(after+1, seq-limit+1); i <= seq; i++ {
			entries = append(entries, journal.entries[(i-1)%1000])
		}
	}
	journal.Unlock()
	server.JSON(w, 200, map[string]any{"entries": entries, "last_id": seq, "capacity": 1000})
}
func (p *panel) discover(w http.ResponseWriter, r *http.Request) {
	if r.Method != "GET" {
		http.Error(w, "Method not allowed", 405)
		return
	}
	parts := strings.Split(strings.Trim(strings.TrimPrefix(r.URL.Path, "/admin"), "/"), "/")
	if len(parts) != 4 || parts[0] != "api" || (parts[1] != "plugins" && parts[1] != "interpreters") {
		http.NotFound(w, r)
		return
	}
	registry, e := pluginhost.Installed()
	if e != nil {
		http.Error(w, "Cannot read plugin directory", 500)
		return
	}
	m := registry[parts[2]]
	if m == nil || !m.Discover {
		http.NotFound(w, r)
		return
	}
	res, e := m.Call(r.Context(), sdk.Request{Operation: "discover", BaseDir: filepath.Dir(p.path)})
	if e != nil {
		http.Error(w, "Plugin discovery failed", 502)
		return
	}
	server.JSON(w, 200, res.Result)
}
