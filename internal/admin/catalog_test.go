package admin

import (
	"bytes"
	"crypto/sha256"
	"fmt"
	"github.com/nem1989/hookbox/internal/catalog"
	"github.com/nem1989/hookbox/internal/config"
	"github.com/nem1989/hookbox/internal/plugintest"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const pluginSeed = `general: {database_path: hooks.db}
webhook: {}
security: {}
plugins:
  vsphere: {enabled: true, settings: {vcenters: [{id: test, url: "https://vc.example", username: user, password: sample-private-value}]}}
`

func TestStoreAndManagement(t *testing.T) {
	plugintest.Install(t, "vsphere")
	dir := t.TempDir()
	path := filepath.Join(dir, "config.yaml")
	os.WriteFile(path, []byte(pluginSeed), 0600)
	c, e := config.Load([]byte(pluginSeed), dir)
	if e != nil {
		t.Fatal(e)
	}
	hash := fmt.Sprintf("%x", sha256.Sum256([]byte("admin")))
	rt, e := OpenRuntime(path, []byte(pluginSeed), c, hash)
	if e != nil {
		t.Fatal(e)
	}
	defer rt.Close()
	h, e := New(path, hash, rt)
	if e != nil {
		t.Fatal(e)
	}
	req := func(method, route, body, etag string) *httptest.ResponseRecorder {
		r := httptest.NewRequest(method, route, strings.NewReader(body))
		r.Header.Set("Authorization", "Bearer admin")
		r.Header.Set("If-Match", etag)
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		return w
	}
	get := req("GET", "/api/config", "", "")
	if get.Code != 200 || strings.Contains(get.Body.String(), "sample-private") || !strings.Contains(get.Body.String(), "password_set") {
		t.Fatal("redaction failed", get.Code)
	}
	rev := get.Header().Get("ETag")
	public := get.Body.String()
	if w := req("PUT", "/api/config", strings.Replace(public, "vc.example", "different.example", 1), rev); w.Code != 422 {
		t.Fatal(w.Code)
	}
	if w := req("PUT", "/api/config", strings.Replace(public, "https://vc.example", "https://VC.EXAMPLE:443/", 1), rev); w.Code != 204 {
		t.Fatal(w.Code, w.Body)
	}
	w := req("PUT", "/api/config", public, rev)
	if w.Code != 412 {
		t.Fatal("stale save", w.Code)
	}
	raw, revision, e := rt.Store.Read([]byte(pluginSeed))
	if e != nil || !bytes.Contains(raw, []byte("sample-private")) || revision != 2 {
		t.Fatal(revision, e)
	}
	doc, _ := config.Document(raw, false)
	if e = rt.Store.Save(doc, revision-1); e != catalog.Conflict {
		t.Fatal("overwrote stale catalog", e)
	}
	if !bytes.Contains(rt.Snapshot().Plugins["vsphere"].Settings, []byte("sample-private-value")) {
		t.Fatal("missing credential")
	}
	for _, p := range []string{"/api/config", "/api/logs", "/api/interpreters/python/discover", "/admin/api/config"} {
		r := httptest.NewRequest("GET", p, nil)
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		if w.Code != 401 {
			t.Fatal(p, w.Code)
		}
		r.Header.Set("Origin", "https://other.example")
		r.Header.Set("Authorization", "Bearer admin")
		w = httptest.NewRecorder()
		h.ServeHTTP(w, r)
		if w.Code != 403 {
			t.Fatal(p, "cross origin")
		}
	}
	w = req("GET", "/admin/api/config", "", "")
	if w.Code != 200 || strings.Contains(w.Body.String(), "sample-private") {
		t.Fatal("legacy API", w.Code)
	}
	if e := rt.Retire(path, []byte(pluginSeed)); e != nil {
		t.Fatal(e)
	}
	backup, e := os.ReadFile(path + ".pre-sqlite.yaml")
	if e != nil || string(backup) != pluginSeed {
		t.Fatal("invalid backup")
	}
	after, _ := os.ReadFile(path)
	if bytes.Contains(after, []byte("sample-private")) {
		t.Fatal("migration left password in yaml")
	}
	password, e := os.ReadFile(filepath.Join(dir, ".hookbox-admin-password"))
	if e != nil {
		t.Fatal(e)
	}
	r := httptest.NewRequest(http.MethodPost, "/api/login", strings.NewReader(fmt.Sprintf(`{"username":"admin","password":%q}`, strings.TrimSpace(string(password)))))
	r.Header.Set("Content-Type", "application/json")
	w = httptest.NewRecorder()
	h.ServeHTTP(w, r)
	if w.Code != 200 || len(w.Result().Cookies()) != 1 {
		t.Fatal("password login", w.Code)
	}
	r = httptest.NewRequest(http.MethodPut, "/api/config", strings.NewReader(public))
	r.AddCookie(w.Result().Cookies()[0])
	w = httptest.NewRecorder()
	h.ServeHTTP(w, r)
	if w.Code != 401 && w.Code != 403 {
		t.Fatal("mutation without CSRF", w.Code)
	}
}
