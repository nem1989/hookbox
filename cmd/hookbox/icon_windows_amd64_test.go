package main

import (
	"bytes"
	"debug/pe"
	"encoding/binary"
	"os"
	"path/filepath"
	"testing"
)

func TestWindowsIconIsLinked(t *testing.T) {
	icon, err := os.ReadFile(filepath.Join("..", "..", "manager", "hookbox.ico"))
	if err != nil {
		t.Fatal(err)
	}
	executable, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	binaryFile, err := pe.Open(executable)
	if err != nil {
		t.Fatal(err)
	}
	defer binaryFile.Close()
	resources := binaryFile.Section(".rsrc")
	if resources == nil {
		t.Fatal("Windows icon resources were not linked")
	}
	linked, err := resources.Data()
	if err != nil {
		t.Fatal(err)
	}

	if len(icon) < 6 || binary.LittleEndian.Uint16(icon[2:4]) != 1 {
		t.Fatal("invalid Windows icon")
	}
	count := int(binary.LittleEndian.Uint16(icon[4:6]))
	if count < 2 || len(icon) < 6+16*count {
		t.Fatal("invalid Windows icon directory")
	}
	group := append([]byte(nil), icon[:6]...)
	for index := 0; index < count; index++ {
		entry := icon[6+16*index:][:16]
		size := int(binary.LittleEndian.Uint32(entry[8:12]))
		offset := int(binary.LittleEndian.Uint32(entry[12:16]))
		if size == 0 || offset > len(icon) || size > len(icon)-offset {
			t.Fatalf("invalid icon frame %d", index+1)
		}
		if !bytes.Contains(linked, icon[offset:offset+size]) {
			t.Fatalf("icon frame %d is missing from the executable", index+1)
		}
		group = append(group, entry[:12]...)
		group = binary.LittleEndian.AppendUint16(group, uint16(index+1))
	}
	if !bytes.Contains(linked, group) {
		t.Fatal("Windows icon group is not linked")
	}
}
