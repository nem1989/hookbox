package sdk

import (
	"encoding/json"
	"errors"
	"runtime"
	"unsafe"
)

const transferLimit = 32 << 20

var requestBuffer, responseBuffer []byte

func address(buffer []byte) uint32 {
	return uint32(uintptr(unsafe.Pointer(unsafe.SliceData(buffer))))
}

//go:wasmexport hookbox_alloc
func allocate(size uint32) uint32 {
	if size == 0 || size > transferLimit {
		return 0
	}
	requestBuffer = make([]byte, size)
	return address(requestBuffer)
}

//go:wasmexport hookbox_call
func call(ptr, size uint32) uint64 {
	response := Failure("plugin_protocol", "Invalid plugin request.", 422)
	var request Request
	if size != 0 && size <= uint32(len(requestBuffer)) && ptr == address(requestBuffer) &&
		json.Unmarshal(requestBuffer[:size], &request) == nil && request.API == Version && handler != nil {
		response = handler(request)
	}
	requestBuffer = nil
	response.API = Version
	var err error
	responseBuffer, err = json.Marshal(response)
	if err != nil || len(responseBuffer) > transferLimit {
		return 0
	}
	return uint64(address(responseBuffer))<<32 | uint64(len(responseBuffer))
}

//go:wasmimport hookbox host_call
func hostCall(ptr, size uint32) uint32

//go:wasmimport hookbox host_read
func hostRead(ptr, size uint32) uint32

// CallHost uses a declared Hookbox capability during a plugin invocation.
func CallHost(operation string, input, output any) error {
	b, err := json.Marshal(struct {
		Operation string `json:"operation"`
		Input     any    `json:"input"`
	}{operation, input})
	if err != nil || len(b) > transferLimit {
		return errors.New("invalid request to Hookbox")
	}
	size := hostCall(address(b), uint32(len(b)))
	runtime.KeepAlive(b)
	if size == 0 || size > transferLimit {
		return errors.New("invalid reply from Hookbox")
	}
	reply := make([]byte, size)
	n := hostRead(address(reply), size)
	if n != size {
		return errors.New("incomplete reply from Hookbox")
	}
	var result struct {
		Result json.RawMessage `json:"result"`
		Error  *Error          `json:"error"`
	}
	if err := json.Unmarshal(reply, &result); err != nil {
		return err
	}
	if result.Error != nil {
		return result.Error
	}
	if output != nil {
		return json.Unmarshal(result.Result, output)
	}
	return nil
}
