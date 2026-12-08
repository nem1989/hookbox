package main

import (
	"context"
	"encoding/json"
	"errors"
	"testing"

	config "github.com/nem1989/hookbox/internal/builtinmodel"
	"github.com/nem1989/hookbox/sdk"
)

func TestPayloadAndUpstreamValidation(t *testing.T) {
	ptr := "/0"
	d := config.PluginAction{Source: "payload", Pointer: &ptr}
	for _, b := range []string{`[]`, `[null]`, `[1]`, `[""]`} {
		if _, e := vmName(d, json.RawMessage(b)); e == nil {
			t.Fatal(b)
		}
	}
	if uniqueJSON([]byte(`{"vm":"first","vm":"second"}`)) {
		t.Fatal("ambiguous response accepted")
	}
}

func TestHostHTTPSReceivesSessionAndTimeout(t *testing.T) {
	const root = "https://vcenter.example"
	client := vcClient{
		center: config.Center{URL: root, Username: "user", Password: "password", CA: "certs/test.pem"},
		limit:  4096,
	}
	var requests []sdk.HTTPRequest
	client.callHost = func(operation string, input, output any) error {
		req := input.(sdk.HTTPRequest)
		if operation != "http" || req.CAFile != "certs/test.pem" || req.MaxBytes != 4096 || req.TimeoutMS <= 0 ||
			req.Headers["Accept"] != "application/json" || req.Headers["Accept-Encoding"] != "identity" {
			t.Fatalf("unexpected host request: %s %+v", operation, req)
		}
		requests = append(requests, req)
		resp := output.(*sdk.HTTPResponse)
		switch len(requests) {
		case 1:
			if req.Method != "POST" || req.URL != root+"/api/session" || req.Headers["Authorization"] != "Basic dXNlcjpwYXNzd29yZA==" {
				t.Fatal("login did not use basic authentication")
			}
			resp.Status, resp.Body = 201, []byte(`"session"`)
		case 2:
			if req.Method != "GET" || req.URL != root+"/api/appliance/system/version" ||
				req.Headers["vmware-api-session-id"] != "session" || req.Headers["Authorization"] != "" {
				t.Fatal("incorrect session credentials")
			}
			return &sdk.Error{Code: "action_timeout", Status: 504}
		case 3:
			if req.Method != "DELETE" || req.URL != root+"/api/session" || req.Headers["vmware-api-session-id"] != "session" ||
				req.Headers["Authorization"] != "" || req.TimeoutMS <= requests[1].TimeoutMS {
				t.Fatal("session cleanup did not keep its reserved deadline")
			}
			resp.Status = 204
		default:
			t.Fatal("unexpected extra request")
		}
		return nil
	}
	if _, err := client.operate(context.Background(), config.Action{Timeout: 4}, "test VM"); !errors.Is(err, timedOut) {
		t.Fatalf("got %v, want the action timeout", err)
	}
	if len(requests) != 3 {
		t.Fatalf("got %d requests, want login, version and logout", len(requests))
	}
}

func TestRejectUnexpectedHostHTTPResponse(t *testing.T) {
	for _, tt := range []struct {
		name     string
		response sdk.HTTPResponse
		hostErr  error
		code     string
	}{
		{"wrong encoding", sdk.HTTPResponse{Status: 200, Headers: map[string][]string{"content-encoding": {"gzip"}}}, nil, "vsphere_response"},
		{"response limit", sdk.HTTPResponse{Status: 200, Body: []byte(`"abcdef"`)}, nil, "vsphere_response_limit"},
		{"host limit", sdk.HTTPResponse{}, &sdk.Error{Code: "http_response_limit"}, "vsphere_response_limit"},
		{"host CA file", sdk.HTTPResponse{}, &sdk.Error{Code: "http_tls"}, "vsphere_tls"},
		{"unauthorized", sdk.HTTPResponse{Status: 401}, nil, "vsphere_authentication"},
	} {
		t.Run(tt.name, func(t *testing.T) {
			client := vcClient{limit: 4, callHost: func(_ string, _, output any) error {
				*output.(*sdk.HTTPResponse) = tt.response
				return tt.hostErr
			}}
			err := client.request(context.Background(), "GET", "/api/appliance/system/version", nil, 200)
			var failure *sdk.Error
			if !errors.As(err, &failure) || failure.Code != tt.code {
				t.Fatalf("got %v, want %s", err, tt.code)
			}
		})
	}
}
