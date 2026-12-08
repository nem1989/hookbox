package admin

import (
	"crypto/pbkdf2"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"github.com/nem1989/hookbox/internal/server"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"
	"unicode/utf8"
)

const cookieName = "hookbox_admin"

func nonce() (string, error) {
	var b [32]byte
	_, e := rand.Read(b[:])
	return hex.EncodeToString(b[:]), e
}
func digest(s string) string { v := sha256.Sum256([]byte(s)); return hex.EncodeToString(v[:]) }
func derive(pass, salt string, iterations int) (string, error) {
	n := utf8.RuneCountInString(pass)
	s, e := hex.DecodeString(salt)
	if e != nil || len(s) != 32 || iterations < 1 || iterations > 2000000 || n < 12 || n > 1024 {
		return "", errors.New("invalid administrator password")
	}
	b, e := pbkdf2.Key(sha256.New, pass, s, iterations, 32)
	return hex.EncodeToString(b), e
}
func schema(db *sql.DB) error {
	_, e := db.Exec(`CREATE TABLE IF NOT EXISTS admin_credentials (id INTEGER PRIMARY KEY CHECK(id=1),salt TEXT NOT NULL,digest TEXT NOT NULL,iterations INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS admin_sessions (digest TEXT PRIMARY KEY,csrf TEXT NOT NULL,expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS admin_login_attempts(client TEXT PRIMARY KEY,started REAL NOT NULL,attempts INTEGER NOT NULL)`)
	return e
}
func setPassword(tx *sql.Tx, password string) error {
	salt, e := nonce()
	if e != nil {
		return e
	}
	key, e := derive(password, salt, 600000)
	if e != nil {
		return e
	}
	if _, e = tx.Exec("INSERT OR REPLACE INTO admin_credentials VALUES(1,?,?,600000)", salt, key); e != nil {
		return e
	}
	_, e = tx.Exec("DELETE FROM admin_sessions; DELETE FROM admin_login_attempts")
	return e
}
func (rt *Runtime) ResetPassword(password string) error {
	if rt.Store == nil {
		return errors.New("administrator passwords require a SQLite catalog")
	}
	db := rt.Store.DB
	if e := schema(db); e != nil {
		return e
	}
	tx, e := db.Begin()
	if e != nil {
		return e
	}
	defer tx.Rollback()
	if e = setPassword(tx, password); e != nil {
		return e
	}
	return tx.Commit()
}
func (rt *Runtime) ensurePassword() error {
	db := rt.Store.DB
	if e := schema(db); e != nil {
		return e
	}
	tx, e := db.Begin()
	if e != nil {
		return e
	}
	defer tx.Rollback()
	var count int
	if e = tx.QueryRow("SELECT COUNT(*) FROM admin_credentials WHERE id=1").Scan(&count); e != nil || count > 0 {
		return e
	}
	pass, e := nonce()
	if e != nil {
		return e
	}
	if e = setPassword(tx, pass); e != nil {
		return e
	}
	f, e := os.OpenFile(filepath.Join(filepath.Dir(rt.DatabaseFile), ".hookbox-admin-password"), os.O_WRONLY|os.O_EXCL|os.O_CREATE, 0600)
	if e != nil {
		return errors.New("cannot create initial password file; use --set-admin-password to recover access")
	}
	_, e = f.WriteString(pass + "\n")
	if e == nil {
		e = f.Sync()
	}
	closeErr := f.Close()
	if e != nil {
		return e
	}
	if closeErr != nil {
		return closeErr
	}
	return tx.Commit()
}
func (p *panel) sameOrigin(r *http.Request) bool {
	origin := "http://" + r.Host
	if r.TLS != nil {
		origin = "https://" + r.Host
	}
	values := r.Header.Values("Origin")
	if strings.EqualFold(r.Header.Get("Sec-Fetch-Site"), "cross-site") || len(values) > 1 {
		return false
	}
	if len(values) == 0 {
		return true
	}
	if p.runtime == nil || p.runtime.activeGeneral.AdminOrigin == "" {
		return values[0] == origin
	}
	return values[0] == p.runtime.activeGeneral.AdminOrigin || values[0] == origin && directLoopback(r)
}

