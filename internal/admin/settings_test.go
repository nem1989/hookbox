package admin

import (
	"context"
	"crypto/sha256"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/nem1989/hookbox/internal/catalog"
	"github.com/nem1989/hookbox/internal/config"
)

func TestServerSettingsTakeEffectAfterRestart(t *testing.T) {
	for _, sqlite := range []bool{false, true} {
		t.Run(fmt.Sprint("sqlite=", sqlite), func(t *testing.T) {
			dir := t.TempDir()
			path := filepath.Join(dir, "config.yaml")
			src := "general:\n  admin_port: 8081\n  admin_origin: https://admin.example.test\n"
			if sqlite {
				src += "  database_path: catalog.db\n"
			}
			src += "webhook: {}\nsecurity: {}\n"
			if err := os.WriteFile(path, []byte(src), 0600); err != nil {
				t.Fatal(err)
			}
			hash := fmt.Sprintf("%x", sha256.Sum256([]byte("administrator")))
			open := func(source []byte) (*Runtime, http.Handler) {
				t.Helper()
				cfg, err := config.Load(source, dir)
				if err != nil {
					t.Fatal(err)
				}
				rt, err := OpenRuntime(path, source, cfg, hash)
				if err != nil {
					t.Fatal(err)
				}
				t.Cleanup(rt.Close)
				h, err := New(path, hash, rt)
				if err != nil {
					t.Fatal(err)
				}
				return rt, h
			}
			call := func(h http.Handler, method, body, etag, host, origin string, local net.IP) *httptest.ResponseRecorder {
				r := httptest.NewRequest(method, "http://"+host+"/api/config", strings.NewReader(body))
				r.Header.Set("Authorization", "Bearer administrator")
				r.Header.Set("If-Match", etag)
				r.Header.Set("Origin", origin)
				r = r.WithContext(context.WithValue(r.Context(), http.LocalAddrContextKey, &net.TCPAddr{IP: local}))
				w := httptest.NewRecorder()
				h.ServeHTTP(w, r)
				return w
			}
			rt, h := open([]byte(src))
			fromProxy := func(h http.Handler, method, body, etag, origin string) *httptest.ResponseRecorder {
				return call(h, method, body, etag, "proxy.internal", origin, net.IPv4(127, 0, 0, 1))
			}
			const currentOrigin = "https://admin.example.test"
			const futureOrigin = "https://new.example.test"
			first := fromProxy(h, "GET", "", "", currentOrigin)
			if first.Code != 200 || first.Header().Get("X-Hookbox-Restart-Required") != "false" {
				t.Fatal(first)
			}
			if w := call(h, "GET", "", "", "127.0.0.1:8081", "http://127.0.0.1:8081", net.IPv4(192, 0, 2, 1)); w.Code != 403 {
				t.Fatalf("loopback Host accepted for non-loopback listener: %d", w.Code)
			}
			if w := call(h, "GET", "", "", "127.0.0.1:8081", "http://127.0.0.1:8081", net.IPv4(127, 0, 0, 1)); w.Code != 200 {
				t.Fatalf("direct local panel denied: %d", w.Code)
			}
			edit, err := config.Document(first.Body.Bytes(), false)
			if err != nil {
				t.Fatal(err)
			}
			general := edit["general"].(map[string]any)
			general["admin_port"] = 8091
			general["admin_allow_remote"] = true
			general["admin_origin"] = futureOrigin
			next, err := catalog.ToYAML(edit)
			if err != nil {
				t.Fatal(err)
			}
			saved := fromProxy(h, "PUT", string(next), first.Header().Get("ETag"), currentOrigin)
			if saved.Code != 204 {
				t.Fatal(saved)
			}
			pending := fromProxy(h, "GET", "", "", currentOrigin)
			if pending.Code != 200 || pending.Header().Get("X-Hookbox-Restart-Required") != "true" {
				t.Fatal(pending)
			}
			savedConfig, err := config.Load(pending.Body.Bytes(), dir)
			if err != nil {
				t.Fatal(err)
			}
			if savedConfig.General.AdminPort != 8091 || !savedConfig.General.AdminAllowRemote {
				t.Fatal("listener settings were not saved")
			}
			if got := rt.Snapshot().General.AdminPort; got != 8081 {
				t.Fatalf("running server settings changed before restart: %d", got)
			}
			if rt.Snapshot().General.AdminAllowRemote {
				t.Fatal("remote administration enabled before restart")
			}
			if w := fromProxy(h, "GET", "", "", futureOrigin); w.Code != 403 {
				t.Fatalf("new origin activated before restart: %d", w.Code)
			}
			persisted, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			newRT, restarted := open(persisted)
			applied := fromProxy(restarted, "GET", "", "", futureOrigin)
			if applied.Code != 200 || applied.Header().Get("X-Hookbox-Restart-Required") != "false" ||
				newRT.Snapshot().General.AdminPort != 8091 || !newRT.Snapshot().General.AdminAllowRemote {
				t.Fatal(applied)
			}
		})
	}
}
