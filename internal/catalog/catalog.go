// Package catalog reads the same transactional v2 catalog as the Python release.
package catalog

import (
	"bytes"
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/nem1989/hookbox/internal/config"
	"gopkg.in/yaml.v3"
	_ "modernc.org/sqlite"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

type Store struct{ DB *sql.DB }

func sqliteName(p string) string {
	return strings.NewReplacer("%", "%25", "?", "%3F", "#", "%23").Replace(filepath.ToSlash(p))
}

// CheckExisting validates a deployed catalog without initializing or upgrading it.
func CheckExisting(dir, path string, seed []byte) error {
	if path == "" {
		path = "data/hookbox.sqlite3"
	}
	if !filepath.IsAbs(path) {
		path = filepath.Join(dir, path)
	}
	if _, e := os.Stat(path); os.IsNotExist(e) {
		return nil
	} else if e != nil {
		return e
	}
	db, e := sql.Open("sqlite", "file:"+sqliteName(path)+"?mode=ro&_pragma=busy_timeout(5000)")
	if e != nil {
		return e
	}
	defer db.Close()
	s := Store{db}
	_, _, e = s.Check(seed, dir)
	return e
}

var Conflict = errors.New("catalog revision changed")
var tables = []string{"webhooks", "roles", "users", "tokens", "plugins"}

func Obj(v any) map[string]any { m, _ := v.(map[string]any); return m }
func entries(doc map[string]any, t string) map[string]any {
	switch t {
	case "webhooks":
		return Obj(doc["webhook"])
	case "plugins":
		return Obj(doc[t])
	default:
		return Obj(Obj(doc["security"])[t])
	}
}
func Open(path string, seed []byte) (*Store, error) {
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		return nil, err
	}
	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	f.Close()
	// URI-encode the filename so path characters cannot become driver options.
	abs, err := filepath.Abs(path)
	if err != nil {
		return nil, err
	}
	name := sqliteName(abs)
	db, err := sql.Open("sqlite", "file:"+name+"?_pragma=busy_timeout(5000)&_txlock=immediate")
	if err != nil {
		return nil, err
	}
	s := &Store{db}
	if err = s.init(seed); err != nil {
		db.Close()
		return nil, err
	}
	return s, nil
}
func (s *Store) init(seed []byte) error {
	tx, err := s.DB.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	rows, err := tx.Query("SELECT name FROM sqlite_master WHERE type='table'")
	if err != nil {
		return err
	}
	names := map[string]bool{}
	for rows.Next() {
		var n string
		if err := rows.Scan(&n); err != nil {
			rows.Close()
			return err
		}
		names[n] = true
	}
	err = rows.Err()
	rows.Close()
	if err != nil {
		return err
	}
	create := func(t string) error {
		_, e := tx.Exec("CREATE TABLE " + t + " (name TEXT PRIMARY KEY, data TEXT NOT NULL)")
		return e
	}
	if len(names) == 0 {
		if _, err = tx.Exec("CREATE TABLE metadata (key TEXT PRIMARY KEY,value TEXT NOT NULL)"); err != nil {
			return err
		}
		for _, t := range tables {
			if err = create(t); err != nil {
				return err
			}
		}
		if _, err = tx.Exec("INSERT INTO metadata VALUES ('schema_version','2'),('revision','0'),('initialized','0')"); err != nil {
			return err
		}
	} else {
		if !names["metadata"] {
			return errors.New("existing database is not a Hookbox catalog")
		}
		var version string
		if tx.QueryRow("SELECT value FROM metadata WHERE key='schema_version'").Scan(&version) != nil || version != "1" && version != "2" {
			return errors.New("unsupported catalog schema")
		}
		for _, t := range tables[:4] {
			if !names[t] {
				return errors.New("incomplete catalog")
			}
		}
		if version == "1" {
			if names["plugins"] {
				return errors.New("inconsistent catalog schema")
			}
			if err = create("plugins"); err != nil {
				return err
			}
			if _, err = tx.Exec("UPDATE metadata SET value='2' WHERE key='schema_version'"); err != nil {
				return err
			}
		} else if !names["plugins"] {
			return errors.New("incomplete catalog")
		}
	}
	var init string
	var rev int64
	if tx.QueryRow("SELECT value FROM metadata WHERE key='initialized'").Scan(&init) != nil || tx.QueryRow("SELECT value FROM metadata WHERE key='revision'").Scan(&rev) != nil || rev < 0 || init != "0" && init != "1" {
		return errors.New("invalid catalog metadata")
	}
	if init == "0" {
		doc, e := config.Document(seed, false)
		if e != nil {
			return e
		}
		if err = write(tx, doc); err != nil {
			return err
		}
		if _, err = tx.Exec("UPDATE metadata SET value='1' WHERE key IN ('initialized','revision')"); err != nil {
			return err
		}
	}
	return tx.Commit()
}
func write(tx *sql.Tx, doc map[string]any) error {
	for _, t := range tables {
		if _, err := tx.Exec("DELETE FROM " + t); err != nil {
			return err
		}
		for name, v := range entries(doc, t) {
			b, err := json.Marshal(v)
			if err != nil {
				return err
			}
			if _, err = tx.Exec("INSERT INTO "+t+" (name,data) VALUES (?,?)", name, string(b)); err != nil {
				return err
			}
		}
	}
	return nil
}
func (s *Store) Read(seed []byte) ([]byte, int64, error) {
	doc, err := config.Document(seed, false)
	if err != nil {
		return nil, 0, err
	}
	security := map[string]any{}
	doc["security"] = security
	tx, err := s.DB.BeginTx(context.Background(), &sql.TxOptions{ReadOnly: true})
	if err != nil {
		return nil, 0, err
	}
	defer tx.Rollback()
	var rev int64
	if err = tx.QueryRow("SELECT value FROM metadata WHERE key='revision'").Scan(&rev); err != nil {
		return nil, 0, err
	}
	var version, initialized string
	if tx.QueryRow("SELECT value FROM metadata WHERE key='schema_version'").Scan(&version) != nil || (version != "1" && version != "2") || tx.QueryRow("SELECT value FROM metadata WHERE key='initialized'").Scan(&initialized) != nil || initialized != "1" || rev < 0 {
		return nil, 0, errors.New("invalid catalog metadata")
	}
	readTables := tables
	if version == "1" {
		readTables = tables[:4]
		doc["plugins"] = map[string]any{}
	}
	for _, t := range readTables {
		m := map[string]any{}
		rows, e := tx.Query("SELECT name, data FROM " + t)
		if e != nil {
			return nil, 0, e
		}
		for rows.Next() {
			var name string
			var b []byte
			if e = rows.Scan(&name, &b); e != nil {
				rows.Close()
				return nil, 0, e
			}
			var v any
			d := json.NewDecoder(bytes.NewReader(b))
			d.UseNumber()
			if !json.Valid(b) || d.Decode(&v) != nil {
				rows.Close()
				return nil, 0, errors.New("invalid stored catalog row")
			}
			m[name] = v
		}
		e = rows.Err()
		rows.Close()
		if e != nil {
			return nil, 0, e
		}
		switch t {
		case "webhooks":
			doc["webhook"] = m
		case "plugins":
			doc[t] = m
		default:
			security[t] = m
		}
	}
	// json.Number must retain its numeric type, including nested action bodies.
	b, err := ToYAML(doc)
	return b, rev, err
}
func ToYAML(doc map[string]any) ([]byte, error) {
	b, e := json.Marshal(doc)
	if e != nil {
		return nil, e
	}
	var n yaml.Node
	if e = yaml.Unmarshal(b, &n); e != nil {
		return nil, e
	}
	var block func(*yaml.Node)
	block = func(v *yaml.Node) {
		if v.Kind == yaml.MappingNode || v.Kind == yaml.SequenceNode {
			v.Style = 0
		}
		for _, child := range v.Content {
			block(child)
		}
	}
	block(&n)
	return yaml.Marshal(&n)
}
func (s *Store) Save(doc map[string]any, rev int64) error {
	tx, err := s.DB.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	res, err := tx.Exec("UPDATE metadata SET value=? WHERE key='revision' AND value=?", strconv.FormatInt(rev+1, 10), strconv.FormatInt(rev, 10))
	if err != nil {
		return err
	}
	n, err := res.RowsAffected()
	if err != nil {
		return err
	}
	if n != 1 {
		return Conflict
	}
	if err = write(tx, doc); err != nil {
		return err
	}
	return tx.Commit()
}
func (s *Store) Revision() (int64, error) {
	var rev int64
	err := s.DB.QueryRow("SELECT value FROM metadata WHERE key='revision'").Scan(&rev)
	return rev, err
}
func (s *Store) Close() error { return s.DB.Close() }
func (s *Store) Check(data []byte, dir string) (*config.Config, int64, error) {
	b, rev, e := s.Read(data)
	if e != nil {
		return nil, 0, e
	}
	cfg, e := config.Load(b, dir)
	if e != nil {
		return nil, 0, fmt.Errorf("catalog validation: %w", e)
	}
	return cfg, rev, nil
}
