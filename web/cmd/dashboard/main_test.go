package main

import (
	"bytes"
	"context"
	"net"
	"net/http"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"bouloulou/web/internal/auth"
)

func TestAdminBootstrapAndResetReadPasswordFromStdin(t *testing.T) {
	dbPath := filepath.Join(t.TempDir(), "dashboard.db")
	var stderr bytes.Buffer

	if code := run([]string{"admin", "bootstrap", "--db", dbPath}, strings.NewReader("first password\n"), &stderr); code != 0 {
		t.Fatalf("admin bootstrap exit = %d, stderr = %q", code, stderr.String())
	}
	if strings.Contains(stderr.String(), "first password") {
		t.Fatal("password leaked to stderr")
	}
	store, err := auth.Open(dbPath)
	if err != nil {
		t.Fatalf("open store: %v", err)
	}
	if ok, err := store.Verify([]byte("first password"), "127.0.0.1"); err != nil || !ok {
		t.Fatalf("Verify after bootstrap = %v, %v", ok, err)
	}
	_ = store.Close()

	// A second bootstrap fails without changing the password.
	stderr.Reset()
	if code := run([]string{"admin", "bootstrap", "--db", dbPath}, strings.NewReader("replacement\n"), &stderr); code == 0 {
		t.Fatal("second bootstrap succeeded")
	}
	if strings.Contains(stderr.String(), "replacement") {
		t.Fatal("password leaked to stderr")
	}

	// Reset reads the new password from stdin and revokes sessions.
	stderr.Reset()
	if code := run([]string{"admin", "reset", "--db", dbPath}, strings.NewReader("second password\n"), &stderr); code != 0 {
		t.Fatalf("admin reset exit = %d, stderr = %q", code, stderr.String())
	}
	if strings.Contains(stderr.String(), "second password") {
		t.Fatal("reset password leaked to stderr")
	}
	store, err = auth.Open(dbPath)
	if err != nil {
		t.Fatalf("reopen store: %v", err)
	}
	defer store.Close()
	if ok, _ := store.Verify([]byte("first password"), "127.0.0.1"); ok {
		t.Fatal("old password still accepted after reset")
	}
	if ok, err := store.Verify([]byte("second password"), "127.0.0.1"); err != nil || !ok {
		t.Fatalf("Verify after reset = %v, %v", ok, err)
	}
}

func TestAdminCommandRejectsMissingInputAndPasswordFlags(t *testing.T) {
	dbPath := filepath.Join(t.TempDir(), "dashboard.db")
	var stderr bytes.Buffer

	if code := run([]string{"admin", "bootstrap"}, strings.NewReader("pw\n"), &stderr); code == 0 {
		t.Fatal("bootstrap without --db succeeded")
	}
	if code := run([]string{"admin", "bootstrap", "--db", dbPath, "--password", "secret"}, strings.NewReader("secret\n"), &stderr); code == 0 {
		t.Fatal("password flag was accepted")
	}
	if strings.Contains(stderr.String(), "secret") {
		t.Fatal("password flag value leaked to stderr")
	}
	stderr.Reset()
	if code := run([]string{"admin", "bootstrap", "--db", dbPath}, strings.NewReader(""), &stderr); code == 0 {
		t.Fatal("bootstrap with empty stdin succeeded")
	}
	if code := run(nil, strings.NewReader(""), &stderr); code == 0 {
		t.Fatal("dashboard with no subcommand succeeded")
	}
	oversized := strings.Repeat("x", 4097) + "\n"
	if code := run([]string{"admin", "bootstrap", "--db", dbPath}, strings.NewReader(oversized), &stderr); code == 0 {
		t.Fatal("oversized password accepted")
	}
}