func directLoopback(r *http.Request) bool {
	local, ok := r.Context().Value(http.LocalAddrContextKey).(*net.TCPAddr)
	if !ok || !local.IP.IsLoopback() {
		return false
	}
	host, _, err := net.SplitHostPort(r.Host)
	if err != nil {
		host = strings.Trim(r.Host, "[]")
	}
	return strings.EqualFold(host, "localhost") || net.ParseIP(host).IsLoopback()
}
func (p *panel) session(r *http.Request) (string, string) {
	if p.runtime == nil || p.runtime.Store == nil {
		return "", ""
	}
	cookie, e := r.Cookie(cookieName)
	if e != nil || len(cookie.Value) > 128 {
		return "", ""
	}
	var csrf string
	hash := digest(cookie.Value)
	if p.runtime.Store.DB.QueryRow("SELECT csrf FROM admin_sessions WHERE digest=? AND expires>?", hash, time.Now().Unix()).Scan(&csrf) != nil {
		return "", ""
	}
	return hash, csrf
}
func (p *panel) sessionAuthorized(r *http.Request) bool {
	_, csrf := p.session(r)
	if csrf == "" {
		return false
	}
	if r.Method == "GET" || r.Method == "HEAD" {
		return true
	}
	tokens := r.Header.Values("X-CSRF-Token")
	return len(tokens) == 1 && subtle.ConstantTimeCompare([]byte(csrf), []byte(tokens[0])) == 1
}
func (p *panel) authRoute(w http.ResponseWriter, r *http.Request) bool {
	path := strings.TrimPrefix(strings.TrimPrefix(r.URL.Path, "/admin"), "/api/")
	if path != "login" && path != "logout" && path != "session" && path != "password" {
		return false
	}
	if p.runtime == nil || p.runtime.Store == nil {
		http.NotFound(w, r)
		return true
	}
	if path == "session" && r.Method == "GET" {
		_, csrf := p.session(r)
		if csrf == "" {
			http.Error(w, "Login required", 401)
		} else {
			server.JSON(w, 200, map[string]string{"username": "admin", "csrf_token": csrf})
		}
		return true
	}
	if r.Method != "POST" || path == "session" {
		http.Error(w, "Method not allowed", 405)
		return true
	}
	db := p.runtime.Store.DB
	if path == "logout" {
		if !p.sessionAuthorized(r) {
			http.Error(w, "Session or CSRF token invalid", 403)
			return true
		}
		h, _ := p.session(r)
		if _, e := db.Exec("DELETE FROM admin_sessions WHERE digest=?", h); e != nil {
			http.Error(w, "Session unavailable", 503)
			return true
		}
		http.SetCookie(w, &http.Cookie{Name: cookieName, Path: "/", MaxAge: -1, HttpOnly: true, SameSite: http.SameSiteStrictMode})
		w.WriteHeader(204)
		return true
	}
	if path == "password" && !p.sessionAuthorized(r) {
		http.Error(w, "Session or CSRF token invalid", 403)
		return true
	}
	if !strings.EqualFold(strings.TrimSpace(strings.Split(r.Header.Get("Content-Type"), ";")[0]), "application/json") {
		http.Error(w, "Expected JSON", 415)
		return true
	}
	var input struct {
		Username string `json:"username"`
		Password string `json:"password"`
		Current  string `json:"current_password"`
		New      string `json:"new_password"`
	}
	dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, 16384))
	dec.DisallowUnknownFields()
	if dec.Decode(&input) != nil {
		http.Error(w, "Invalid fields", 422)
		return true
	}
	ip, _, _ := net.SplitHostPort(r.RemoteAddr)
	if code := admit(db, ip); code != 0 {
		w.Header().Set("Retry-After", "60")
		http.Error(w, "Login unavailable", code)
		return true
	}
	tx, e := db.Begin()
	if e != nil {
		http.Error(w, "Login unavailable", 503)
		return true
	}
	defer tx.Rollback()
	pass := input.Password
	if path == "password" {
		pass = input.Current
	}
	var salt, stored string
	var iterations int
	e = tx.QueryRow("SELECT salt,digest,iterations FROM admin_credentials WHERE id=1").Scan(&salt, &stored, &iterations)
	key, err := derive(pass, salt, iterations)
	if e != nil || err != nil || subtle.ConstantTimeCompare([]byte(key), []byte(stored)) != 1 || path == "login" && input.Username != "admin" {
		http.Error(w, "Invalid administrator credentials", 401)
		return true
	}
	if path == "password" {
		if err = setPassword(tx, input.New); err != nil {
			http.Error(w, "Password must contain 12–1024 characters", 422)
			return true
		}
		if tx.Commit() != nil {
			http.Error(w, "Cannot save password", 503)
			return true
		}
		w.WriteHeader(204)
		return true
	}
	token, e := nonce()
	csrf, err := nonce()
	if e != nil || err != nil {
		http.Error(w, "Login unavailable", 500)
		return true
	}
	if _, e = tx.Exec("DELETE FROM admin_sessions WHERE expires<=?", time.Now().Unix()); e == nil {
		_, e = tx.Exec("INSERT INTO admin_sessions VALUES(?,?,?)", digest(token), csrf, time.Now().Add(12*time.Hour).Unix())
	}
	if e != nil || tx.Commit() != nil {
		http.Error(w, "Login unavailable", 503)
		return true
	}
	http.SetCookie(w, &http.Cookie{Name: cookieName, Value: token, Path: "/", HttpOnly: true, Secure: r.TLS != nil, MaxAge: 43200, SameSite: http.SameSiteStrictMode})
	server.JSON(w, 200, map[string]string{"username": "admin", "csrf_token": csrf})
	return true
}
func admit(db *sql.DB, ip string) int {
	tx, e := db.Begin()
	if e != nil {
		return 503
	}
	defer tx.Rollback()
	now := time.Now().Unix()
	if _, e = tx.Exec("DELETE FROM admin_login_attempts WHERE started<=?", now-60); e != nil {
		return 503
	}
	for key, limit := range map[string]int{"client:" + ip: 5, "global": 30} {
		res, e := tx.Exec(`INSERT INTO admin_login_attempts VALUES(?,?,1) ON CONFLICT(client) DO UPDATE SET attempts=attempts+1 WHERE attempts<?`, key, now, limit)
		if e != nil {
			return 503
		}
		n, _ := res.RowsAffected()
		if n != 1 {
			return 429
		}
	}
	if tx.Commit() != nil {
		return 503
	}
	return 0
}
