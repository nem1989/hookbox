package pluginhost

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"io"
	"net/http"
	"os"
	"time"

	"github.com/nem1989/hookbox/sdk"
)

var httpTimeout = &sdk.Error{Code: "action_timeout", Message: "Action exceeded its timeout.", Status: 504}
var httpNetwork = &sdk.Error{Code: "http_network", Message: "Could not connect to the HTTPS endpoint.", Status: 502}
var httpTLS = &sdk.Error{Code: "http_tls", Message: "Cannot load HTTPS CA certificate.", Status: 502}
var httpResponse = &sdk.Error{Code: "http_response", Message: "Invalid response from the HTTPS endpoint.", Status: 502}
var httpResponseLimit = &sdk.Error{Code: "http_response_limit", Message: "HTTPS response exceeded the byte limit.", Status: 502}

func (s *invocation) https(ctx context.Context, call sdk.HTTPRequest) (any, *sdk.Error) {
	timeout, maxBytes := call.TimeoutMS, call.MaxBytes
	if timeout < 0 || maxBytes < 0 {
		return nil, invalidInput
	}
	if timeout > 0 {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, time.Duration(min(timeout, int64(time.Hour/time.Millisecond)))*time.Millisecond)
		defer cancel()
	}
	if maxBytes == 0 {
		maxBytes = 1 << 20
	}
	maxBytes = min(maxBytes, 2<<20)

	req, err := http.NewRequestWithContext(ctx, call.Method, call.URL, nil)
	if err != nil || req.URL.Scheme != "https" || req.URL.Hostname() == "" || req.URL.User != nil {
		return nil, invalidInput
	}
	for k, v := range call.Headers {
		req.Header.Set(k, v)
	}
	req.Header.Set("Accept-Encoding", "identity")
	transport, ok := s.httpsTransport(call.CAFile)
	if !ok {
		return nil, httpTLS
	}
	client := &http.Client{Transport: transport, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	res, err := client.Do(req)
	if err != nil {
		if errors.Is(ctx.Err(), context.DeadlineExceeded) {
			return nil, httpTimeout
		}
		return nil, httpNetwork
	}
	defer res.Body.Close()
	b, err := io.ReadAll(io.LimitReader(res.Body, maxBytes+1))
	if err != nil {
		if errors.Is(ctx.Err(), context.DeadlineExceeded) {
			return nil, httpTimeout
		}
		return nil, httpResponse
	}
	if int64(len(b)) > maxBytes {
		return nil, httpResponseLimit
	}
	return sdk.HTTPResponse{Status: res.StatusCode, Headers: res.Header, Body: b}, nil
}

func (s *invocation) httpsTransport(ca string) (*http.Transport, bool) {
	if ca != "" {
		ca = s.resolvePath(ca)
	}
	if transport := s.transports[ca]; transport != nil {
		return transport, true
	}
	if len(s.transports) >= 8 {
		return nil, false
	}
	tlsConfig := &tls.Config{MinVersion: tls.VersionTLS12}
	if ca != "" {
		const maxCAFile = 4 << 20
		info, err := os.Stat(ca)
		if err != nil || !info.Mode().IsRegular() || info.Size() > maxCAFile {
			return nil, false
		}
		file, err := os.Open(ca)
		if err != nil {
			return nil, false
		}
		pem, err := io.ReadAll(io.LimitReader(file, maxCAFile+1))
		_ = file.Close()
		pool := x509.NewCertPool()
		if err != nil || len(pem) > maxCAFile || !pool.AppendCertsFromPEM(pem) {
			return nil, false
		}
		tlsConfig.RootCAs = pool
	}
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.Proxy = nil
	transport.DisableCompression = true
	transport.TLSClientConfig = tlsConfig
	transport.MaxResponseHeaderBytes = 64 << 10
	if s.transports == nil {
		s.transports = make(map[string]*http.Transport)
	}
	s.transports[ca] = transport
	return transport, true
}
