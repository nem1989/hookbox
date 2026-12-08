package main

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	config "github.com/nem1989/hookbox/internal/builtinmodel"
	"github.com/nem1989/hookbox/sdk"
)

type Error = sdk.Error

var apiVersion = regexp.MustCompile(`^8\.[0-9]+(?:\.[0-9]+)*$`)
var vmIdentifier = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$`)
var arrayIndex = regexp.MustCompile(`^(0|[1-9][0-9]*)$`)
var malformed = &Error{Code: "vsphere_response", Message: "Invalid response from vCenter.", Status: 502}
var timedOut = &Error{Code: "action_timeout", Message: "Action exceeded its timeout.", Status: 504}

type vcClient struct {
	callHost func(operation string, input, output any) error
	center   config.Center
	token    string
	limit    int64
}

func (v *vcClient) request(ctx context.Context, method, path string, out any, status ...int) error {
	if ctx.Err() != nil {
		return contextError(ctx)
	}
	req := sdk.HTTPRequest{
		Method: method, URL: v.center.URL + path, CAFile: v.center.CA, MaxBytes: v.limit,
		Headers: map[string]string{"Accept": "application/json", "Accept-Encoding": "identity"},
	}
	if deadline, ok := ctx.Deadline(); ok {
		remaining := time.Until(deadline)
		if remaining <= 0 {
			return timedOut
		}
		req.TimeoutMS = (remaining + time.Millisecond - 1).Milliseconds()
	}
	if method == "POST" && path == "/api/session" {
		credentials := v.center.Username + ":" + v.center.Password
		req.Headers["Authorization"] = "Basic " + base64.StdEncoding.EncodeToString([]byte(credentials))
	} else {
		req.Headers["vmware-api-session-id"] = v.token
	}
	var resp sdk.HTTPResponse
	if err := v.callHost("http", req, &resp); err != nil {
		if ctx.Err() != nil {
			return contextError(ctx)
		}
		return translateHTTPError(err)
	}
	for header, values := range resp.Headers {
		if !strings.EqualFold(header, "Content-Encoding") {
			continue
		}
		for _, encoding := range values {
			if encoding != "" && !strings.EqualFold(encoding, "identity") {
				return malformed
			}
		}
	}
	b := resp.Body
	if int64(len(b)) > v.limit {
		return responseLimitError()
	}
	for _, s := range status {
		if resp.Status == s {
			if out != nil && (len(b) == 0 || !utf8.Valid(b) || !uniqueJSON(b) || json.Unmarshal(b, out) != nil) {
				return malformed
			}
			return nil
		}
	}
	if method == "POST" && strings.HasPrefix(path, "/api/vcenter/vm/") && resp.Status == 400 {
		var e struct {
			Type string `json:"error_type"`
		}
		if uniqueJSON(b) && json.Unmarshal(b, &e) == nil && e.Type == "ALREADY_IN_DESIRED_STATE" {
			return alreadyDesired
		}
	}
	switch resp.Status {
	case 401:
		return &Error{Code: "vsphere_authentication", Message: "vCenter authentication failed.", Status: 502}
	case 403:
		return &Error{Code: "vsphere_permission", Message: "The vCenter account lacks the required permission.", Status: 502}
	}
	return &Error{Code: "vsphere_http", Message: "vCenter returned an unsuccessful response.", Status: 502}
}

func contextError(ctx context.Context) error {
	if errors.Is(ctx.Err(), context.DeadlineExceeded) {
		return timedOut
	}
	return ctx.Err()
}

func responseLimitError() *Error {
	return &Error{Code: "vsphere_response_limit", Message: "vCenter response exceeded the byte limit.", Status: 502}
}

func translateHTTPError(err error) error {
	var failure *sdk.Error
	if errors.As(err, &failure) {
		switch failure.Code {
		case "action_timeout":
			return timedOut
		case "http_response_limit":
			return responseLimitError()
		case "http_tls":
			return &Error{Code: "vsphere_tls", Message: "Cannot load vCenter CA certificate.", Status: 502}
		case "http_response":
			return malformed
		}
	}
	return &Error{Code: "vsphere_network", Message: "Could not connect to vCenter.", Status: 502}
}

var alreadyDesired = errors.New("already in desired state")

// An ambiguous key in an upstream power response must not select a machine.
func uniqueJSON(b []byte) bool {
	dec := json.NewDecoder(bytes.NewReader(b))
	dec.UseNumber()
	var walk func(int) bool
	walk = func(depth int) bool {
		if depth > 128 {
			return false
		}
		t, err := dec.Token()
		if err != nil {
			return false
		}
		switch t {
		case json.Delim('{'):
			keys := map[string]bool{}
			for dec.More() {
				k, e := dec.Token()
				s, ok := k.(string)
				if e != nil || !ok || keys[s] || !walk(depth+1) {
					return false
				}
				keys[s] = true
			}
			_, err = dec.Token()
		case json.Delim('['):
			for dec.More() {
				if !walk(depth + 1) {
					return false
				}
			}
			_, err = dec.Token()
		}
		return err == nil
	}
	if !walk(0) {
		return false
	}
	_, err := dec.Token()
	return err == io.EOF
}
func vmName(d config.PluginAction, payload json.RawMessage) (string, error) {
	if d.Source == "manual" && d.Name != nil {
		return *d.Name, nil
	}
	var v any
	dec := json.NewDecoder(bytes.NewReader(payload))
	dec.UseNumber()
	if d.Pointer != nil && dec.Decode(&v) == nil {
		for _, part := range strings.Split(*d.Pointer, "/")[1:] {
			k := strings.ReplaceAll(strings.ReplaceAll(part, "~1", "/"), "~0", "~")
			switch a := v.(type) {
			case map[string]any:
				v = a[k]
			case []any:
				n, e := strconv.Atoi(k)
				if e == nil && arrayIndex.MatchString(k) && n < len(a) {
					v = a[n]
				} else {
					v = nil
				}
			default:
				v = nil
			}
		}
		if s, ok := v.(string); ok && config.VMName(s) {
			return s, nil
		}
	}
	return "", &Error{Code: "vsphere_payload", Message: "No valid VM name at the configured JSON pointer.", Status: 422}
}
func vsphere(parent context.Context, a config.Action, payload json.RawMessage) (map[string]any, error) {
	name, err := vmName(a.Detail, payload)
	if err != nil {
		return nil, err
	}
	var center config.Center
	for _, c := range a.Provider.Centers {
		if c.ID == a.Detail.Center {
			center = c
			break
		}
	}
	v := vcClient{callHost: sdk.CallHost, center: center, limit: min(a.MaxOutput, 1<<20)}
	return v.operate(parent, a, name)
}
func (v *vcClient) operate(parent context.Context, a config.Action, name string) (map[string]any, error) {
	timeout := time.Duration(a.Timeout * float64(time.Second))
	full, finish := context.WithTimeout(parent, timeout)
	defer finish()
	ctx, cancel := context.WithTimeout(full, timeout-min(timeout/2, time.Second))
	defer cancel()
	var token string
	if err := v.request(ctx, "POST", "/api/session", &token, 200, 201); err != nil {
		return nil, err
	}
	if len(token) < 1 || len(token) > 4096 || strings.IndexFunc(token, func(r rune) bool { return r < 33 || r > 126 }) >= 0 {
		return nil, malformed
	}
	v.token = token
	defer v.request(full, "DELETE", "/api/session", nil, 204)
	var ver struct{ Version string }
	if err := v.request(ctx, "GET", "/api/appliance/system/version", &ver, 200); err != nil {
		return nil, err
	}
	if !apiVersion.MatchString(ver.Version) {
		return nil, &Error{Code: "vsphere_version", Message: "Only vCenter 8 is supported.", Status: 502}
	}
	var vms []map[string]any
	if err := v.request(ctx, "GET", "/api/vcenter/vm?names="+url.QueryEscape(name), &vms, 200); err != nil {
		return nil, err
	}
	if vms == nil {
		return nil, malformed
	}
	var matches []map[string]any
	for _, vm := range vms {
		if vm == nil {
			return nil, malformed
		}
		if vm["name"] == name {
			matches = append(matches, vm)
		}
	}
	if len(matches) == 0 {
		return nil, &Error{Code: "vsphere_vm_not_found", Message: "Virtual machine not found.", Status: 404}
	}
	if len(matches) > 1 {
		return nil, &Error{Code: "vsphere_vm_ambiguous", Message: "Multiple virtual machines have that name.", Status: 409}
	}
	id, ok := matches[0]["vm"].(string)
	if !ok || !vmIdentifier.MatchString(id) {
		return nil, malformed
	}
	path := "/api/vcenter/vm/" + url.PathEscape(id) + "/power"
	desired, operation := "POWERED_ON", "start"
	if a.Detail.Operation == "power_off" {
		desired, operation = "POWERED_OFF", "stop"
	}
	attempted, changed := false, false
	for {
		var power struct{ State string }
		if err := v.request(ctx, "GET", path, &power, 200); err != nil {
			return nil, err
		}
		switch power.State {
		case "POWERED_ON", "POWERED_OFF", "SUSPENDED":
		default:
			return nil, malformed
		}
		if power.State == desired {
			return map[string]any{"type": "plugin", "plugin": "vsphere", "operation": a.Detail.Operation, "changed": changed, "power_state": desired}, nil
		}
		if !attempted {
			err := v.request(ctx, "POST", path+"?action="+operation, nil, 204)
			if err != nil && err != alreadyDesired {
				return nil, err
			}
			attempted = true
			changed = err == nil
			continue
		}
		select {
		case <-ctx.Done():
			return nil, contextError(ctx)
		case <-time.After(200 * time.Millisecond):
		}
	}
}
