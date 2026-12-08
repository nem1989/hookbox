package actions

import (
	"context"
	"encoding/json"
	"github.com/nem1989/hookbox/internal/config"
	"github.com/nem1989/hookbox/internal/runner"
)

type Error = runner.Error
type CommandResult = runner.CommandResult

var contextError = runner.ContextError

func RunCommand(ctx context.Context, a config.Action, payload json.RawMessage) (CommandResult, error) {
	return runner.RunCommand(ctx, runner.Command{Command: a.Command, Cwd: a.Cwd, Env: a.Env, Stdin: a.Stdin, Timeout: a.Timeout, MaxOutput: a.MaxOutput, Encoding: a.Encoding}, payload)
}
