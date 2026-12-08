//go:build !wasip1

package sdk

import "errors"

func CallHost(string, any, any) error {
	return errors.New("Hookbox capabilities are available inside a WebAssembly plugin")
}