func TestServeRejectsNonLoopbackAndUnsafeConfig(t *testing.T) {
	dbPath := filepath.Join(t.TempDir(), "dashboard.db")
	base := []string{"--db", dbPath, "--broker", "/run/bouloulou-dashboard/broker.sock"}
	cases := []struct {
		name string
		args []string
		want string
	}{
		{"non-loopback ipv4", append(append([]string{}, base...), "--listen", "0.0.0.0:8787"), "loopback"},
		{"non-loopback external", append(append([]string{}, base...), "--listen", "192.168.1.10:8787"), "loopback"},
		{"wildcard ipv6", append(append([]string{}, base...), "--listen", "[::]:8787"), "loopback"},
		{"empty host", append(append([]string{}, base...), "--listen", ":8787"), "loopback"},
		{"port zero", append(append([]string{}, base...), "--listen", "127.0.0.1:0"), "port"},
		{"missing broker", []string{"--db", dbPath}, "broker"},
		{"missing db", []string{"--broker", "/tmp/broker.sock"}, "db"},
		{"https without origin", append(append([]string{}, base...), "--https"), "external-origin"},
		{"https without proxy", append(append([]string{}, base...), "--https", "--external-origin", "https://mc.example.test"), "trusted-proxy"},
		{"https http origin", append(append([]string{}, base...), "--https", "--external-origin", "http://mc.example.test", "--trusted-proxy", "127.0.0.1"), "https"},
		{"invalid origin path", append(append([]string{}, base...), "--external-origin", "https://mc.example.test/path"), "origin"},
		{"invalid proxy", append(append([]string{}, base...), "--trusted-proxy", "not-an-ip"), "proxy"},
		{"unknown flag", append(append([]string{}, base...), "--password", "secret"), "invalid options"},
	}
	for _, tc := range cases {
		var stderr bytes.Buffer
		if code := serveWithContext(context.Background(), tc.args, &stderr); code != 2 {
			t.Fatalf("%s exit = %d, want 2; stderr=%q", tc.name, code, stderr.String())
		}
		if !strings.Contains(strings.ToLower(stderr.String()), tc.want) {
			t.Fatalf("%s stderr = %q, want substring %q", tc.name, stderr.String(), tc.want)
		}
		if strings.Contains(stderr.String(), "secret") {
			t.Fatalf("%s leaked flag value to stderr", tc.name)
		}
	}

	valid := []string{"127.0.0.1:8787", "localhost:8787", "[::1]:8787"}
	for _, address := range valid {
		if err := validateListenAddress(address); err != nil {
			t.Fatalf("validateListenAddress(%q) = %v, want nil", address, err)
		}
	}
}

func TestServeStartsAndShutsDownGracefully(t *testing.T) {
	dbPath := filepath.Join(t.TempDir(), "dashboard.db")
	var stderr bytes.Buffer
	if code := run([]string{"admin", "bootstrap", "--db", dbPath}, strings.NewReader("serve test password\n"), &stderr); code != 0 {
		t.Fatalf("bootstrap exit = %d, stderr=%q", code, stderr.String())
	}
	probe, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("probe listen: %v", err)
	}
	address := probe.Addr().String()
	_ = probe.Close()

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan int, 1)
	stderr.Reset()
	go func() {
		done <- serveWithContext(ctx, []string{
			"--db", dbPath,
			"--broker", filepath.Join(t.TempDir(), "broker.sock"),
			"--listen", address,
		}, &stderr)
	}()

	client := &http.Client{Timeout: 500 * time.Millisecond}
	var status int
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		response, err := client.Get("http://" + address + "/login")
		if err == nil {
			status = response.StatusCode
			_ = response.Body.Close()
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
	if status != http.StatusOK {
		t.Fatalf("served /login status = %d, want 200; stderr=%q", status, stderr.String())
	}
	cancel()
	select {
	case code := <-done:
		if code != 0 {
			t.Fatalf("serve exit after shutdown = %d, stderr=%q", code, stderr.String())
		}
	case <-time.After(5 * time.Second):
		t.Fatal("serve did not shut down after context cancellation")
	}
	if strings.Contains(stderr.String(), "serve test password") {
		t.Fatal("serve leaked password to stderr")
	}
}
