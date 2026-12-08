package main

import (
	"github.com/nem1989/hookbox/internal/scriptplugin"
	"github.com/nem1989/hookbox/sdk"
)

func init() {
	sdk.Register(func(q sdk.Request) sdk.Response { return scriptplugin.Handle("powershell", q) })
}

func main() {}
