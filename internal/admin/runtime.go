package admin

import (
	"errors"
	"github.com/nem1989/hookbox/internal/catalog"
	"github.com/nem1989/hookbox/internal/config"
	"os"
	"path/filepath"
	"strings"
	"sync"
)

type Runtime struct {
	mu                      sync.Mutex
	Store                   *catalog.Store
	cfg                     *config.Config
	activeGeneral           config.General
	rev                     int64
	seed                    []byte
	dir, hash, DatabaseFile string
}

func OpenRuntime(path string, b []byte, c *config.Config, hash string) (*Runtime, error) {
	rt := &Runtime{cfg: c, activeGeneral: c.General, dir: filepath.Dir(path), hash: strings.ToLower(hash), seed: b}
	databasePath := c.General.DatabasePath
	if databasePath == "" {
		candidate := filepath.Join(rt.dir, "data", "hookbox.sqlite3")
		if info, e := os.Stat(candidate); e == nil && info.Mode().IsRegular() {
			databasePath = candidate
		} else if e != nil && !os.IsNotExist(e) {
			return nil, e
		}
	}
	if p := databasePath; p != "" {
		if !filepath.IsAbs(p) {
			p = filepath.Join(rt.dir, p)
		}
		store, err := catalog.Open(p, b)
		if err != nil {
			return nil, err
		}
		rt.Store = store
		rt.DatabaseFile = p
		cfg, rev, err := store.Check(b, rt.dir)
		if err != nil {
			store.Close()
			return nil, err
		}
		cfg.General = rt.activeGeneral
		rt.cfg, rt.rev = cfg, rev
	}
	if !rt.distinct(rt.cfg) {
		rt.Close()
		return nil, errors.New("management and webhook tokens must be distinct")
	}
	return rt, nil
}
func (rt *Runtime) Close() {
	if rt.Store != nil {
		rt.Store.Close()
	}
}
func (rt *Runtime) distinct(c *config.Config) bool {
	for _, t := range c.Security.Tokens {
		if t.Hash == rt.hash {
			return false
		}
	}
	return true
}
func (rt *Runtime) Snapshot() *config.Config {
	rt.mu.Lock()
	defer rt.mu.Unlock()
	if rt.Store != nil {
		v, e := rt.Store.Revision()
		if e != nil {
			return nil
		}
		if v != rt.rev {
			c, rev, e := rt.Store.Check(rt.seed, rt.dir)
			if e != nil || !rt.distinct(c) {
				return nil
			}
			c.General = rt.activeGeneral
			rt.cfg, rt.rev = c, rev
		}
	}
	return rt.cfg
}
func (rt *Runtime) publish(cfg *config.Config, seed []byte, rev int64) {
	rt.mu.Lock()
	defer rt.mu.Unlock()
	cfg.General = rt.activeGeneral
	rt.cfg = cfg
	rt.seed = seed
	rt.rev = rev
}
