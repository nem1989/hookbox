package pluginhost

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
	"sync"

	"github.com/tetratelabs/wazero"
	"github.com/tetratelabs/wazero/api"
	"github.com/tetratelabs/wazero/imports/wasi_snapshot_preview1"
)

const maxModuleBytes = 32 << 20
const maxTransfer = 32 << 20

var engine = sync.OnceValues(func() (wazero.Runtime, error) {
	ctx := context.Background()
	rt := wazero.NewRuntimeWithConfig(ctx, wazero.NewRuntimeConfig().
		WithMemoryLimitPages(2048).WithCloseOnContextDone(true))
	if _, err := wasi_snapshot_preview1.Instantiate(ctx, rt); err != nil {
		_ = rt.Close(ctx)
		return nil, err
	}
	_, err := rt.NewHostModuleBuilder("hookbox").
		NewFunctionBuilder().WithFunc(hostCall).Export("host_call").
		NewFunctionBuilder().WithFunc(hostRead).Export("host_read").
		Instantiate(ctx)
	if err != nil {
		_ = rt.Close(ctx)
		return nil, err
	}
	return rt, nil
})

var compiled = struct {
	sync.Mutex
	modules map[[sha256.Size]byte]wazero.CompiledModule
}{modules: make(map[[sha256.Size]byte]wazero.CompiledModule)}

func compileModule(file string) (wazero.CompiledModule, error) {
	f, err := os.Open(file)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	data, err := io.ReadAll(io.LimitReader(f, maxModuleBytes+1))
	if err != nil {
		return nil, err
	}
	return compileWASM(data)
}

func compileWASM(data []byte) (wazero.CompiledModule, error) {
	if len(data) > maxModuleBytes {
		return nil, errors.New("plugin exceeds WebAssembly file size limit")
	}
	sum := sha256.Sum256(data)
	compiled.Lock()
	defer compiled.Unlock()
	if module := compiled.modules[sum]; module != nil {
		return module, nil
	}
	rt, err := engine()
	if err != nil {
		return nil, err
	}
	ctx := context.Background()
	module, err := rt.CompileModule(ctx, data)
	if err != nil {
		return nil, fmt.Errorf("invalid WebAssembly module: %w", err)
	}
	exports := module.ExportedFunctions()
	signature := func(name string, params, result []api.ValueType) bool {
		fn := exports[name]
		return fn != nil && slices.Equal(fn.ParamTypes(), params) && slices.Equal(fn.ResultTypes(), result)
	}
	i32, i64 := api.ValueTypeI32, api.ValueTypeI64
	if module.ExportedMemories()["memory"] == nil || exports["_start"] != nil ||
		!signature("hookbox_alloc", []api.ValueType{i32}, []api.ValueType{i32}) ||
		!signature("hookbox_call", []api.ValueType{i32, i32}, []api.ValueType{i64}) ||
		exports["_initialize"] != nil && !signature("_initialize", nil, nil) {
		_ = module.Close(ctx)
		return nil, errors.New("expected a Hookbox library exporting memory, hookbox_alloc and hookbox_call")
	}
	for _, fn := range module.ImportedFunctions() {
		namespace, name, _ := fn.Import()
		if namespace != wasi_snapshot_preview1.ModuleName && !(namespace == "hookbox" && (name == "host_call" || name == "host_read")) {
			_ = module.Close(ctx)
			return nil, fmt.Errorf("unsupported WebAssembly import %s.%s", namespace, name)
		}
	}
	compiled.modules[sum] = module
	return module, nil
}

var guestConfig = wazero.NewModuleConfig().WithName("").WithStartFunctions().
	WithSysWalltime().WithSysNanotime().WithRandSource(rand.Reader)
