package main

import (
	"archive/zip"
	"os"
	"path/filepath"
	"testing"
)

func TestReleaseArchive(t *testing.T) {
	for _, tc := range []struct {
		entries []string
		ok      bool
	}{{[]string{"release/" + serverFile}, true}, {[]string{"../" + serverFile}, false}, {[]string{serverFile, "release/" + serverFile}, false}, {[]string{serverFile, "config.yaml"}, false}, {[]string{"notes.txt"}, false}} {
		dir := t.TempDir()
		zipPath := filepath.Join(dir, "release.zip")
		file, e := os.Create(zipPath)
		if e != nil {
			t.Fatal(e)
		}
		w := zip.NewWriter(file)
		for _, s := range tc.entries {
			row, e := w.Create(s)
			if e != nil {
				t.Fatal(e)
			}
			row.Write([]byte("package"))
		}
		w.Close()
		file.Close()
		out := filepath.Join(dir, "next")
		err := unpack(zipPath, out)
		if (err == nil) != tc.ok {
			t.Fatalf("%v: %v", tc.entries, err)
		}
		if tc.ok {
			b, _ := os.ReadFile(out)
			if string(b) != "package" {
				t.Fatal("wrong binary")
			}
		}
	}
}
