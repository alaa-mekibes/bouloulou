package main

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"bouloulou/web/internal/auth"
	"bouloulou/web/internal/broker"
	"bouloulou/web/internal/httpui"
)

const maxPasswordInput = 1024

const usageText = `usage: dashboard admin bootstrap|reset --db PATH (password on standard input)
       dashboard serve --db PATH --broker SOCKET --listen 127.0.0.1:8787 [--https --external-origin URL --trusted-proxy CIDR]...`

func main() {
	os.Exit(run(os.Args[1:], os.Stdin, os.Stderr))
}

func run(args []string, stdin io.Reader, stderr io.Writer) int {
	if len(args) == 0 {
		fmt.Fprintln(stderr, usageText)
		return 2
	}
	switch args[0] {
	case "admin":
		return runAdmin(args[1:], stdin, stderr)
	case "serve":
		return runServe(args[1:], stderr)
	default:
		fmt.Fprintln(stderr, usageText)
		return 2
	}
}

func runAdmin(args []string, stdin io.Reader, stderr io.Writer) int {
	if len(args) == 0 {
		fmt.Fprintln(stderr, usageText)
		return 2
	}
	action := args[0]
	if action != "bootstrap" && action != "reset" {
		fmt.Fprintln(stderr, usageText)
		return 2
	}
	flags := flag.NewFlagSet("admin", flag.ContinueOnError)
	flags.SetOutput(io.Discard)
	dbPath := flags.String("db", "", "SQLite database path")
	if err := flags.Parse(args[1:]); err != nil || flags.NArg() != 0 || *dbPath == "" {
		fmt.Fprintln(stderr, "dashboard admin: invalid options; usage: dashboard admin bootstrap|reset --db PATH")
		return 2
	}
	password, err := readPassword(stdin)
	if err != nil {
		fmt.Fprintln(stderr, "dashboard admin: password must be provided on standard input")
		return 2
	}
	store, err := auth.Open(*dbPath)
	if err != nil {
		fmt.Fprintf(stderr, "dashboard admin: %v\n", err)
		return 1
	}
	defer store.Close()
	if action == "bootstrap" {
		err = store.Bootstrap(password)
	} else {
		err = store.ResetPassword(password)
	}
	if err != nil {
		switch {
		case errors.Is(err, auth.ErrAdminExists):
			fmt.Fprintln(stderr, "dashboard admin: administrator already exists")
		case errors.Is(err, auth.ErrNoAdmin):
			fmt.Fprintln(stderr, "dashboard admin: no administrator exists; bootstrap first")
		case errors.Is(err, auth.ErrInvalidPassword):
			fmt.Fprintln(stderr, "dashboard admin: invalid password")
		default:
			fmt.Fprintf(stderr, "dashboard admin: %v\n", err)
		}
		return 1
	}
	return 0
}

type trustedProxyList []string

func (p *trustedProxyList) String() string { return strings.Join(*p, ",") }

func (p *trustedProxyList) Set(value string) error {
	value = strings.TrimSpace(value)
	if value == "" {
		return errors.New("trusted proxy must not be empty")
	}
	*p = append(*p, value)
	return nil
}

type serveOptions struct {
	dbPath         string
	brokerPath     string
	listen         string
	externalOrigin string
	https          bool
	trustedProxies trustedProxyList
}

