package sdk

import "encoding/json"

// CommandRequest asks Hookbox to run an argument vector without a shell.
// The action's deadline and output limit apply to the child process.
type CommandRequest struct {
	Command  []string          `json:"command"`
	Cwd      string            `json:"cwd,omitempty"`
	Env      map[string]string `json:"env,omitempty"`
	Stdin    bool              `json:"stdin,omitempty"`
	Payload  json.RawMessage   `json:"payload,omitempty"`
	Encoding string            `json:"encoding,omitempty"`
}

type CommandResult struct {
	ExitCode  int    `json:"exit_code"`
	Stdout    string `json:"stdout"`
	Stderr    string `json:"stderr"`
	Truncated bool   `json:"output_truncated"`
}

type HTTPRequest struct {
	Method    string            `json:"method"`
	URL       string            `json:"url"`
	Headers   map[string]string `json:"headers,omitempty"`
	CAFile    string            `json:"ca_file,omitempty"`
	TimeoutMS int64             `json:"timeout_ms,omitempty"`
	MaxBytes  int64             `json:"max_bytes,omitempty"`
}

type HTTPResponse struct {
	Status  int                 `json:"status"`
	Headers map[string][]string `json:"headers"`
	Body    []byte              `json:"body"`
}

type PathRequest struct {
	Path string `json:"path"`
}
type PathResponse struct {
	Path string `json:"path"`
}
type DiscoverRequest struct {
	Plugin string `json:"plugin"`
}
type DiscoverResponse struct {
	Versions []map[string]string `json:"versions"`
}
