package main

import (
	"errors"
	"golang.org/x/sys/windows/svc"
	"golang.org/x/sys/windows/svc/mgr"
	"time"
)

func withService(name string, fn func(*mgr.Service) error) error {
	m, e := mgr.Connect()
	if e != nil {
		return e
	}
	defer m.Disconnect()
	s, e := m.OpenService(name)
	if e != nil {
		return e
	}
	defer s.Close()
	return fn(s)
}
func serviceRunning(name string) (bool, error) {
	var running bool
	e := withService(name, func(s *mgr.Service) error {
		status, e := s.Query()
		if e != nil {
			return e
		}
		if status.State != svc.Running && status.State != svc.Stopped {
			return errors.New("service is changing state")
		}
		running = status.State == svc.Running
		return nil
	})
	return running, e
}
func serviceState(name string, on bool) error {
	return withService(name, func(s *mgr.Service) error {
		target := svc.Stopped
		if on {
			target = svc.Running
		}
		state, e := s.Query()
		if e != nil || state.State == target {
			return e
		}
		if on {
			e = s.Start()
		} else {
			_, e = s.Control(svc.Stop)
		}
		if e != nil {
			return e
		}
		deadline := time.Now().Add(45 * time.Second)
		for time.Now().Before(deadline) {
			v, e := s.Query()
			if e != nil || v.State == target {
				return e
			}
			time.Sleep(200 * time.Millisecond)
		}
		return errors.New("service transition timed out")
	})
}
