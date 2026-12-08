package server

import (
	"context"
	"crypto/sha256"
	"fmt"
	"github.com/nem1989/hookbox/internal/config"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestLiveGroupRevocation(t *testing.T) {
	src := fmt.Sprintf(`webhook:
  gate: {groups: [infra], actions: [{type: plugin, plugin: absent}]}
security:
  roles: {op: {groups: [infra]}}
  users: {u: {roles: [op]}}
  tokens: {t: {user: u, sha256: "%x"}}
`, sha256.Sum256([]byte("fixture")))
	snapshot, e := config.Load([]byte(src), ".")
	if e != nil {
		t.Fatal(e)
	}
	h := NewDynamicHooks(context.Background(), snapshot, func() *config.Config { return snapshot })
	call := func() int {
		req := httptest.NewRequest("POST", "/hooks/gate", nil)
		req.Header.Set("Authorization", "Bearer fixture")
		w := httptest.NewRecorder()
		h.ServeHTTP(w, req)
		return w.Code
	}
	if call() != 200 {
		t.Fatal("group grant ignored")
	}
	snapshot, e = config.Load([]byte(strings.Replace(src, "op: {groups: [infra]}", "op: []", 1)), ".")
	if e != nil || call() != 403 {
		t.Fatal("live revocation failed", e)
	}
}
