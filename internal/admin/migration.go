package admin

import (
	"bytes"
	"errors"
	"github.com/nem1989/hookbox/internal/catalog"
	"github.com/nem1989/hookbox/internal/config"
	"os"
)

func (rt *Runtime) InitializeAdmin() error { return rt.ensurePassword() }

// Retire an explicitly selected legacy catalog only after storage is initialized.
func (rt *Runtime) Retire(path string, original []byte) error {
	d, e := config.Document(original, false)
	if e != nil {
		return e
	}
	if d["webhook"] == nil && d["security"] == nil && d["plugins"] == nil {
		return nil
	}
	general := catalog.Obj(d["general"])
	if general == nil {
		general = map[string]any{}
	}
	if general["database_path"] == nil {
		general["database_path"] = "data/hookbox.sqlite3"
	}
	serverOnly, e := catalog.ToYAML(map[string]any{"general": general})
	if e != nil {
		return e
	}
	backup := path + ".pre-sqlite.yaml"
	b, mode, e := readLimited(path)
	if e != nil || !bytes.Equal(original, b) {
		return errors.New("configuration changed during migration")
	}
	f, e := os.OpenFile(backup, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if os.IsExist(e) {
		i, err := os.Lstat(backup)
		if err != nil || !i.Mode().IsRegular() {
			return errors.New("conflicting migration backup")
		}
		saved, _, err := readLimited(backup)
		if err != nil || !bytes.Equal(saved, original) {
			return errors.New("conflicting migration backup")
		}
	} else if e != nil {
		return e
	} else {
		_, e = f.Write(original)
		if e == nil {
			e = f.Sync()
		}
		ce := f.Close()
		if e != nil {
			return e
		}
		if ce != nil {
			return ce
		}
	}
	b, _, e = readLimited(path)
	if e != nil || !bytes.Equal(original, b) {
		return errors.New("configuration changed during migration")
	}
	return replaceConfig(path, serverOnly, mode)
}