func parseServeOptions(args []string) (serveOptions, httpui.Config, error) {
	var opts serveOptions
	flags := flag.NewFlagSet("serve", flag.ContinueOnError)
	flags.SetOutput(io.Discard)
	flags.StringVar(&opts.dbPath, "db", "", "SQLite auth database path")
	flags.StringVar(&opts.brokerPath, "broker", "", "dashboard broker Unix socket path")
	flags.StringVar(&opts.listen, "listen", "127.0.0.1:8787", "loopback listen address")
	flags.BoolVar(&opts.https, "https", false, "HTTPS reverse-proxy mode (explicit; never inferred from headers)")
	flags.StringVar(&opts.externalOrigin, "external-origin", "", "browser-facing origin URL for HTTPS/origin checks")
	flags.Var(&opts.trustedProxies, "trusted-proxy", "trusted reverse-proxy IP or CIDR (repeatable)")
	if err := flags.Parse(args); err != nil || flags.NArg() != 0 {
		return opts, httpui.Config{}, errors.New("invalid options")
	}
	if opts.dbPath == "" {
		return opts, httpui.Config{}, errors.New("--db is required")
	}
	if opts.brokerPath == "" {
		return opts, httpui.Config{}, errors.New("--broker is required")
	}
	if err := validateListenAddress(opts.listen); err != nil {
		return opts, httpui.Config{}, err
	}
	cfg := httpui.Config{
		HTTPS:          opts.https,
		ExternalOrigin: opts.externalOrigin,
		TrustedProxies: append([]string(nil), opts.trustedProxies...),
	}
	if opts.https {
		if opts.externalOrigin == "" {
			return opts, httpui.Config{}, errors.New("--https requires --external-origin")
		}
		if len(opts.trustedProxies) == 0 {
			return opts, httpui.Config{}, errors.New("--https requires at least one --trusted-proxy")
		}
	}
	if err := cfg.Validate(); err != nil {
		return opts, httpui.Config{}, err
	}
	return opts, cfg, nil
}

func validateListenAddress(address string) error {
	host, port, err := net.SplitHostPort(address)
	if err != nil {
		return errors.New("listen address must be host:port")
	}
	if host == "" {
		return errors.New("listen address must bind loopback only")
	}
	portNumber, err := strconv.Atoi(port)
	if err != nil || portNumber < 1 || portNumber > 65535 {
		return errors.New("listen port must be a number from 1 to 65535")
	}
	if strings.EqualFold(host, "localhost") {
		return nil
	}
	ip := net.ParseIP(host)
	if ip == nil || !ip.IsLoopback() {
		return fmt.Errorf("listen address %q is not loopback", address)
	}
	return nil
}

func runServe(args []string, stderr io.Writer) int {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	return serveWithContext(ctx, args, stderr)
}

func serveWithContext(ctx context.Context, args []string, stderr io.Writer) int {
	opts, cfg, err := parseServeOptions(args)
	if err != nil {
		fmt.Fprintf(stderr, "dashboard serve: %v\n", err)
		return 2
	}
	store, err := auth.Open(opts.dbPath)
	if err != nil {
		fmt.Fprintf(stderr, "dashboard serve: %v\n", err)
		return 1
	}
	defer store.Close()
	listener, err := net.Listen("tcp", opts.listen)
	if err != nil {
		fmt.Fprintf(stderr, "dashboard serve: %v\n", err)
		return 1
	}
	handler := httpui.New(store, *broker.New(opts.brokerPath), cfg)
	server := &http.Server{
		Handler:           handler,
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       30 * time.Second,
		WriteTimeout:      180 * time.Second,
		IdleTimeout:       60 * time.Second,
		MaxHeaderBytes:    64 << 10,
	}
	fmt.Fprintf(stderr, "dashboard serve: listening on %s\n", listener.Addr().String())
	serveErr := make(chan error, 1)
	go func() { serveErr <- server.Serve(listener) }()
	select {
	case <-ctx.Done():
		shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		if err := server.Shutdown(shutdownCtx); err != nil {
			_ = server.Close()
			return 1
		}
		if err := <-serveErr; err != nil && !errors.Is(err, http.ErrServerClosed) {
			return 1
		}
		return 0
	case err := <-serveErr:
		if err != nil && !errors.Is(err, http.ErrServerClosed) {
			fmt.Fprintf(stderr, "dashboard serve: %v\n", err)
			return 1
		}
		return 0
	}
}

// readPassword reads one bounded line from stdin. Passwords are never read
// from command-line arguments so they cannot appear in process listings.
func readPassword(stdin io.Reader) ([]byte, error) {
	reader := bufio.NewReader(io.LimitReader(stdin, maxPasswordInput+2))
	line, err := reader.ReadBytes('\n')
	if err != nil && !errors.Is(err, io.EOF) {
		return nil, err
	}
	line = bytes.TrimSuffix(line, []byte("\n"))
	line = bytes.TrimSuffix(line, []byte("\r"))
	if len(line) == 0 || len(line) > maxPasswordInput {
		return nil, errors.New("invalid password length")
	}
	return line, nil
}
