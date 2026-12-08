//go:build wasip1 && wasm

// The greeting example is a standalone WASM plugin using only JSON.
package main

import (
	"encoding/json"

	"github.com/nem1989/hookbox/sdk"
)

func init() {
	sdk.Register(greet)
}

func main() {}

func greet(req sdk.Request) sdk.Response {
	if req.Operation != "execute" {
		return sdk.Failure("unsupported", "Unsupported operation.", 422)
	}

	settings := struct {
		Prefix string `json:"prefix"`
	}{Prefix: "Привет"}
	action := struct {
		Name string `json:"name"`
	}{Name: "мир"}
	if err := json.Unmarshal(req.Settings, &settings); err != nil {
		return sdk.Failure("invalid_settings", "Expected greeting settings.", 422)
	}
	if len(req.Action) != 0 {
		if err := json.Unmarshal(req.Action, &action); err != nil {
			return sdk.Failure("invalid_action", "Expected a name.", 422)
		}
	}
	return sdk.Response{Result: map[string]any{"greeting": settings.Prefix + ", " + action.Name + "!"}}
}
