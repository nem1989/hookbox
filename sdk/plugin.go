// Package sdk defines the JSON contract of Hookbox WebAssembly libraries.
package sdk

import "encoding/json"

const Version = 2

type Request struct {
	API       int             `json:"api_version"`
	Operation string          `json:"operation"`
	Settings  json.RawMessage `json:"settings"`
	Action    json.RawMessage `json:"action,omitempty"`
	Payload   json.RawMessage `json:"payload,omitempty"`
	BaseDir   string          `json:"base_dir"`
	Active    bool            `json:"active"`
	Timeout   float64         `json:"timeout_seconds"`
	MaxOutput int64           `json:"max_output_bytes"`
	Expose    bool            `json:"expose_output"`
}
type Error struct {
	Code    string `json:"code"`
	Message string `json:"message"`
	Status  int    `json:"status"`
}

func (e *Error) Error() string { return e.Message }

type Response struct {
	API    int            `json:"api_version"`
	Result map[string]any `json:"result,omitempty"`
	Output map[string]any `json:"output,omitempty"`
	Error  *Error         `json:"error,omitempty"`
}

func Failure(code, message string, status int) Response {
	return Response{Error: &Error{code, message, status}}
}

var handler func(Request) Response

// Register installs the plugin handler during reactor initialization.
func Register(handle func(Request) Response) { handler = handle }
