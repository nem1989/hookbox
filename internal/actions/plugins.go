package actions

import (
	"context"
	"encoding/json"
	"github.com/nem1989/hookbox/internal/config"
	"github.com/nem1989/hookbox/sdk"
)

func executePlugin(ctx context.Context, a config.Action, payload json.RawMessage, expose bool) (map[string]any, error) {
	if !a.Enabled || a.Provider == nil || !a.Provider.Enabled {
		reason := "plugin_disabled"
		if !a.Enabled {
			reason = "action_disabled"
		}
		return map[string]any{"type": "plugin", "plugin": a.Plugin, "status": "skipped", "reason": reason}, nil
	}

	if a.Definition == nil {
		return nil, &Error{Code: "plugin_unavailable", Message: "Plugin is not installed.", Status: 502}
	}
	response, e := a.Definition.Call(ctx, sdk.Request{Operation: "execute", Settings: a.Provider.Settings, Action: a.Settings, Payload: payload, BaseDir: a.Base, Active: true, Timeout: a.Timeout, MaxOutput: a.MaxOutput, Expose: expose})
	if e != nil {
		return nil, e
	}
	result := response.Result
	if result == nil {
		result = map[string]any{}
	}
	if expose {
		for k, v := range response.Output {
			result[k] = v
		}
	}
	result["type"] = "plugin"
	result["plugin"] = a.Plugin
	result["status"] = "ok"
	return result, nil
}
