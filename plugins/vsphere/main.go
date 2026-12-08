package main

import (
	"context"
	"errors"

	"github.com/nem1989/hookbox/internal/builtinmodel"
	"github.com/nem1989/hookbox/sdk"
)

func init() { sdk.Register(handle) }

func main() {}

func handle(q sdk.Request) sdk.Response {
	a, err := builtinmodel.Prepare("vsphere", q.Settings, q.Action, q.Active)
	if err != nil {
		return sdk.Failure("plugin_configuration", err.Error(), 422)
	}
	switch q.Operation {
	case "validate_settings", "validate_action":
		return sdk.Response{}
	case "execute":
	default:
		return sdk.Failure("plugin_operation", "Unknown operation.", 422)
	}
	a.Timeout = q.Timeout
	a.MaxOutput = q.MaxOutput
	result, err := vsphere(context.Background(), a, q.Payload)
	if err != nil {
		var failure *sdk.Error
		if errors.As(err, &failure) {
			return sdk.Failure(failure.Code, failure.Message, failure.Status)
		}
		return sdk.Failure("vsphere_failed", "vCenter operation failed.", 502)
	}
	return sdk.Response{Result: result}
}
