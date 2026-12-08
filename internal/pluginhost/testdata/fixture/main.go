package main

import (
	"strings"
	"time"

	"github.com/nem1989/hookbox/sdk"
)

func init() { sdk.Register(handle) }
func main() {}

func handle(request sdk.Request) sdk.Response {
	switch string(request.Action) {
	case `"trap"`:
		panic("private diagnostics")
	case `"limit"`:
		return sdk.Response{Result: map[string]any{"out": strings.Repeat("x", 400000)}}
	case `"cpu"`:
		for {
		}
	case `"sleep"`:
		time.Sleep(time.Hour)
	case `"structured"`:
		return sdk.Failure("no_item", "Missing item.", 404)
	case `"command"`:
		if e, ok := sdk.CallHost("run_command", sdk.CommandRequest{Command: []string{"missing-test-command"}}, nil).(*sdk.Error); ok {
			return sdk.Response{Error: e}
		}
	}
	return sdk.Response{}
}
