package main

import (
	"context"
	"errors"
	"io"
)

func dispatch(o launchOptions, out io.Writer) error {
	if o.service || o.desktopLocal || o.status || o.op != "" || o.elevated != "" || o.readConfig || o.writeConfig {
		return errors.New("this operation requires Windows")
	}
	if o.file == "" {
		o.file = "config.yaml"
	}
	return consoleRun(func(ctx context.Context) error { return runServer(ctx, o, out, nil) })
}

func prepareCommandLine(launchOptions, bool) {}
func showStartupError(error)                 {}
