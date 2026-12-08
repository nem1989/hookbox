package catalog

import (
	"database/sql"
	"github.com/nem1989/hookbox/internal/config"
	"os"
	"path/filepath"
	"testing"
)

func TestLegacySchemaAndConcurrentWriters(t *testing.T) {
	dir := t.TempDir()
	file := filepath.Join(dir, "catalog.db")
	db, e := sql.Open("sqlite", file)
	if e != nil {
		t.Fatal(e)
	}
	_, e = db.Exec("CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL); INSERT INTO metadata VALUES('schema_version','1'),('revision','7'),('initialized','1')")
	if e != nil {
		t.Fatal(e)
	}
	for _, table := range tables[:4] {
		if _, e = db.Exec("CREATE TABLE " + table + "(name TEXT PRIMARY KEY,data TEXT NOT NULL)"); e != nil {
			t.Fatal(e)
		}
	}
	if _, e = db.Exec(`INSERT INTO roles VALUES('operators','[]')`); e != nil {
		t.Fatal(e)
	}
	db.Close()
	seed := []byte("general: {}")
	if e := CheckExisting(dir, file, seed); e != nil {
		t.Fatal(e)
	}
	s, e := Open(file, seed)
	if e != nil {
		t.Fatal(e)
	}
	defer s.Close()
	cfg, rev, e := s.Check(seed, dir)
	if e != nil || rev != 7 {
		t.Fatal(rev, e)
	}
	if _, ok := cfg.Security.Roles["operators"]; !ok {
		t.Fatal("legacy role lost")
	}
	data, _, e := s.Read(seed)
	if e != nil {
		t.Fatal(e)
	}
	doc, e := config.Document(data, false)
	if e != nil {
		t.Fatal(e)
	}
	updated := make(chan error, 2)
	for range 2 {
		go func() { updated <- s.Save(doc, rev) }()
	}
	first, second := <-updated, <-updated
	if !((first == nil && second == Conflict) || (second == nil && first == Conflict)) {
		t.Fatal(first, second)
	}
	if _, e = s.DB.Exec("UPDATE metadata SET value='99' WHERE key='schema_version'"); e != nil {
		t.Fatal(e)
	}
	if e := CheckExisting(dir, file, seed); e == nil {
		t.Fatal("check accepted unknown schema")
	}
	if other, e := Open(file, seed); e == nil {
		other.Close()
		t.Fatal("opened unknown schema")
	}
	if _, e = os.Stat(file); e != nil {
		t.Fatal(e)
	}
}
