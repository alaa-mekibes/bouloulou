package httpui

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"

	"bouloulou/web/internal/auth"
	"bouloulou/web/internal/broker"
)

const testAdminPassword = "bouloulou test password"

type fakeBroker struct {
	mu sync.Mutex

	installed bool
	running   bool

	statusFail      *broker.Error
	statusTransport error

	logsLines      []string
	logsFail       *broker.Error
	logsTransport  error
	lastLogLines   int
	operation      func(action string) (broker.Response, error)
	calls          []string
	argCalls       []any
	blockAction    string
	blockEntered   chan struct{}
	blockRelease   chan struct{}
	blockTriggered bool
}

func newFakeBroker() *fakeBroker {
	return &fakeBroker{installed: true, running: false}
}

func (f *fakeBroker) setStatus(installed, running bool) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.installed = installed
	f.running = running
}

func (f *fakeBroker) setStatusFailure(err *broker.Error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.statusFail = err
}

func (f *fakeBroker) setStatusTransport(err error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.statusTransport = err
}

func (f *fakeBroker) setLogs(lines []string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.logsLines = append([]string(nil), lines...)
	f.logsFail = nil
	f.logsTransport = nil
}

func (f *fakeBroker) setLogsFailure(err *broker.Error, transport error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.logsFail = err
	f.logsTransport = transport
}

func (f *fakeBroker) setOperation(fn func(action string) (broker.Response, error)) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.operation = fn
}

func (f *fakeBroker) block(action string) (entered, release chan struct{}) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.blockAction = action
	f.blockEntered = make(chan struct{})
	f.blockRelease = make(chan struct{})
	f.blockTriggered = false
	return f.blockEntered, f.blockRelease
}

func (f *fakeBroker) callList() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]string(nil), f.calls...)
}

func (f *fakeBroker) argList() []any {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]any(nil), f.argCalls...)
}

func (f *fakeBroker) resetCalls() {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls = nil
	f.argCalls = nil
}

func (f *fakeBroker) isRunning() bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.running
}

func okResult(result map[string]any) broker.Response {
	return broker.Response{Version: 1, OK: true, Result: result}
}

func errorResult(code, message string) broker.Response {
	return broker.Response{Version: 1, OK: false, Error: &broker.Error{Code: code, Message: message}}
}

func (f *fakeBroker) Call(ctx context.Context, action string, args any) (broker.Response, error) {
	f.mu.Lock()
	f.calls = append(f.calls, action)
	f.argCalls = append(f.argCalls, args)
	if err := ctx.Err(); err != nil {
		f.mu.Unlock()
		return broker.Response{}, err
	}
	if action == "server.status" {
		transport, fail := f.statusTransport, f.statusFail
		installed, running := f.installed, f.running
		f.mu.Unlock()
		if transport != nil {
			return broker.Response{}, transport
		}
		if fail != nil {
			return errorResult(fail.Code, fail.Message), nil
		}
		return okResult(map[string]any{"installed": installed, "running": running}), nil
	}
	if action == "server.logs_recent" {
		lines := append([]string(nil), f.logsLines...)
		fail, transport := f.logsFail, f.logsTransport
		if values, ok := args.(map[string]any); ok {
			if count, ok := values["lines"].(int); ok {
				f.lastLogLines = count
			}
		}
		f.mu.Unlock()
		if transport != nil {
			return broker.Response{}, transport
		}
		if fail != nil {
			return errorResult(fail.Code, fail.Message), nil
		}
		result := make([]any, len(lines))
		for i, line := range lines {
			result[i] = line
		}
		return okResult(map[string]any{"lines": result}), nil
	}

	// Power actions.
	if f.blockAction == action && !f.blockTriggered {
		f.blockTriggered = true
		entered, release := f.blockEntered, f.blockRelease
		f.mu.Unlock()
		if entered != nil {
			close(entered)
		}
		select {
		case <-release:
		case <-ctx.Done():
			return broker.Response{}, ctx.Err()
		}
		f.mu.Lock()
	}
	if f.operation != nil {
		op := f.operation
		f.mu.Unlock()
		return op(action)
	}
	defer f.mu.Unlock()
	switch action {
	case "server.start", "server.stop", "server.restart", "console.execute_rcon":
	default:
		return errorResult("bad_request", "Unknown action."), nil
	}
	if !f.installed {
		return errorResult("not_installed", "Minecraft server is not installed."), nil
	}
	if action == "console.execute_rcon" {
		if !f.running {
			return errorResult("unavailable", "Minecraft server is not running."), nil
		}
		return broker.Response{Version: 2, OK: true, Result: map[string]any{
			"output": "<command received>",
		}}, nil
	}
	if action == "server.start" && f.running {
		return errorResult("unavailable", "Minecraft server is already running."), nil
	}
	if action != "server.start" && !f.running {
		return errorResult("unavailable", "Minecraft server is not running."), nil
	}
	f.running = action != "server.stop"
	return okResult(map[string]any{"running": f.running}), nil
}

func (f *fakeBroker) CallV2(ctx context.Context, action string, args any) (broker.Response, error) {
	return f.Call(ctx, action, args)
}

func (f *fakeBroker) CallV3(ctx context.Context, action string, args any) (broker.Response, error) {
	return f.Call(ctx, action, args)
}

func (f *fakeBroker) CallV4(ctx context.Context, action string, args any) (broker.Response, error) {
	return f.Call(ctx, action, args)
}

func (f *fakeBroker) CallV5(ctx context.Context, action string, args any) (broker.Response, error) {
	return f.Call(ctx, action, args)
}

func TestConsoleNeedsSessionCSRFAndEscapesGameOutput(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setStatus(true, true)
	if got := e.get("/console"); got.Code != http.StatusSeeOther {
		t.Fatalf("unauthenticated console: %d", got.Code)
	}
	if got := e.post("/console", url.Values{"command": {"list"}}); got.Code != http.StatusSeeOther {
		t.Fatalf("unauthenticated command: %d", got.Code)
	}
	session := e.login()
	csrf := e.csrfFor(session)
	if got := e.get("/console", session); got.Code != http.StatusOK ||
		!strings.Contains(got.Body.String(), `name="command"`) {
		t.Fatalf("console form missing: %d", got.Code)
	}
	e.broker.resetCalls()
	if got := e.post("/console", url.Values{"command": {"list"}}, session); got.Code != http.StatusForbidden {
		t.Fatalf("missing CSRF accepted: %d", got.Code)
	}
	if got := e.post("/console", url.Values{"csrf_token": {csrf}, "command": {"list\nstop"}}, session); got.Code != http.StatusBadRequest {
		t.Fatalf("multiple commands accepted: %d", got.Code)
	}
	if len(e.broker.callList()) != 0 {
		t.Fatalf("rejected command reached broker: %v", e.broker.callList())
	}
	got := e.post("/console", url.Values{"csrf_token": {csrf}, "command": {"list"}}, session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "&lt;command received&gt;") ||
		strings.Contains(got.Body.String(), "<command received>") {
		t.Fatalf("command output unsafe or absent: %d %s", got.Code, truncate(got.Body.String(), 300))
	}
}

func TestPlayersRequireLoginValidateWritesAndEscapeNames(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setStatus(true, true)
	e.broker.setOperation(func(action string) (broker.Response, error) {
		switch action {
		case "players.online":
			return okResult(map[string]any{"online": float64(1), "max": float64(20), "names": []any{"Alex"}}), nil
		case "players.kick":
			return okResult(map[string]any{"output": "<Kicked Alex>"}), nil
		}
		return errorResult("bad_request", "Unknown action"), nil
	})
	if got := e.get("/players"); got.Code != http.StatusSeeOther {
		t.Fatalf("unauthenticated players page: %d", got.Code)
	}
	if got := e.post("/players/kick", url.Values{"name": {"Alex"}}); got.Code != http.StatusSeeOther {
		t.Fatalf("unauthenticated player action: %d", got.Code)
	}
	session := e.login()
	csrf := e.csrfFor(session)
	got := e.get("/players", session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "Alex") {
		t.Fatalf("players missing name: %d %s", got.Code, truncate(got.Body.String(), 300))
	}
	e.broker.resetCalls()
	if got := e.post("/players/kick", url.Values{"name": {"Alex"}}, session); got.Code != http.StatusForbidden {
		t.Fatalf("missing CSRF: %d", got.Code)
	}
	if got := e.post("/players/ban", url.Values{"name": {"Alex;stop"}, "csrf_token": {csrf}}, session); got.Code != http.StatusBadRequest {
		t.Fatalf("invalid name: %d", got.Code)
	}
	if len(e.broker.callList()) != 0 {
		t.Fatalf("invalid action reached broker: %v", e.broker.callList())
	}
	if got := e.post("/players/kick", url.Values{"name": {"Alex"}, "csrf_token": {csrf}}, session); got.Code != http.StatusBadRequest {
		t.Fatalf("kick without confirmation: %d", got.Code)
	}
	got = e.post("/players/kick", url.Values{"name": {"Alex"}, "csrf_token": {csrf}, "confirm": {"yes"}}, session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "&lt;Kicked Alex&gt;") ||
		strings.Contains(got.Body.String(), "<Kicked Alex>") {
		t.Fatalf("valid action missing result: %d", got.Code)
	}
}

func TestPlayerStatisticsDisplayRealCountersAndUnavailableState(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setStatus(true, true)
	e.broker.setOperation(func(action string) (broker.Response, error) {
		if action == "players.online" {
			return okResult(map[string]any{"online": float64(0), "max": float64(20), "names": []any{}}), nil
		}
		if action == "players.stats" {
			record := map[string]any{"name": "Alex", "status": "supported"}
			for _, field := range statLabels {
				record[field.key] = float64(0)
			}
			record["deaths"] = float64(2)
			return okResult(map[string]any{"players": []any{
				record,
			}}), nil
		}
		return errorResult("bad_request", "Unknown action"), nil
	})
	session := e.login()
	got := e.get("/players", session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "<dt class=\"stat-label\">Deaths</dt><dd class=\"stat-value\">2</dd>") {
		t.Fatalf("real stats missing: %d %s", got.Code, truncate(got.Body.String(), 400))
	}
	requireContains(t, got.Body.String(), "No players online right now")
	if strings.Contains(got.Body.String(), "Could not read the online player list") {
		t.Fatal("valid empty player list rendered as an error")
	}
	requireContains(t, got.Body.String(), `data-confirm-dialog="dialog-ban"`)
	e.broker.setOperation(func(action string) (broker.Response, error) {
		if action == "players.stats" {
			return errorResult("unavailable", "No player statistics directory is available."), nil
		}
		return okResult(map[string]any{"online": float64(0), "max": float64(20), "names": []any{}}), nil
	})
	got = e.get("/players", session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "No player statistics directory is available.") {
		t.Fatalf("missing stats not explained: %d", got.Code)
	}
}

func TestServerMetricsShowSourcedReadingsAndUnavailableState(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setStatus(true, true)
	e.broker.setOperation(func(action string) (broker.Response, error) {
		if action == "server.metrics" {
			return okResult(map[string]any{
				"cpu_percent": "12.50%", "memory_usage": "512MiB / 2GiB",
				"memory_percent": "25.00%", "host_disk_used_bytes": float64(400),
				"host_disk_total_bytes": float64(1000), "uptime_seconds": float64(3600),
			}), nil
		}
		return errorResult("bad_request", "Unknown action"), nil
	})
	session := e.login()
	body := e.get("/", session).Body.String()
	for _, value := range []string{"Container CPU", "12.50%", "Container memory", "512MiB / 2GiB", "Host disk", "40%", "Server uptime", "1h 0m"} {
		requireContains(t, body, value)
	}
	for _, value := range []string{`data-live-progress="cpu_percent"`, `data-live-progress="memory_percent_value"`, `data-live-progress="disk_percent"`, `value="40"`} {
		requireContains(t, body, value)
	}
	e.broker.setOperation(func(action string) (broker.Response, error) {
		return errorResult("unavailable", "Container resource readings are unavailable."), nil
	})
	requireContains(t, e.get("/", session).Body.String(), "Container resource readings are unavailable.")
	e.broker.setStatus(true, false)
	e.broker.resetCalls()
	requireContains(t, e.get("/", session).Body.String(), "Start the server to see resource readings.")
	for _, action := range e.broker.callList() {
		if action == "server.metrics" {
			t.Fatal("metrics called for stopped server")
		}
	}
}

func TestLiveEventsAuthenticateBoundStreamsAndEndOnDisconnect(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setStatus(true, true)
	e.broker.setOperation(func(action string) (broker.Response, error) {
		if action == "server.logs_stream" {
			return okResult(map[string]any{"cursor": "1798711200000000001",
				"lines": []any{"<Alex joined>"}}), nil
		}
		return errorResult("unavailable", "Server stopped."), nil
	})
	if got := e.get("/events"); got.Code != http.StatusSeeOther {
		t.Fatalf("unauthenticated stream status: %d", got.Code)
	}
	session := e.login()
	ctx, cancel := context.WithCancel(context.Background())
	req := httptest.NewRequest(http.MethodGet, "/events", nil).WithContext(ctx)
	req.AddCookie(session)
	rec := httptest.NewRecorder()
	done := make(chan struct{})
	go func() { e.handler.ServeHTTP(rec, req); close(done) }()
	select {
	case <-done:
		t.Fatal("live stream ended before disconnect")
	case <-time.After(250 * time.Millisecond):
	}
	cancel()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("stream did not terminate after disconnect")
	}
	if !strings.Contains(rec.Body.String(), "event: log\n") || !strings.Contains(rec.Body.String(), "<Alex joined>") {
		t.Fatalf("missing streamed event: %s", rec.Body.String())
	}
}

func TestLogsPageShowsLiveOutputTargetOnlyAfterLogin(t *testing.T) {
	e := newTestEnv(t)
	if got := e.get("/logs"); got.Code != http.StatusSeeOther {
		t.Fatalf("unauthenticated logs page: %d", got.Code)
	}
	session := e.login()
	body := e.get("/logs", session).Body.String()
	requireContains(t, body, `data-live-log`)
	requireContains(t, body, `data-live-state`)
	requireContains(t, body, "Live output")
}

type testEnv struct {
	t       *testing.T
	store   *auth.Store
	broker  *fakeBroker
	handler http.Handler
	cfg     Config
}

type envOption func(*Config)

func withConfig(mutate func(*Config)) envOption {
	return func(cfg *Config) { mutate(cfg) }
}

func withHTTPS() envOption {
	return withConfig(func(cfg *Config) {
		cfg.HTTPS = true
		cfg.ExternalOrigin = "https://mc.example.test"
		cfg.TrustedProxies = []string{"127.0.0.1/32"}
	})
}

func newTestEnv(t *testing.T, options ...envOption) *testEnv {
	t.Helper()
	cfg := Config{}
	for _, option := range options {
		option(&cfg)
	}
	fb := newFakeBroker()
	return newTestEnvWithCaller(t, cfg, fb, fb)
}

func newTestEnvWithCaller(t *testing.T, cfg Config, internal *fakeBroker, caller brokerCaller) *testEnv {
	t.Helper()
	store, err := auth.Open(filepath.Join(t.TempDir(), "dashboard.db"))
	if err != nil {
		t.Fatalf("auth.Open: %v", err)
	}
	if err := store.Bootstrap([]byte(testAdminPassword)); err != nil {
		t.Fatalf("Bootstrap: %v", err)
	}
	t.Cleanup(func() { _ = store.Close() })
	return &testEnv{
		t:       t,
		store:   store,
		broker:  internal,
		handler: newHandler(store, caller, cfg),
		cfg:     cfg,
	}
}

func (e *testEnv) request(method, target string, values url.Values, cookies []*http.Cookie, headers map[string]string, remote string) *httptest.ResponseRecorder {
	e.t.Helper()
	var body io.Reader
	if values != nil {
		body = strings.NewReader(values.Encode())
	}
	req := httptest.NewRequest(method, target, body)
	req.Host = "127.0.0.1:8787"
	if values != nil {
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	}
	for key, value := range headers {
		if key == "Host" {
			req.Host = value
			continue
		}
		req.Header.Set(key, value)
	}
	for _, cookie := range cookies {
		if cookie != nil {
			req.AddCookie(cookie)
		}
	}
	if remote != "" {
		req.RemoteAddr = remote
	} else {
		req.RemoteAddr = "127.0.0.1:40000"
	}
	rec := httptest.NewRecorder()
	e.handler.ServeHTTP(rec, req)
	return rec
}

func (e *testEnv) get(target string, cookies ...*http.Cookie) *httptest.ResponseRecorder {
	return e.request(http.MethodGet, target, nil, cookies, nil, "")
}

func (e *testEnv) post(target string, values url.Values, cookies ...*http.Cookie) *httptest.ResponseRecorder {
	return e.request(http.MethodPost, target, values, cookies, nil, "")
}

func (e *testEnv) postHX(target string, values url.Values, cookies ...*http.Cookie) *httptest.ResponseRecorder {
	return e.request(http.MethodPost, target, values, cookies, map[string]string{"HX-Request": "true"}, "")
}

func responseCookies(rec *httptest.ResponseRecorder) []*http.Cookie {
	return rec.Result().Cookies()
}

func findCookie(cookies []*http.Cookie, name string) *http.Cookie {
	for _, cookie := range cookies {
		if cookie.Name == name {
			return cookie
		}
	}
	return nil
}

func mustResponseCookie(t *testing.T, rec *httptest.ResponseRecorder, name string) *http.Cookie {
	t.Helper()
	cookie := findCookie(responseCookies(rec), name)
	if cookie == nil {
		t.Fatalf("response %d missing cookie %q; Set-Cookie=%v body=%s", rec.Code, name, rec.Header().Values("Set-Cookie"), truncate(rec.Body.String(), 400))
	}
	return cookie
}

func truncate(value string, limit int) string {
	if len(value) <= limit {
		return value
	}
	return value[:limit] + "..."
}

var (
	csrfFieldPattern    = regexp.MustCompile(`name="csrf_token"[^>]*value="([^"]+)"`)
	confirmFieldPattern = regexp.MustCompile(`name="confirm"[^>]*value="([^"]+)"`)
	themeAttrPattern    = regexp.MustCompile(`<html[^>]*data-theme="([^"]+)"`)
)

func extractField(t *testing.T, body, name string) string {
	t.Helper()
	pattern := regexp.MustCompile(`name="` + regexp.QuoteMeta(name) + `"[^>]*value="([^"]*)"`)
	match := pattern.FindStringSubmatch(body)
	if len(match) != 2 {
		t.Fatalf("field %q not found in body: %s", name, truncate(body, 500))
	}
	return match[1]
}

func requireContains(t *testing.T, body, want string) {
	t.Helper()
	if !strings.Contains(body, want) {
		t.Fatalf("body does not contain %q: %s", want, truncate(body, 1200))
	}
}

func requireNotContains(t *testing.T, body, unwanted string) {
	t.Helper()
	if strings.Contains(body, unwanted) {
		t.Fatalf("body unexpectedly contains %q: %s", unwanted, truncate(body, 1200))
	}
}

func (e *testEnv) loginCSRF() (*http.Cookie, string) {
	e.t.Helper()
	rec := e.get("/login")
	if rec.Code != http.StatusOK {
		e.t.Fatalf("GET /login = %d, body=%s", rec.Code, truncate(rec.Body.String(), 400))
	}
	cookie := mustResponseCookie(e.t, rec, loginCSRFCookieName)
	token := extractField(e.t, rec.Body.String(), "csrf_token")
	if token == "" || token != cookie.Value {
		e.t.Fatalf("login csrf field %q does not match cookie %q", token, cookie.Value)
	}
	return cookie, token
}

func (e *testEnv) loginWith(password string) *http.Cookie {
	e.t.Helper()
	csrfCookie, token := e.loginCSRF()
	rec := e.post("/login", url.Values{"password": {password}, "csrf_token": {token}}, csrfCookie)
	if rec.Code != http.StatusSeeOther {
		e.t.Fatalf("POST /login = %d, body=%s", rec.Code, truncate(rec.Body.String(), 700))
	}
	if location := rec.Header().Get("Location"); location != "/" {
		e.t.Fatalf("login redirect = %q, want /", location)
	}
	session := mustResponseCookie(e.t, rec, sessionCookieName)
	if session.Value == "" {
		e.t.Fatal("empty session cookie")
	}
	return session
}

func (e *testEnv) login() *http.Cookie {
	return e.loginWith(testAdminPassword)
}

func (e *testEnv) csrfFor(session *http.Cookie) string {
	e.t.Helper()
	_, csrf, ok := e.store.LookupSession(session.Value)
	if !ok || csrf == "" {
		e.t.Fatalf("session %q is not active", truncate(session.Value, 8))
	}
	return csrf
}

func themeFromBody(t *testing.T, body string) string {
	t.Helper()
	match := themeAttrPattern.FindStringSubmatch(body)
	if len(match) != 2 {
		t.Fatalf("html data-theme attribute missing: %s", truncate(body, 500))
	}
	return match[1]
}

func actionTag(t *testing.T, body, action string) string {
	t.Helper()
	pattern := regexp.MustCompile(`<[a-zA-Z][^>]*\bdata-action="` + regexp.QuoteMeta(action) + `"[^>]*>`)
	matches := pattern.FindAllString(body, -1)
	if len(matches) != 1 {
		t.Fatalf("expected exactly one data-action=%q control, found %d in %s", action, len(matches), truncate(body, 1500))
	}
	return matches[0]
}

func assertActionEnabled(t *testing.T, body, action string, enabled bool) {
	t.Helper()
	tag := actionTag(t, body, action)
	disabled := regexp.MustCompile(`\bdisabled\b`).MatchString(tag)
	if enabled && disabled {
		t.Fatalf("action %q should be enabled but tag is %s", action, tag)
	}
	if !enabled && !disabled {
		t.Fatalf("action %q should be disabled but tag is %s", action, tag)
	}
}

func assertServerActions(t *testing.T, body string, start, stop, restart bool) {
	t.Helper()
	assertActionEnabled(t, body, "start", start)
	assertActionEnabled(t, body, "stop", stop)
	assertActionEnabled(t, body, "restart", restart)
}

func TestLoginAndServerActionsRequireCSRF(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setStatus(true, false)

	// Login requires a matching pre-auth double-submit token.
	loginCookie, loginToken := e.loginCSRF()
	for name, values := range map[string]url.Values{
		"missing token": {"password": {testAdminPassword}},
		"wrong token":   {"password": {testAdminPassword}, "csrf_token": {"wrong-token"}},
	} {
		rec := e.post("/login", values, loginCookie)
		if rec.Code != http.StatusForbidden {
			t.Fatalf("login %s status = %d, want 403", name, rec.Code)
		}
		if findCookie(responseCookies(rec), sessionCookieName) != nil {
			t.Fatalf("login %s issued a session cookie", name)
		}
	}
	rec := e.post("/login", url.Values{"password": {testAdminPassword}, "csrf_token": {loginToken}})
	if rec.Code != http.StatusForbidden {
		t.Fatalf("login without pre-auth cookie status = %d, want 403", rec.Code)
	}
	rec = e.request(http.MethodPost, "/login", url.Values{"password": {testAdminPassword}, "csrf_token": {loginToken}},
		[]*http.Cookie{loginCookie}, map[string]string{"Origin": "https://evil.example"}, "")
	if rec.Code != http.StatusForbidden {
		t.Fatalf("login with untrusted Origin = %d, want 403", rec.Code)
	}
	rec = e.request(http.MethodPost, "/login", url.Values{"password": {testAdminPassword}, "csrf_token": {loginToken}},
		[]*http.Cookie{loginCookie}, map[string]string{"Referer": "https://evil.example/login"}, "")
	if rec.Code != http.StatusForbidden {
		t.Fatalf("login with untrusted Referer = %d, want 403", rec.Code)
	}
	rec = e.request(http.MethodPost, "/login", url.Values{"password": {testAdminPassword}, "csrf_token": {loginToken}},
		[]*http.Cookie{loginCookie}, map[string]string{"Origin": "http://127.0.0.1:8787"}, "")
	if rec.Code != http.StatusSeeOther {
		t.Fatalf("login with same Origin = %d, body=%s", rec.Code, truncate(rec.Body.String(), 400))
	}
	session := mustResponseCookie(t, rec, sessionCookieName)
	csrf := e.csrfFor(session)

	// The rendered forms carry the per-session CSRF token.
	page := e.get("/", session)
	if page.Code != http.StatusOK {
		t.Fatalf("GET / = %d", page.Code)
	}
	if extractField(t, page.Body.String(), "csrf_token") != csrf {
		t.Fatal("server page csrf token does not match session token")
	}

	e.broker.resetCalls()
	mutations := []struct {
		name   string
		target string
		values url.Values
	}{
		{"server start", "/server/start", nil},
		{"server stop", "/server/stop", url.Values{"confirm": {"stop"}}},
		{"server restart", "/server/restart", url.Values{"confirm": {"restart"}}},
		{"theme", "/theme", url.Values{"theme": {"light"}}},
		{"password", "/password", url.Values{"current_password": {testAdminPassword}, "new_password": {"new password value"}, "confirm_password": {"new password value"}}},
		{"logout", "/logout", nil},
	}
	for _, mutation := range mutations {
		for _, token := range []string{"", "incorrect-csrf"} {
			values := url.Values{}
			for key, list := range mutation.values {
				values[key] = append([]string(nil), list...)
			}
			if token != "" {
				values.Set("csrf_token", token)
			}
			rec := e.post(mutation.target, values, session)
			if rec.Code != http.StatusForbidden {
				t.Fatalf("%s with csrf %q = %d, want 403; body=%s", mutation.name, token, rec.Code, truncate(rec.Body.String(), 300))
			}
		}
		values := url.Values{"csrf_token": {csrf}}
		for key, list := range mutation.values {
			values[key] = append([]string(nil), list...)
		}
		rec := e.request(http.MethodPost, mutation.target, values, []*http.Cookie{session}, map[string]string{"Origin": "https://evil.example"}, "")
		if rec.Code != http.StatusForbidden {
			t.Fatalf("%s with untrusted Origin = %d, want 403", mutation.name, rec.Code)
		}
		rec = e.request(http.MethodPost, mutation.target, values, []*http.Cookie{session}, map[string]string{"Referer": "https://evil.example/"}, "")
		if rec.Code != http.StatusForbidden {
			t.Fatalf("%s with untrusted Referer = %d, want 403", mutation.name, rec.Code)
		}
	}
	if len(e.broker.callList()) != 0 {
		t.Fatalf("rejected CSRF requests reached broker: %v", e.broker.callList())
	}
	if _, _, ok := e.store.LookupSession(session.Value); !ok {
		t.Fatal("session revoked by rejected mutation")
	}

	// Header token (used by HTMX) is accepted too.
	rec = e.request(http.MethodPost, "/theme", url.Values{"theme": {"light"}},
		[]*http.Cookie{session}, map[string]string{"X-CSRF-Token": csrf, "Origin": "http://127.0.0.1:8787", "HX-Request": "true"}, "")
	if rec.Code != http.StatusOK {
		t.Fatalf("theme via X-CSRF-Token = %d, body=%s", rec.Code, truncate(rec.Body.String(), 400))
	}

	// Logout requires CSRF and revokes the session only when valid.
	rec = e.request(http.MethodPost, "/logout", url.Values{"csrf_token": {csrf}}, []*http.Cookie{session},
		map[string]string{"Origin": "http://127.0.0.1:8787", "Referer": "http://127.0.0.1:8787/account"}, "")
	if rec.Code != http.StatusSeeOther || rec.Header().Get("Location") != "/login?logout=1" {
		t.Fatalf("logout = %d location=%q", rec.Code, rec.Header().Get("Location"))
	}
	if _, _, ok := e.store.LookupSession(session.Value); ok {
		t.Fatal("session still active after logout")
	}
	rec = e.get("/", session)
	if rec.Code != http.StatusSeeOther || rec.Header().Get("Location") != "/login" {
		t.Fatalf("GET / with revoked session = %d location=%q", rec.Code, rec.Header().Get("Location"))
	}
	e.broker.resetCalls()
	rec = e.post("/server/start", url.Values{"csrf_token": {csrf}}, session)
	if rec.Code != http.StatusSeeOther || rec.Header().Get("Location") != "/login" {
		t.Fatalf("unauth POST = %d location=%q", rec.Code, rec.Header().Get("Location"))
	}
	if len(e.broker.callList()) != 0 {
		t.Fatalf("unauth POST reached broker: %v", e.broker.callList())
	}
}

func TestPasswordChangeRequiresRelogin(t *testing.T) {
	e := newTestEnv(t)
	sessionA := e.login()
	sessionB := e.login()
	csrfA := e.csrfFor(sessionA)
	const newPassword = "a replacement password"

	badCases := []struct {
		name   string
		values url.Values
		code   int
	}{
		{"wrong current", url.Values{"current_password": {"not the password"}, "new_password": {newPassword}, "confirm_password": {newPassword}}, http.StatusBadRequest},
		{"mismatched confirm", url.Values{"current_password": {testAdminPassword}, "new_password": {newPassword}, "confirm_password": {"different"}}, http.StatusBadRequest},
		{"empty new", url.Values{"current_password": {testAdminPassword}, "new_password": {""}, "confirm_password": {""}}, http.StatusBadRequest},
		{"oversized new", url.Values{"current_password": {testAdminPassword}, "new_password": {strings.Repeat("x", 1025)}, "confirm_password": {strings.Repeat("x", 1025)}}, http.StatusBadRequest},
	}
	for _, bad := range badCases {
		values := url.Values{"csrf_token": {csrfA}}
		for key, list := range bad.values {
			values[key] = list
		}
		rec := e.post("/password", values, sessionA)
		if rec.Code != bad.code {
			t.Fatalf("password change %s = %d, want %d; body=%s", bad.name, rec.Code, bad.code, truncate(rec.Body.String(), 400))
		}
		requireNotContains(t, rec.Body.String(), "Password changed")
	}
	if _, _, ok := e.store.LookupSession(sessionA.Value); !ok {
		t.Fatal("failed password change revoked session")
	}

	rec := e.post("/password", url.Values{
		"csrf_token":       {csrfA},
		"current_password": {testAdminPassword},
		"new_password":     {newPassword},
		"confirm_password": {newPassword},
	}, sessionA)
	if rec.Code != http.StatusSeeOther {
		t.Fatalf("password change = %d, want 303; body=%s", rec.Code, truncate(rec.Body.String(), 500))
	}
	if location := rec.Header().Get("Location"); location != "/login?changed=1" {
		t.Fatalf("password change location = %q", location)
	}
	cleared := mustResponseCookie(t, rec, sessionCookieName)
	if cleared.MaxAge >= 0 {
		t.Fatalf("password change did not clear session cookie: %+v", cleared)
	}
	for name, session := range map[string]*http.Cookie{"A": sessionA, "B": sessionB} {
		if _, _, ok := e.store.LookupSession(session.Value); ok {
			t.Fatalf("session %s survived password change", name)
		}
	}
	rec = e.get("/", sessionA)
	if rec.Code != http.StatusSeeOther || rec.Header().Get("Location") != "/login" {
		t.Fatalf("old session GET / = %d location=%q", rec.Code, rec.Header().Get("Location"))
	}
	rec = e.get("/login?changed=1")
	requireContains(t, rec.Body.String(), "Password changed")

	// Old password fails, new password works.
	loginCookie, loginToken := e.loginCSRF()
	rec = e.post("/login", url.Values{"password": {testAdminPassword}, "csrf_token": {loginToken}}, loginCookie)
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("old password login = %d, want 401", rec.Code)
	}
	if findCookie(responseCookies(rec), sessionCookieName) != nil {
		t.Fatal("old password issued session cookie")
	}
	e.broker.resetCalls()
	newSession := e.loginWith(newPassword)
	if _, _, ok := e.store.LookupSession(newSession.Value); !ok {
		t.Fatal("new password session not active")
	}

	// A login presenting an existing session revokes that session and rotates the token.
	oldToken := newSession.Value
	freshLoginCookie, freshLoginToken := e.loginCSRF()
	rec = e.request(http.MethodPost, "/login", url.Values{"password": {newPassword}, "csrf_token": {freshLoginToken}},
		[]*http.Cookie{freshLoginCookie, newSession}, map[string]string{"Origin": "http://127.0.0.1:8787"}, "")
	if rec.Code != http.StatusSeeOther {
		t.Fatalf("rotating login = %d, body=%s", rec.Code, truncate(rec.Body.String(), 500))
	}
	rotated := mustResponseCookie(t, rec, sessionCookieName)
	if rotated.Value == oldToken {
		t.Fatal("login did not rotate session token")
	}
	if _, _, ok := e.store.LookupSession(oldToken); ok {
		t.Fatal("previous session still active after login rotation")
	}
	if _, _, ok := e.store.LookupSession(rotated.Value); !ok {
		t.Fatal("rotated session not active")
	}
}

func TestDirectUntrustedForwardedHeaders(t *testing.T) {
	// Untrusted forwarded headers must not enable HTTPS cookies, change the
	// expected Origin scheme, or select a spoofed throttle peer.
	e := newTestEnv(t)
	forwarded := map[string]string{
		"X-Forwarded-Proto": "https",
		"X-Forwarded-For":   "203.0.113.99",
		"Forwarded":         "for=203.0.113.99;proto=https",
	}
	rec := e.request(http.MethodGet, "/login", nil, nil, forwarded, "127.0.0.1:41000")
	if rec.Code != http.StatusOK {
		t.Fatalf("GET /login with forwarded headers = %d", rec.Code)
	}
	loginCookie := mustResponseCookie(t, rec, loginCSRFCookieName)
	if loginCookie.Secure {
		t.Fatal("untrusted X-Forwarded-Proto made login cookie Secure")
	}
	loginToken := extractField(t, rec.Body.String(), "csrf_token")
	// Origin follows the spoofed HTTPS scheme: must be rejected.
	rec = e.request(http.MethodPost, "/login", url.Values{"password": {testAdminPassword}, "csrf_token": {loginToken}},
		[]*http.Cookie{loginCookie}, map[string]string{"Origin": "https://example.com", "X-Forwarded-Proto": "https"}, "127.0.0.1:41000")
	if rec.Code != http.StatusForbidden {
		t.Fatalf("spoofed https Origin = %d, want 403", rec.Code)
	}
	rec = e.request(http.MethodPost, "/login", url.Values{"password": {testAdminPassword}, "csrf_token": {loginToken}},
		[]*http.Cookie{loginCookie}, map[string]string{"Origin": "http://127.0.0.1:8787", "X-Forwarded-Proto": "https"}, "127.0.0.1:41000")
	if rec.Code != http.StatusSeeOther {
		t.Fatalf("same-origin login with forwarded headers = %d", rec.Code)
	}
	session := mustResponseCookie(t, rec, sessionCookieName)
	if session.Secure {
		t.Fatal("untrusted X-Forwarded-Proto made session cookie Secure")
	}
	rec = e.get("/", session)
	if rec.Code != http.StatusOK {
		t.Fatalf("GET / = %d", rec.Code)
	}
	if rec.Header().Get("Location") != "" {
		t.Fatalf("unexpected redirect: %q", rec.Header().Get("Location"))
	}

	// Throttle key ignores untrusted X-Forwarded-For and Forwarded.
	throttle := newTestEnv(t)
	var lockCookie *http.Cookie
	var lockToken string
	lockCookie, lockToken = throttle.loginCSRF()
	wrong := url.Values{"password": {"wrong password"}, "csrf_token": {lockToken}}
	for i := 0; i < 5; i++ {
		headers := map[string]string{
			"X-Forwarded-For": fmt.Sprintf("203.0.113.%d", 10+i),
			"Forwarded":       fmt.Sprintf("for=203.0.113.%d", 10+i),
		}
		rec = throttle.request(http.MethodPost, "/login", wrong, []*http.Cookie{lockCookie}, headers, "127.0.0.1:42000")
		if rec.Code != http.StatusUnauthorized {
			t.Fatalf("wrong password attempt %d = %d, want 401", i, rec.Code)
		}
		lockCookie = mustResponseCookie(t, rec, loginCSRFCookieName)
		lockToken = extractField(t, rec.Body.String(), "csrf_token")
		wrong.Set("csrf_token", lockToken)
	}
	// Correct password is now rejected from the real peer despite a fresh XFF.
	correctValues := url.Values{"password": {testAdminPassword}, "csrf_token": {lockToken}}
	rec = throttle.request(http.MethodPost, "/login", correctValues, []*http.Cookie{lockCookie},
		map[string]string{"X-Forwarded-For": "198.51.100.200", "Forwarded": "for=198.51.100.200"}, "127.0.0.1:42000")
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("locked real peer with spoofed XFF = %d, want 401", rec.Code)
	}
	// A different real peer is not locked.
	rec = throttle.request(http.MethodPost, "/login", correctValues, []*http.Cookie{lockCookie},
		map[string]string{"X-Forwarded-For": "198.51.100.200"}, "127.0.0.2:42000")
	if rec.Code != http.StatusSeeOther {
		t.Fatalf("other real peer = %d, want 303", rec.Code)
	}

	// Trusted proxy X-Forwarded-For is honored only from configured proxy IPs.
	trusted := newTestEnv(t, withConfig(func(cfg *Config) { cfg.TrustedProxies = []string{"10.0.0.0/8"} }))
	trustCookie, trustToken := trusted.loginCSRF()
	trustWrong := url.Values{"password": {"wrong password"}, "csrf_token": {trustToken}}
	for i := 0; i < 5; i++ {
		rec = trusted.request(http.MethodPost, "/login", trustWrong, []*http.Cookie{trustCookie}, map[string]string{"X-Forwarded-For": "198.51.100.7"}, "10.1.2.3:43000")
		if rec.Code != http.StatusUnauthorized {
			t.Fatalf("trusted wrong attempt %d = %d", i, rec.Code)
		}
		trustCookie = mustResponseCookie(t, rec, loginCSRFCookieName)
		trustToken = extractField(t, rec.Body.String(), "csrf_token")
		trustWrong.Set("csrf_token", trustToken)
	}
	trustCorrect := url.Values{"password": {testAdminPassword}, "csrf_token": {trustToken}}
	rec = trusted.request(http.MethodPost, "/login", trustCorrect, []*http.Cookie{trustCookie}, map[string]string{"X-Forwarded-For": "198.51.100.7"}, "10.1.2.3:43000")
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("locked forwarded peer = %d, want 401", rec.Code)
	}
	rec = trusted.request(http.MethodPost, "/login", trustCorrect, []*http.Cookie{trustCookie}, map[string]string{"X-Forwarded-For": "198.51.100.8"}, "10.1.2.3:43000")
	if rec.Code != http.StatusSeeOther {
		t.Fatalf("different client behind trusted proxy = %d, want 303", rec.Code)
	}

	// Explicit HTTPS configuration forces Secure cookies regardless of headers.
	secure := newTestEnv(t, withHTTPS())
	rec = secure.request(http.MethodGet, "/login", nil, nil, map[string]string{"X-Forwarded-Proto": "http", "Forwarded": "proto=http"}, "127.0.0.1:44000")
	if rec.Code != http.StatusOK {
		t.Fatalf("https GET /login = %d", rec.Code)
	}
	if !mustResponseCookie(t, rec, loginCSRFCookieName).Secure {
		t.Fatal("explicit HTTPS login cookie is not Secure")
	}
	// Redirects stay relative, so forwarded scheme cannot alter them.
	rec = secure.get("/", &http.Cookie{Name: sessionCookieName, Value: "invalid"})
	if rec.Code != http.StatusSeeOther || rec.Header().Get("Location") != "/login" {
		t.Fatalf("secure unauth redirect = %d location=%q", rec.Code, rec.Header().Get("Location"))
	}
}

func TestCookiesHttpOnlySameSiteAndSecureForHTTPS(t *testing.T) {
	for _, https := range []bool{false, true} {
		name := "http"
		var options []envOption
		if https {
			name = "https"
			options = append(options, withHTTPS())
		}
		t.Run(name, func(t *testing.T) {
			e := newTestEnv(t, options...)
			rec := e.get("/login")
			loginCookie := mustResponseCookie(t, rec, loginCSRFCookieName)
			checkCookieFlags(t, "login csrf", loginCookie, https, "/login", 1, 3600)
			token := extractField(t, rec.Body.String(), "csrf_token")
			rec = e.post("/login", url.Values{"password": {testAdminPassword}, "csrf_token": {token}}, loginCookie)
			if rec.Code != http.StatusSeeOther {
				t.Fatalf("login = %d body=%s", rec.Code, truncate(rec.Body.String(), 400))
			}
			session := mustResponseCookie(t, rec, sessionCookieName)
			checkCookieFlags(t, "session", session, https, "/", 1, 12*3600)
			clearedLogin := findCookie(responseCookies(rec), loginCSRFCookieName)
			if clearedLogin != nil && clearedLogin.MaxAge >= 0 {
				t.Fatalf("login csrf cookie not cleared after login: %+v", clearedLogin)
			}
			csrf := e.csrfFor(session)

			rec = e.post("/theme", url.Values{"theme": {"system"}, "csrf_token": {csrf}}, session)
			if rec.Code != http.StatusOK && rec.Code != http.StatusSeeOther {
				t.Fatalf("theme POST = %d body=%s", rec.Code, truncate(rec.Body.String(), 400))
			}
			theme := mustResponseCookie(t, rec, themeCookieName)
			checkCookieFlags(t, "theme", theme, https, "/", 30*24*3600, 400*24*3600)

			rec = e.post("/logout", url.Values{"csrf_token": {csrf}}, session)
			if rec.Code != http.StatusSeeOther {
				t.Fatalf("logout = %d", rec.Code)
			}
			clearedSession := mustResponseCookie(t, rec, sessionCookieName)
			if clearedSession.MaxAge >= 0 {
				t.Fatalf("logout session MaxAge = %d, want < 0", clearedSession.MaxAge)
			}
			if !clearedSession.HttpOnly || clearedSession.SameSite != http.SameSiteLaxMode || clearedSession.Path != "/" || clearedSession.Secure != https {
				t.Fatalf("cleared session cookie flags = %+v", clearedSession)
			}
			if findCookie(responseCookies(rec), themeCookieName) != nil {
				t.Fatal("logout touched theme preference cookie")
			}
			for _, raw := range rec.Header().Values("Set-Cookie") {
				if strings.Contains(strings.ToLower(raw), "bll_session") && !strings.Contains(raw, "SameSite=Lax") {
					t.Fatalf("Set-Cookie missing SameSite=Lax: %s", raw)
				}
			}
		})
	}
}

func checkCookieFlags(t *testing.T, label string, cookie *http.Cookie, secure bool, path string, minAge, maxAge int) {
	t.Helper()
	if !cookie.HttpOnly {
		t.Fatalf("%s cookie is not HttpOnly: %+v", label, cookie)
	}
	if cookie.SameSite != http.SameSiteLaxMode {
		t.Fatalf("%s cookie SameSite = %v, want Lax", label, cookie.SameSite)
	}
	if cookie.Secure != secure {
		t.Fatalf("%s cookie Secure = %v, want %v", label, cookie.Secure, secure)
	}
	if cookie.Path != path {
		t.Fatalf("%s cookie Path = %q, want %q", label, cookie.Path, path)
	}
	if cookie.MaxAge < minAge || cookie.MaxAge > maxAge {
		t.Fatalf("%s cookie MaxAge = %d, want within [%d,%d]", label, cookie.MaxAge, minAge, maxAge)
	}
	if cookie.Value == "" {
		t.Fatalf("%s cookie has empty value", label)
	}
}

func TestThemePreferencePersistsAcrossReloadAndLogout(t *testing.T) {
	e := newTestEnv(t)
	session := e.login()
	csrf := e.csrfFor(session)

	for _, theme := range []string{"dark", "light", "system"} {
		rec := e.post("/theme", url.Values{"theme": {theme}, "csrf_token": {csrf}}, session)
		if rec.Code != http.StatusOK && rec.Code != http.StatusSeeOther {
			t.Fatalf("POST /theme %s = %d body=%s", theme, rec.Code, truncate(rec.Body.String(), 400))
		}
		cookie := mustResponseCookie(t, rec, themeCookieName)
		if cookie.Value != theme {
			t.Fatalf("theme cookie value = %q, want %q", cookie.Value, theme)
		}
		checkCookieFlags(t, "theme "+theme, cookie, false, "/", 30*24*3600, 400*24*3600)
		page := e.get("/", session, cookie)
		if page.Code != http.StatusOK {
			t.Fatalf("GET / with %s theme = %d", theme, page.Code)
		}
		if got := themeFromBody(t, page.Body.String()); got != theme {
			t.Fatalf("GET / data-theme = %q, want %q", got, theme)
		}
		account := e.get("/account", session, cookie)
		if got := themeFromBody(t, account.Body.String()); got != theme {
			t.Fatalf("GET /account data-theme = %q, want %q", got, theme)
		}
	}

	// HTMX theme save returns only the refreshed theme panel and cookie; the
	// selected radio must be checked so app.js can immediately apply
	// html[data-theme] (including system live OS tracking) without a reload.
	rec := e.request(http.MethodPost, "/theme", url.Values{"theme": {"light"}, "csrf_token": {csrf}}, []*http.Cookie{session},
		map[string]string{"HX-Request": "true", "Origin": "http://127.0.0.1:8787"}, "")
	if rec.Code != http.StatusOK {
		t.Fatalf("HTMX POST /theme = %d, body=%s", rec.Code, truncate(rec.Body.String(), 400))
	}
	if cookie := mustResponseCookie(t, rec, themeCookieName); cookie.Value != "light" {
		t.Fatalf("HTMX theme cookie = %q, want light", cookie.Value)
	}
	htmxTheme := rec.Body.String()
	requireContains(t, htmxTheme, `id="theme-panel"`)
	requireContains(t, htmxTheme, "Theme preference saved.")
	requireNotContains(t, htmxTheme, "<html")
	if !regexp.MustCompile(`name="theme" value="light"[^>]*\bchecked\b`).MatchString(htmxTheme) {
		t.Fatalf("HTMX theme fragment did not mark light checked: %s", truncate(htmxTheme, 800))
	}

	// Logout preserves the theme cookie, and login honors it.
	rec = e.post("/logout", url.Values{"csrf_token": {csrf}}, session, &http.Cookie{Name: themeCookieName, Value: "light"})
	if rec.Code != http.StatusSeeOther {
		t.Fatalf("logout = %d", rec.Code)
	}
	if findCookie(responseCookies(rec), themeCookieName) != nil {
		t.Fatal("logout cleared theme preference")
	}
	login := e.get("/login", &http.Cookie{Name: themeCookieName, Value: "light"})
	if got := themeFromBody(t, login.Body.String()); got != "light" {
		t.Fatalf("login honored theme = %q, want light", got)
	}
	login = e.get("/login", &http.Cookie{Name: themeCookieName, Value: "system"})
	if got := themeFromBody(t, login.Body.String()); got != "system" {
		t.Fatalf("login honored theme = %q, want system", got)
	}

	// Invalid theme POST is rejected without setting a cookie.
	session = e.login()
	csrf = e.csrfFor(session)
	for _, value := range []string{"neon", "", "DARK", "light; Path=/"} {
		rec := e.post("/theme", url.Values{"theme": {value}, "csrf_token": {csrf}}, session)
		if rec.Code != http.StatusBadRequest {
			t.Fatalf("invalid theme %q = %d, want 400", value, rec.Code)
		}
		if findCookie(responseCookies(rec), themeCookieName) != nil {
			t.Fatalf("invalid theme %q set a cookie", value)
		}
	}

	// Absent, malformed or unknown cookie values fall back to dark everywhere.
	for _, cookie := range []*http.Cookie{
		nil,
		{Name: themeCookieName, Value: "unknown-theme"},
		{Name: themeCookieName, Value: strings.Repeat("x", 4000)},
		{Name: themeCookieName, Value: ""},
	} {
		var cookies []*http.Cookie
		if cookie != nil {
			cookies = append(cookies, cookie)
		}
		page := e.get("/", append(cookies, session)...)
		if got := themeFromBody(t, page.Body.String()); got != "dark" {
			t.Fatalf("fallback server data-theme = %q, want dark", got)
		}
		loginPage := e.get("/login", cookies...)
		if got := themeFromBody(t, loginPage.Body.String()); got != "dark" {
			t.Fatalf("fallback login data-theme = %q, want dark", got)
		}
	}

	// CSS supports system following OS color-scheme changes.
	css := e.get("/static/app.css")
	requireContains(t, css.Body.String(), "prefers-color-scheme")
	requireContains(t, css.Body.String(), `[data-theme=system]`)
	requireContains(t, css.Body.String(), `[data-theme=light]`)
}

func TestDisabledActionsMatchRunningStoppedAbsentBusyState(t *testing.T) {
	e := newTestEnv(t)
	session := e.login()
	csrf := e.csrfFor(session)

	// Running: no Start; Stop and Restart enabled.
	e.broker.setStatus(true, true)
	page := e.get("/", session)
	if page.Code != http.StatusOK {
		t.Fatalf("running GET / = %d", page.Code)
	}
	assertServerActions(t, page.Body.String(), false, true, true)
	requireContains(t, page.Body.String(), "Running")

	// Stopped: Start enabled; Stop and Restart disabled.
	e.broker.setStatus(true, false)
	page = e.get("/", session)
	assertServerActions(t, page.Body.String(), true, false, false)
	requireContains(t, page.Body.String(), "Stopped")

	// Absent: no power actions at all.
	e.broker.setStatus(false, false)
	page = e.get("/", session)
	assertServerActions(t, page.Body.String(), false, false, false)
	requireContains(t, page.Body.String(), "Not installed")

	// Unavailable broker status: no power actions and useful error.
	e.broker.setStatusFailure(&broker.Error{Code: "unavailable", Message: "Docker is unavailable."})
	page = e.get("/", session)
	assertServerActions(t, page.Body.String(), false, false, false)
	requireContains(t, page.Body.String(), "Unavailable")
	requireContains(t, page.Body.String(), "Docker is unavailable.")

	// Transport failure explains the broker is unreachable.
	e.broker.setStatusFailure(nil)
	e.broker.setStatusTransport(errors.New("dial unix /run/bouloulou-dashboard/broker.sock: connect: no such file"))
	page = e.get("/", session)
	assertServerActions(t, page.Body.String(), false, false, false)
	requireContains(t, page.Body.String(), "unavailable")
	requireContains(t, page.Body.String(), "server service")

	// Stale Start request is rejected by the shared operation (broker), not
	// only hidden by the HTML disabled attribute.
	e.broker.setStatusTransport(nil)
	e.broker.setStatus(true, true)
	e.broker.resetCalls()
	rec := e.post("/server/start", url.Values{"csrf_token": {csrf}}, session)
	if rec.Code != http.StatusOK {
		t.Fatalf("stale start status = %d, body=%s", rec.Code, truncate(rec.Body.String(), 500))
	}
	requireContains(t, rec.Body.String(), "already running")
	requireNotContains(t, rec.Body.String(), "Server started")
	calls := e.broker.callList()
	if len(calls) == 0 || calls[0] != "server.start" {
		t.Fatalf("stale start broker calls = %v, want server.start first", calls)
	}
	powerCalls := 0
	for _, call := range calls {
		if call == "server.start" || call == "server.stop" || call == "server.restart" {
			powerCalls++
		}
	}
	if powerCalls != 1 {
		t.Fatalf("stale start triggered %d power calls, want 1: %v", powerCalls, calls)
	}
	if !e.broker.isRunning() {
		t.Fatal("stale start changed running state")
	}
	assertServerActions(t, rec.Body.String(), false, true, true)

	// Busy error from broker disables all conflicting power actions.
	e.broker.setOperation(func(action string) (broker.Response, error) {
		return errorResult("busy", "Another server operation is in progress."), nil
	})
	rec = e.post("/server/restart", url.Values{"csrf_token": {csrf}, "confirm": {"restart"}}, session)
	if rec.Code != http.StatusOK {
		t.Fatalf("busy restart status = %d, body=%s", rec.Code, truncate(rec.Body.String(), 500))
	}
	requireContains(t, rec.Body.String(), "Another server operation is in progress.")
	requireContains(t, rec.Body.String(), "Busy")
	requireNotContains(t, rec.Body.String(), "Server restarted")
	assertServerActions(t, rec.Body.String(), false, false, false)

	// A second in-flight power operation is rejected as busy by the shared
	// handler operation without invoking the broker twice.
	e.broker.setOperation(nil)
	e.broker.setStatus(true, true)
	entered, release := e.broker.block("server.restart")
	firstDone := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		firstDone <- e.post("/server/restart", url.Values{"csrf_token": {csrf}, "confirm": {"restart"}}, session)
	}()
	select {
	case <-entered:
	case <-time.After(3 * time.Second):
		t.Fatal("first restart did not reach broker")
	}
	second := e.post("/server/start", url.Values{"csrf_token": {csrf}}, session)
	requireContains(t, second.Body.String(), "in progress")
	assertServerActions(t, second.Body.String(), false, false, false)
	close(release)
	first := <-firstDone
	if first.Code != http.StatusOK {
		t.Fatalf("first restart status = %d", first.Code)
	}
	requireContains(t, first.Body.String(), "Server restarted")
}

func TestStopAndRestartRequireConfirmation(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setStatus(true, true)
	session := e.login()
	csrf := e.csrfFor(session)

	for _, test := range []struct {
		action  string
		confirm string
	}{
		{"stop", "stop"},
		{"restart", "restart"},
	} {
		e.broker.resetCalls()
		for _, values := range []url.Values{
			{"csrf_token": {csrf}},
			{"csrf_token": {csrf}, "confirm": {""}},
			{"csrf_token": {csrf}, "confirm": {"wrong"}},
			{"csrf_token": {csrf}, "confirm": {test.action + " "}},
		} {
			rec := e.post("/server/"+test.action, values, session)
			if rec.Code != http.StatusBadRequest {
				t.Fatalf("%s with confirm=%q = %d, want 400", test.action, values.Get("confirm"), rec.Code)
			}
			requireNotContains(t, rec.Body.String(), "Server "+test.action+" completed")
		}
		if got := e.broker.callList(); len(got) != 0 {
			t.Fatalf("unconfirmed %s reached broker: %v", test.action, got)
		}

		// No-JavaScript confirmation page.
		confirmPage := e.get("/server/"+test.action+"/confirm", session)
		if confirmPage.Code != http.StatusOK {
			t.Fatalf("GET confirm %s = %d", test.action, confirmPage.Code)
		}
		body := confirmPage.Body.String()
		requireContains(t, body, `action="/server/`+test.action+`"`)
		requireContains(t, body, `method="post"`)
		if got := extractField(t, body, "confirm"); got != test.confirm {
			t.Fatalf("confirm page hidden confirm = %q, want %q", got, test.confirm)
		}
		if got := extractField(t, body, "csrf_token"); got != csrf {
			t.Fatalf("confirm page csrf = %q, want session csrf", got)
		}
		requireContains(t, body, `href="/"`)

		// The main server page includes accessible native dialog with matching form.
		page := e.get("/", session).Body.String()
		requireContains(t, page, `<dialog`)
		requireContains(t, page, `aria-labelledby="dialog-`+test.action+`-title"`)
		requireContains(t, page, `data-dialog-open="dialog-`+test.action+`"`)
		requireContains(t, page, `name="confirm" value="`+test.confirm+`"`)
	}

	// Unauthenticated confirm pages redirect to login.
	rec := e.get("/server/stop/confirm")
	if rec.Code != http.StatusSeeOther || rec.Header().Get("Location") != "/login" {
		t.Fatalf("unauth confirm page = %d location=%q", rec.Code, rec.Header().Get("Location"))
	}

	// Valid stop executes and refreshes to the stopped state.
	rec = e.post("/server/stop", url.Values{"csrf_token": {csrf}, "confirm": {"stop"}}, session)
	if rec.Code != http.StatusOK {
		t.Fatalf("confirmed stop = %d, body=%s", rec.Code, truncate(rec.Body.String(), 500))
	}
	requireContains(t, rec.Body.String(), "Server stopped")
	assertServerActions(t, rec.Body.String(), true, false, false)
	if e.broker.isRunning() {
		t.Fatal("confirmed stop left server running")
	}

	// When stopped, the confirm page explains the action is unavailable and
	// offers no confirmation form.
	staleConfirm := e.get("/server/restart/confirm", session)
	requireContains(t, staleConfirm.Body.String(), "not running")
	requireNotContains(t, staleConfirm.Body.String(), `name="confirm"`)

	// Restart with fresh confirmation starts again.
	rec = e.post("/server/restart", url.Values{"csrf_token": {csrf}, "confirm": {"restart"}}, session)
	// Server is stopped, so the shared operation rejects stale restart safely.
	requireContains(t, rec.Body.String(), "not running")
	if e.broker.isRunning() {
		t.Fatal("stale restart started stopped server")
	}
	start := e.post("/server/start", url.Values{"csrf_token": {csrf}}, session)
	requireContains(t, start.Body.String(), "Server started")
	rec = e.post("/server/restart", url.Values{"csrf_token": {csrf}, "confirm": {"restart"}}, session)
	requireContains(t, rec.Body.String(), "Server restarted")
}

func TestLoadingSuccessErrorBusyAndUnavailableFeedback(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setStatus(true, false)
	e.broker.setLogs([]string{"[12:00:00] [Server thread/INFO]: Starting minecraft server version 1.21"})
	session := e.login()
	csrf := e.csrfFor(session)

	// Loading indications are present in forms and log refresh controls.
	page := e.get("/", session).Body.String()
	requireContains(t, page, "hx-disabled-elt")
	requireContains(t, page, "hx-indicator")
	requireContains(t, page, "htmx-indicator")
	requireContains(t, page, "Starting server")
	account := e.get("/account", session).Body.String()
	requireContains(t, account, "hx-indicator")
	requireContains(t, account, "Saving")
	logsPage := e.get("/logs", session).Body.String()
	requireContains(t, logsPage, "htmx-indicator")
	requireContains(t, logsPage, "Loading logs")
	requireContains(t, logsPage, `hx-get="/logs"`)
	requireContains(t, logsPage, `hx-select="#logs-panel"`)

	// Plain-form success renders a full page with success feedback.
	rec := e.post("/server/start", url.Values{"csrf_token": {csrf}}, session)
	if rec.Code != http.StatusOK {
		t.Fatalf("plain start = %d", rec.Code)
	}
	body := rec.Body.String()
	requireContains(t, body, "<html")
	requireContains(t, body, "Server started")
	requireContains(t, body, `role="status"`)
	assertServerActions(t, body, false, true, true)

	// HTMX success renders only the server panel fragment.
	rec = e.postHX("/server/stop", url.Values{"csrf_token": {csrf}, "confirm": {"stop"}}, session)
	if rec.Code != http.StatusOK {
		t.Fatalf("hx stop = %d", rec.Code)
	}
	fragment := rec.Body.String()
	requireContains(t, fragment, `id="server-panel"`)
	requireNotContains(t, fragment, "<html")
	requireContains(t, fragment, "Server stopped")
	requireContains(t, fragment, `role="status"`)

	// Broker error is shown as an error, never as success.
	e.broker.setOperation(func(action string) (broker.Response, error) {
		return errorResult("operation_failed", "Minecraft power action failed."), nil
	})
	rec = e.post("/server/start", url.Values{"csrf_token": {csrf}}, session)
	body = rec.Body.String()
	requireContains(t, body, "Minecraft power action failed.")
	requireContains(t, body, `role="alert"`)
	requireNotContains(t, body, "Server started")
	assertServerActions(t, body, true, false, false)

	// Timeout/offline/absent errors are distinct and useful.
	e.broker.setOperation(func(action string) (broker.Response, error) {
		return errorResult("timeout", "Docker operation timed out."), nil
	})
	rec = e.postHX("/server/start", url.Values{"csrf_token": {csrf}}, session)
	requireContains(t, rec.Body.String(), "Docker operation timed out.")
	requireNotContains(t, rec.Body.String(), "Server started")

	// Busy feedback.
	e.broker.setOperation(func(action string) (broker.Response, error) {
		return errorResult("busy", "Another server operation is in progress."), nil
	})
	rec = e.post("/server/start", url.Values{"csrf_token": {csrf}}, session)
	requireContains(t, rec.Body.String(), "Another server operation is in progress.")
	requireContains(t, rec.Body.String(), "Busy")
	requireNotContains(t, rec.Body.String(), "Server started")

	// Unavailable status and absent logs states.
	e.broker.setOperation(nil)
	e.broker.setStatusFailure(&broker.Error{Code: "unavailable", Message: "Docker is not installed."})
	body = e.get("/", session).Body.String()
	requireContains(t, body, "Unavailable")
	requireContains(t, body, "Docker is not installed.")
	assertServerActions(t, body, false, false, false)

	e.broker.setLogsFailure(&broker.Error{Code: "unavailable", Message: "Docker is unavailable."}, nil)
	body = e.get("/logs", session).Body.String()
	requireContains(t, body, "Docker is unavailable.")
	requireContains(t, body, `role="alert"`)

	e.broker.setLogs(nil)
	body = e.get("/logs", session).Body.String()
	requireContains(t, body, "No recent log output")

	// Logs are escaped and shown in a monospace terminal viewer.
	e.broker.setLogs([]string{"[12:00:01] <Steve> <script>alert(1)</script>", "second line"})
	body = e.get("/logs", session).Body.String()
	requireContains(t, body, "&lt;script&gt;alert(1)&lt;/script&gt;")
	requireNotContains(t, body, "<script>alert(1)</script>")
	requireContains(t, body, "log-viewer")

	// Transcript transport failures are unavailable states, not empty logs.
	e.broker.setLogsFailure(nil, errors.New("broker socket missing"))
	body = e.get("/logs", session).Body.String()
	requireContains(t, body, "server service")
	requireContains(t, body, `role="alert"`)
}

func TestNoFakeMetricsOrLinks(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setStatus(true, true)
	e.broker.setLogs([]string{"[12:00:00] [Server thread/INFO]: Done (1.234s)!"})
	session := e.login()

	pages := map[string]string{}
	for _, target := range []string{"/", "/logs", "/account", "/server/stop/confirm", "/server/restart/confirm"} {
		rec := e.get(target, session)
		if rec.Code != http.StatusOK {
			t.Fatalf("GET %s = %d", target, rec.Code)
		}
		pages[target] = rec.Body.String()
	}
	pages["/login"] = e.get("/login").Body.String()

	forbiddenText := []*regexp.Regexp{
		regexp.MustCompile(`(?i)\bTPS\b`),
		regexp.MustCompile(`(?i)\buptime\b`),
		regexp.MustCompile(`(?i)players?\s+online`),
		regexp.MustCompile(`(?i)\b\d+\s*/\s*\d+\s*players?\b`),
		regexp.MustCompile(`(?i)\bCPU\b`),
		regexp.MustCompile(`(?i)\bRAM\b`),
		regexp.MustCompile(`(?i)coming soon`),
		regexp.MustCompile(`(?i)placeholder`),
		regexp.MustCompile(`(?i)\bTODO\b`),
	}
	linkPattern := regexp.MustCompile(`\s(?:href|action|src)="([^"]*)"`)
	allowed := map[string]bool{
		"/": true, "/logs": true, "/account": true, "/console": true, "/players": true, "/backups": true, "/bot": true, "/settings": true, "/settings/validate": true, "/settings/apply": true, "/login": true,
		"/logout": true, "/password": true, "/theme": true,
		"/server/start": true, "/server/stop": true, "/server/restart": true,
		"/server/stop/confirm": true, "/server/restart/confirm": true,
		"/static/app.css": true, "/static/app.js": true,
		"#main-content": true,
	}
	for target, body := range pages {
		for _, pattern := range forbiddenText {
			if match := pattern.FindString(body); match != "" {
				t.Fatalf("page %s contains forbidden fake metric/text %q", target, match)
			}
		}
		requireNotContains(t, body, `href="#"`)
		requireNotContains(t, body, "javascript:")
		for _, match := range linkPattern.FindAllStringSubmatch(body, -1) {
			ref := match[1]
			if strings.HasPrefix(ref, "/static/") {
				continue
			}
			if strings.HasPrefix(ref, "/login?") || strings.HasPrefix(ref, "/account?") {
				continue
			}
			if !allowed[ref] {
				t.Fatalf("page %s has unexpected or dead link/action %q", target, ref)
			}
		}
		if target != "/login" {
			for _, label := range []string{"Server", "Logs", "Console", "Account"} {
				requireContains(t, body, ">"+label+"<")
			}
			requireNotContains(t, body, "BlueMap")
		}
	}

	// Every GET link resolves (no dead navigation), including static assets.
	for _, target := range []string{"/", "/logs", "/console", "/players", "/backups", "/bot", "/settings", "/account", "/server/stop/confirm", "/server/restart/confirm", "/static/app.css", "/static/app.js", "/static/htmx.min.js"} {
		rec := e.get(target, session)
		if rec.Code >= 400 {
			t.Fatalf("GET link %s = %d", target, rec.Code)
		}
	}
	// Login page has no authenticated navigation.
	loginBody := pages["/login"]
	requireNotContains(t, loginBody, `href="/logs"`)
	requireNotContains(t, loginBody, `href="/account"`)
}

func TestAssetsAreEmbeddedAndAccessibleWithoutCDN(t *testing.T) {
	e := newTestEnv(t)

	assets := []struct {
		path        string
		contentType string
		markers     []string
	}{
		{"/static/app.css", "text/css", []string{":root", "--color-bg", ".bg-surface"}},
		{"/static/app.js", "javascript", []string{"dialog", "showModal"}},
		{"/static/htmx.min.js", "javascript", []string{"htmx"}},
		{"/static/icons/server.svg", "image/svg+xml", []string{"<svg", "currentColor"}},
		{"/static/icons/play.svg", "image/svg+xml", []string{"<svg"}},
		{"/static/icons/square.svg", "image/svg+xml", []string{"<svg"}},
		{"/static/icons/rotate-cw.svg", "image/svg+xml", []string{"<svg"}},
		{"/static/vendor/HTMX-LICENSE", "text/plain", []string{"BSD"}},
		{"/static/icons/LICENSE", "text/plain", []string{"ISC"}},
	}
	for _, asset := range assets {
		rec := e.get(asset.path)
		if rec.Code != http.StatusOK {
			t.Fatalf("GET %s = %d", asset.path, rec.Code)
		}
		if contentType := rec.Header().Get("Content-Type"); !strings.Contains(contentType, asset.contentType) {
			t.Fatalf("GET %s Content-Type = %q, want %q", asset.path, contentType, asset.contentType)
		}
		cache := rec.Header().Get("Cache-Control")
		if cache == "" || !strings.Contains(cache, "max-age") {
			t.Fatalf("GET %s Cache-Control = %q, want bounded max-age", asset.path, cache)
		}
		if rec.Body.Len() < 20 {
			t.Fatalf("GET %s unexpectedly small (%d bytes)", asset.path, rec.Body.Len())
		}
		for _, marker := range asset.markers {
			requireContains(t, rec.Body.String(), marker)
		}
	}
	if rec := e.get("/static/htmx.min.js"); rec.Body.Len() < 20_000 {
		t.Fatalf("vendored htmx.min.js suspiciously small: %d bytes", rec.Body.Len())
	}
	if rec := e.get("/static/app.css"); rec.Body.Len() < 2_000 {
		t.Fatalf("compiled app.css suspiciously small: %d bytes", rec.Body.Len())
	}
	for _, missing := range []string{"/static/nope.css", "/static/../handlers.go", "/static/icons/../app.js", "/static/"} {
		if rec := e.get(missing); rec.Code == http.StatusOK {
			t.Fatalf("GET %s unexpectedly succeeded", missing)
		}
	}

	// Rendered pages only reference local assets, never a CDN or remote URL.
	e.broker.setStatus(true, true)
	session := e.login()
	for _, pageInfo := range []struct {
		target string
		cookie *http.Cookie
	}{{"/login", nil}, {"/", session}, {"/logs", session}, {"/account", session}, {"/server/stop/confirm", session}} {
		var cookies []*http.Cookie
		if pageInfo.cookie != nil {
			cookies = append(cookies, pageInfo.cookie)
		}
		body := e.get(pageInfo.target, cookies...).Body.String()
		requireContains(t, body, `href="/static/app.css"`)
		requireContains(t, body, `src="/static/app.js"`)
		requireContains(t, body, `src="/static/htmx.min.js"`)
		requireNotContains(t, body, "http://")
		requireNotContains(t, body, "https://")
		requireNotContains(t, body, "<script>")
		if strings.Contains(body, "style=") {
			t.Fatalf("page %s uses inline style attribute", pageInfo.target)
		}
		for _, banned := range []string{"cdn", "unpkg", "jsdelivr", "googleapis", "cdnjs"} {
			if strings.Contains(strings.ToLower(body), banned) {
				t.Fatalf("page %s references %q", pageInfo.target, banned)
			}
		}
	}
	css := e.get("/static/app.css").Body.String()
	requireNotContains(t, css, "http://")
	requireNotContains(t, css, "https://")
	requireNotContains(t, css, "@import url")
	// Security headers on HTML and assets.
	rec := e.get("/login")
	if rec.Header().Get("X-Content-Type-Options") != "nosniff" {
		t.Fatalf("X-Content-Type-Options = %q", rec.Header().Get("X-Content-Type-Options"))
	}
	if csp := rec.Header().Get("Content-Security-Policy"); !strings.Contains(csp, "default-src 'self'") || !strings.Contains(csp, "frame-ancestors 'none'") {
		t.Fatalf("Content-Security-Policy = %q", csp)
	}
}

func TestSemanticTokensAndLucideLicenseIncluded(t *testing.T) {
	e := newTestEnv(t)
	css := strings.ToLower(e.get("/static/app.css").Body.String())
	for _, token := range []string{
		"--color-bg", "--color-surface", "--color-border", "--color-text", "--color-muted", "--color-accent",
		"--color-focus", "--color-warning", "--color-danger", "--color-success",
	} {
		requireContains(t, css, token)
	}
	for _, palette := range []string{
		"#0e1210", "#171d1a", "#28352e", "#e8eee9", "#aebdb2", "#69c991",
		"#f5f7f4", "#ffffff", "#d6dfd8", "#17241c", "#506158", "#11643c",
	} {
		requireContains(t, css, palette)
	}
	requireContains(t, css, "prefers-color-scheme")
	requireContains(t, css, "data-theme=system")
	requireContains(t, css, "data-theme=light")
	requireContains(t, css, "focus-visible")
	for _, statusClass := range []string{
		".status-running", ".status-stopped", ".status-absent", ".status-unavailable", ".status-busy",
	} {
		requireContains(t, css, statusClass)
	}

	// Templates contain no raw colors, no default Tailwind palette colors and
	// no inline styles; they reference semantic token utilities instead.
	entries, err := os.ReadDir("templates")
	if err != nil {
		t.Fatalf("read templates: %v", err)
	}
	if len(entries) == 0 {
		t.Fatal("no embedded template files")
	}
	hexPattern := regexp.MustCompile(`#[0-9a-fA-F]{3,8}\b`)
	rawPalette := regexp.MustCompile(`\b(?:bg|text|border|ring|outline)-(?:red|blue|green|gray|slate|zinc|neutral|stone|amber|yellow|emerald|teal|cyan|sky|indigo|violet|purple|fuchsia|pink|rose)-\d{2,3}\b`)
	iconRefPattern := regexp.MustCompile(`\{\{\s*icon\s+"([^"]+)"\s*\}\}`)
	allTemplateText := strings.Builder{}
	referencedIcons := map[string]bool{}
	semanticUtilityFound := false
	for _, entry := range entries {
		if entry.IsDir() || !strings.HasSuffix(entry.Name(), ".html") {
			continue
		}
		data, err := os.ReadFile(filepath.Join("templates", entry.Name()))
		if err != nil {
			t.Fatalf("read template %s: %v", entry.Name(), err)
		}
		text := string(data)
		allTemplateText.WriteString(text)
		if match := hexPattern.FindString(text); match != "" {
			t.Fatalf("template %s contains raw hex color %q", entry.Name(), match)
		}
		if match := rawPalette.FindString(text); match != "" {
			t.Fatalf("template %s uses raw Tailwind palette class %q", entry.Name(), match)
		}
		if strings.Contains(text, "style=") {
			t.Fatalf("template %s contains inline style attribute", entry.Name())
		}
		if strings.Contains(text, "cdn") || strings.Contains(text, "http://") || strings.Contains(text, "https://") {
			t.Fatalf("template %s references a remote URL or CDN", entry.Name())
		}
		for _, utility := range []string{"bg-surface", "text-muted", "border-border", "bg-accent", "text-text"} {
			if strings.Contains(text, utility) {
				semanticUtilityFound = true
			}
		}
		for _, match := range iconRefPattern.FindAllStringSubmatch(text, -1) {
			referencedIcons[match[1]] = true
		}
	}
	if !semanticUtilityFound {
		t.Fatal("templates do not use semantic token utilities")
	}
	if len(referencedIcons) == 0 {
		t.Fatal("templates do not reference any Lucide icon")
	}
	if len(referencedIcons) > 40 {
		t.Fatalf("Lucide subset too large: %d icons", len(referencedIcons))
	}
	// Every referenced icon is a real embedded Lucide SVG with a consistent size.
	for name := range referencedIcons {
		rec := e.get("/static/icons/" + name + ".svg")
		if rec.Code != http.StatusOK {
			t.Fatalf("referenced icon %q is not embedded: status %d", name, rec.Code)
		}
		svg := rec.Body.String()
		requireContains(t, svg, "<svg")
		requireContains(t, svg, `viewBox="0 0 24 24"`)
		requireContains(t, svg, `currentColor`)
	}
	// Inline SVGs use a consistent 16px size and are hidden from screen readers.
	page := e.get("/login").Body.String()
	if strings.Contains(page, "<svg") {
		requireContains(t, page, `aria-hidden="true"`)
	}
	icons, err := os.ReadDir("static/icons")
	if err != nil {
		t.Fatalf("read icon dir: %v", err)
	}
	iconCount := 0
	for _, entry := range icons {
		if !entry.IsDir() && strings.HasSuffix(entry.Name(), ".svg") {
			iconCount++
		}
	}
	if iconCount > 40 {
		t.Fatalf("committed icon subset too large: %d", iconCount)
	}
	// License notices are served and retained.
	lucideLicense := e.get("/static/icons/LICENSE").Body.String()
	requireContains(t, lucideLicense, "ISC License")
	requireContains(t, lucideLicense, "Lucide")
	htmxLicense := e.get("/static/vendor/HTMX-LICENSE").Body.String()
	requireContains(t, htmxLicense, "BSD")
	requireContains(t, strings.ToLower(htmxLicense), "htmx")
}

func TestPolishedControlsFollowThemeTokens(t *testing.T) {
	e := newTestEnv(t)
	css := e.get("/static/app.css").Body.String()
	for _, declaration := range []string{
		"--ui-bg: var(--color-bg)",
		"--ui-surface: var(--color-surface)",
		"--ui-line-strong: var(--color-control-border)",
		"--ui-danger: var(--color-danger)",
		".btn:active:not(:disabled)",
		".input:user-invalid",
	} {
		requireContains(t, css, declaration)
	}
}

func TestHTMXClientContractsAndCSP(t *testing.T) {
	e := newTestEnv(t)
	rec := e.get("/login")
	body := rec.Body.String()
	csp := rec.Header().Get("Content-Security-Policy")
	requireContains(t, csp, "style-src 'self'")
	requireContains(t, csp, "script-src 'self'")
	requireNotContains(t, csp, "unsafe-inline")
	requireNotContains(t, body, "<style")
	metaPattern := regexp.MustCompile(`(?is)<meta[^>]+name="htmx-config"[^>]+content='\{[^']*"includeIndicatorStyles"\s*:\s*false[^']*\}'`)
	if !metaPattern.MatchString(body) {
		t.Fatalf("missing htmx-config meta disabling inline indicator styles: %s", truncate(body, 1000))
	}
	metaIndex := strings.Index(body, `name="htmx-config"`)
	htmxIndex := strings.Index(body, `src="/static/htmx.min.js"`)
	if metaIndex < 0 || htmxIndex < 0 || metaIndex > htmxIndex {
		t.Fatalf("htmx-config meta must appear before htmx script: meta=%d script=%d", metaIndex, htmxIndex)
	}
	css := e.get("/static/app.css").Body.String()
	for _, selector := range []string{".htmx-indicator", ".htmx-request .htmx-indicator"} {
		requireContains(t, css, selector)
	}
	js := e.get("/static/app.js").Body.String()
	for _, want := range []string{
		"includeIndicatorStyles = false",
		`"htmx:afterSwap"`,
		`"htmx:afterRequest"`,
		`"htmx:responseError"`,
		`"htmx:sendError"`,
		`"htmx:timeout"`,
		"event.detail.successful",
		"isConnected",
		"document.documentElement.dataset.theme",
		`input[name="theme"]:checked`,
		"data-htmx-error",
		"focusElement",
		"if (!successful)",
		"dialog._opener = null",
		"dialog.close()",
		"textContent",
	} {
		requireContains(t, js, want)
	}
	requireNotContains(t, js, "insertAdjacentHTML")
	requireNotContains(t, js, "innerHTML")
	requireNotContains(t, js, "<style")
	htmx := e.get("/static/htmx.min.js").Body.String()
	requireContains(t, htmx, "includeIndicatorStyles!==false")
}

func TestHTMXErrorResponsesAndCSRFRotationFailClosed(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setStatus(true, false)
	session := e.login()
	csrf := e.csrfFor(session)

	// HTMX confirmation/CSRF failures return visible error fragments and never
	// reach the broker.
	for _, tc := range []struct {
		name   string
		target string
		values url.Values
		code   int
	}{
		{"missing confirm", "/server/stop", url.Values{"csrf_token": {csrf}}, http.StatusBadRequest},
		{"wrong csrf", "/server/start", url.Values{"csrf_token": {"stale"}}, http.StatusForbidden},
	} {
		e.broker.resetCalls()
		rec := e.request(http.MethodPost, tc.target, tc.values, []*http.Cookie{session},
			map[string]string{"HX-Request": "true", "Origin": "http://127.0.0.1:8787"}, "")
		if rec.Code != tc.code {
			t.Fatalf("HTMX %s = %d, want %d; body=%s", tc.name, rec.Code, tc.code, truncate(rec.Body.String(), 500))
		}
		requireContains(t, rec.Body.String(), `role="alert"`)
		requireNotContains(t, rec.Body.String(), "<html")
		if got := e.broker.callList(); len(got) != 0 {
			t.Fatalf("HTMX %s reached broker: %v", tc.name, got)
		}
	}

	// Rotate the session in one tab: the new page carries the new hidden CSRF
	// token, the old token still fails closed, and the new token works.
	oldToken := csrf
	loginCookie, loginToken := e.loginCSRF()
	rec := e.request(http.MethodPost, "/login", url.Values{"password": {testAdminPassword}, "csrf_token": {loginToken}},
		[]*http.Cookie{loginCookie, session}, map[string]string{"Origin": "http://127.0.0.1:8787"}, "")
	if rec.Code != http.StatusSeeOther {
		t.Fatalf("rotating login = %d, body=%s", rec.Code, truncate(rec.Body.String(), 400))
	}
	rotated := mustResponseCookie(t, rec, sessionCookieName)
	if rotated.Value == session.Value {
		t.Fatal("login did not rotate session")
	}
	rotatedCSRF := e.csrfFor(rotated)
	page := e.get("/", rotated)
	if got := extractField(t, page.Body.String(), "csrf_token"); got != rotatedCSRF {
		t.Fatalf("rotated page hidden csrf = %q, want new session token", got)
	}
	if oldToken == rotatedCSRF {
		t.Fatal("rotation reused CSRF token")
	}
	e.broker.resetCalls()
	rec = e.request(http.MethodPost, "/server/start", url.Values{"csrf_token": {oldToken}}, []*http.Cookie{rotated},
		map[string]string{"HX-Request": "true", "Origin": "http://127.0.0.1:8787"}, "")
	if rec.Code != http.StatusForbidden {
		t.Fatalf("old CSRF token with rotated session = %d, want 403", rec.Code)
	}
	requireContains(t, rec.Body.String(), `role="alert"`)
	requireNotContains(t, rec.Body.String(), "Server started")
	if got := e.broker.callList(); len(got) != 0 {
		t.Fatalf("stale CSRF token reached broker: %v", got)
	}
	rec = e.request(http.MethodPost, "/server/start", url.Values{"csrf_token": {rotatedCSRF}}, []*http.Cookie{rotated},
		map[string]string{"HX-Request": "true", "Origin": "http://127.0.0.1:8787"}, "")
	if rec.Code != http.StatusOK {
		t.Fatalf("new CSRF token with rotated session = %d, body=%s", rec.Code, truncate(rec.Body.String(), 500))
	}
	requireContains(t, rec.Body.String(), "Server started")
}

func TestTrustedProxyMultiHopXFFAndMalformedEntries(t *testing.T) {
	e := newTestEnv(t, withConfig(func(cfg *Config) {
		cfg.TrustedProxies = []string{"10.0.0.0/8", "192.168.0.0/16", "2001:db8:ffff::/48"}
	}))
	h := e.handler.(*Handler)
	cases := []struct {
		name   string
		remote string
		xff    []string
		want   string
	}{
		{"multi-hop spoof", "10.1.2.3:1234", []string{"203.0.113.9, 198.51.100.7, 10.2.3.4"}, "198.51.100.7"},
		{"multiple headers keep chain order", "10.1.2.3:1234", []string{"203.0.113.9, 198.51.100.50", "10.9.9.9, 198.51.100.60"}, "198.51.100.60"},
		{"all trusted returns leftmost", "10.1.2.3:1234", []string{"10.4.5.6, 192.168.1.2"}, "10.4.5.6"},
		{"malformed entries ignored", "10.1.2.3:1234", []string{"not-an-ip, 198.51.100.7, ???, 10.2.3.4"}, "198.51.100.7"},
		{"all malformed falls back to remote", "10.1.2.3:1234", []string{"broken, ???"}, "10.1.2.3"},
		{"quoted port and IPv6 entries", "10.1.2.3:1234", []string{`"198.51.100.8:5555", [2001:db8::1]:443, 10.2.3.4`}, "2001:db8::1"},
		{"untrusted peer ignores header", "203.0.113.5:5555", []string{"198.51.100.7"}, "203.0.113.5"},
	}
	for _, tc := range cases {
		req := httptest.NewRequest(http.MethodGet, "/", nil)
		req.RemoteAddr = tc.remote
		for _, header := range tc.xff {
			req.Header.Add("X-Forwarded-For", header)
		}
		if got := h.peerAddress(req); got != tc.want {
			t.Fatalf("%s peerAddress = %q, want %q", tc.name, got, tc.want)
		}
	}

	// HTTP boundary: the rightmost untrusted hop is the client; spoofed
	// leftmost hops cannot evade the login throttle behind a trusted proxy.
	throttle := newTestEnv(t, withConfig(func(cfg *Config) {
		cfg.TrustedProxies = []string{"10.0.0.0/8"}
	}))
	cookie, token := throttle.loginCSRF()
	wrong := url.Values{"password": {"wrong password"}, "csrf_token": {token}}
	for i := 0; i < 5; i++ {
		rec := throttle.request(http.MethodPost, "/login", wrong, []*http.Cookie{cookie},
			map[string]string{"X-Forwarded-For": fmt.Sprintf("203.0.113.%d, 198.51.100.20, 10.9.8.7", 10+i)}, "10.1.2.3:43000")
		if rec.Code != http.StatusUnauthorized {
			t.Fatalf("multi-hop wrong password attempt %d = %d, want 401", i, rec.Code)
		}
		cookie = mustResponseCookie(t, rec, loginCSRFCookieName)
		token = extractField(t, rec.Body.String(), "csrf_token")
		wrong.Set("csrf_token", token)
	}
	correct := url.Values{"password": {testAdminPassword}, "csrf_token": {token}}
	rec := throttle.request(http.MethodPost, "/login", correct, []*http.Cookie{cookie},
		map[string]string{"X-Forwarded-For": "203.0.113.99, 198.51.100.20, 10.9.8.7"}, "10.1.2.3:43000")
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("locked client with spoofed leftmost hop = %d, want 401", rec.Code)
	}
	rec = throttle.request(http.MethodPost, "/login", correct, []*http.Cookie{cookie},
		map[string]string{"X-Forwarded-For": "203.0.113.99, 198.51.100.21, 10.9.8.7"}, "10.1.2.3:43000")
	if rec.Code != http.StatusSeeOther {
		t.Fatalf("different client behind multi-hop proxy = %d, want 303", rec.Code)
	}
}

func TestLongPowerActionUsesFreshRefreshContexts(t *testing.T) {
	oldPower, oldStatus, oldLogs := powerTimeout, statusTimeout, logsTimeout
	powerTimeout = 60 * time.Millisecond
	t.Cleanup(func() {
		powerTimeout, statusTimeout, logsTimeout = oldPower, oldStatus, oldLogs
	})
	for _, tc := range []struct {
		name   string
		result func() (broker.Response, error)
		want   string
	}{
		{
			name: "success after action context exhaustion",
			result: func() (broker.Response, error) {
				time.Sleep(90 * time.Millisecond)
				return okResult(map[string]any{"running": true}), nil
			},
			want: "Server started",
		},
		{
			name: "timeout error still refreshes status",
			result: func() (broker.Response, error) {
				time.Sleep(90 * time.Millisecond)
				return broker.Response{}, context.DeadlineExceeded
			},
			want: "timed out",
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			e := newTestEnv(t)
			e.broker.setStatus(true, false)
			e.broker.setLogs([]string{"fresh log after action"})
			session := e.login()
			csrf := e.csrfFor(session)
			e.broker.setOperation(func(action string) (broker.Response, error) {
				if action != "server.start" {
					return errorResult("bad_request", "unexpected action "+action), nil
				}
				result, err := tc.result()
				e.broker.setStatus(true, true)
				return result, err
			})
			rec := e.request(http.MethodPost, "/server/start", url.Values{"csrf_token": {csrf}}, []*http.Cookie{session},
				map[string]string{"HX-Request": "true", "Origin": "http://127.0.0.1:8787"}, "")
			if rec.Code != http.StatusOK {
				t.Fatalf("long action = %d, body=%s", rec.Code, truncate(rec.Body.String(), 600))
			}
			body := rec.Body.String()
			requireContains(t, body, tc.want)
			requireContains(t, body, "Running")
			requireNotContains(t, body, "Unavailable")
			requireContains(t, body, "fresh log after action")
		})
	}
}

func TestOriginNormalizationAndLoopbackHostAllowlist(t *testing.T) {
	for _, tc := range []struct {
		raw  string
		want string
	}{
		{"http://Example.COM:80", "http://example.com"},
		{"https://Example.COM:443/", "https://example.com"},
		{"http://[::1]:80", "http://[::1]"},
		{"https://[2001:db8::1]:443", "https://[2001:db8::1]"},
		{"https://example.com:8443", "https://example.com:8443"},
		{"http://example.com", "http://example.com"},
	} {
		if got := normalizeOrigin(tc.raw); got != tc.want {
			t.Fatalf("normalizeOrigin(%q) = %q, want %q", tc.raw, got, tc.want)
		}
	}

	e := newTestEnv(t)
	loginCookie, loginToken := e.loginCSRF()
	loginValues := url.Values{"password": {testAdminPassword}, "csrf_token": {loginToken}}
	for _, tc := range []struct {
		name   string
		host   string
		origin string
		want   int
	}{
		{"ipv4 loopback", "127.0.0.1:8787", "http://127.0.0.1:8787", http.StatusSeeOther},
		{"localhost", "localhost:8787", "http://localhost:8787", http.StatusSeeOther},
		{"localhost no port", "localhost", "http://localhost", http.StatusSeeOther},
		{"ipv6 loopback", "[::1]:8787", "http://[::1]:8787", http.StatusSeeOther},
		{"127/8 loopback", "127.8.9.10:8787", "http://127.8.9.10:8787", http.StatusSeeOther},
		{"rebind host", "evil.example:8787", "http://evil.example:8787", http.StatusForbidden},
		{"localhost suffix", "localhost.evil.example", "http://localhost.evil.example", http.StatusForbidden},
		{"untrusted origin", "127.0.0.1:8787", "http://evil.example", http.StatusForbidden},
		{"wrong port origin", "127.0.0.1:8787", "http://127.0.0.1:9999", http.StatusForbidden},
		{"no origin untrusted host", "evil.example", "", http.StatusForbidden},
	} {
		headers := map[string]string{"Host": tc.host}
		if tc.origin != "" {
			headers["Origin"] = tc.origin
		}
		rec := e.request(http.MethodPost, "/login", loginValues, []*http.Cookie{loginCookie}, headers, "")
		if rec.Code != tc.want {
			t.Fatalf("%s (Host=%q Origin=%q) = %d, want %d; body=%s", tc.name, tc.host, tc.origin, rec.Code, tc.want, truncate(rec.Body.String(), 400))
		}
	}

	// Explicit ExternalOrigin is normalized for default ports and stays exact
	// for other origins, independent of Host.
	ext := newTestEnv(t, withConfig(func(cfg *Config) { cfg.ExternalOrigin = "http://mc.example.test:80" }))
	extCookie, extToken := ext.loginCSRF()
	extValues := url.Values{"password": {testAdminPassword}, "csrf_token": {extToken}}
	for _, tc := range []struct {
		name   string
		origin string
		want   int
	}{
		{"explicit origin default port stripped", "http://mc.example.test", http.StatusSeeOther},
		{"explicit origin includes default port", "http://mc.example.test:80", http.StatusSeeOther},
		{"explicit origin scheme mismatch", "https://mc.example.test", http.StatusForbidden},
		{"explicit origin port mismatch", "http://mc.example.test:8080", http.StatusForbidden},
	} {
		rec := ext.request(http.MethodPost, "/login", extValues, []*http.Cookie{extCookie},
			map[string]string{"Host": "unrelated.example", "Origin": tc.origin}, "")
		if rec.Code != tc.want {
			t.Fatalf("%s origin=%q = %d, want %d; body=%s", tc.name, tc.origin, rec.Code, tc.want, truncate(rec.Body.String(), 400))
		}
	}
}

func TestConfigValidateAndInvalidHandlerFailsClosed(t *testing.T) {
	invalid := []Config{
		{HTTPS: true},
		{HTTPS: true, ExternalOrigin: "https://mc.example.test"},
		{HTTPS: true, ExternalOrigin: "http://mc.example.test", TrustedProxies: []string{"10.0.0.0/8"}},
		{HTTPS: true, ExternalOrigin: "https://mc.example.test", TrustedProxies: []string{"not-a-cidr"}},
		{HTTPS: true, ExternalOrigin: "https://mc.example.test/path", TrustedProxies: []string{"10.0.0.0/8"}},
		{ExternalOrigin: "https://mc.example.test"},
		{TrustedProxies: []string{"bad"}},
	}
	for i, cfg := range invalid {
		if err := cfg.Validate(); err == nil {
			t.Errorf("invalid Config case %d unexpectedly valid: %+v", i, cfg)
		}
	}
	valid := []Config{
		{},
		{ExternalOrigin: "http://mc.example.test:80"},
		{ExternalOrigin: "http://mc.example.test", TrustedProxies: []string{"10.0.0.0/8", "127.0.0.1"}},
		{HTTPS: true, ExternalOrigin: "https://mc.example.test:443", TrustedProxies: []string{"10.0.0.0/8"}},
	}
	for i, cfg := range valid {
		if err := cfg.Validate(); err != nil {
			t.Errorf("valid Config case %d rejected: %v", i, err)
		}
	}

	store, err := auth.Open(filepath.Join(t.TempDir(), "dashboard.db"))
	if err != nil {
		t.Fatalf("auth.Open: %v", err)
	}
	t.Cleanup(func() { _ = store.Close() })
	if err := store.Bootstrap([]byte(testAdminPassword)); err != nil {
		t.Fatalf("Bootstrap: %v", err)
	}
	badCfg := Config{HTTPS: true}
	fb := newFakeBroker()
	handlers := map[string]http.Handler{
		"newHandler": newHandler(store, fb, badCfg),
		"New":        New(store, *broker.New(filepath.Join(t.TempDir(), "broker.sock")), badCfg),
	}
	for name, handler := range handlers {
		rec := httptest.NewRecorder()
		handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/login", nil))
		if rec.Code != http.StatusInternalServerError {
			t.Fatalf("%s invalid config GET /login = %d, want 500; body=%s", name, rec.Code, truncate(rec.Body.String(), 400))
		}
		requireNotContains(t, rec.Body.String(), "Sign in")
		requireNotContains(t, rec.Body.String(), "<form")
	}
	if got := fb.callList(); len(got) != 0 {
		t.Fatalf("invalid config handler reached broker: %v", got)
	}
}

func TestRealBrokerClientIntegrationOverUnixSocket(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("AF_UNIX socket fixture cannot run on Windows")
	}
	socketDir, err := os.MkdirTemp("/tmp", "bllsock")
	if err != nil {
		t.Skipf("cannot create short socket directory: %v", err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(socketDir) })
	socketPath := filepath.Join(socketDir, "broker.sock")
	listener, err := net.Listen("unix", socketPath)
	if err != nil {
		t.Skipf("AF_UNIX unavailable: %v", err)
	}
	var mu sync.Mutex
	running := false
	serverDone := make(chan struct{})
	go func() {
		defer close(serverDone)
		for {
			conn, err := listener.Accept()
			if err != nil {
				return
			}
			go func(conn net.Conn) {
				defer conn.Close()
				decoder := json.NewDecoder(conn)
				var request struct {
					Version int            `json:"version"`
					Action  string         `json:"action"`
					Args    map[string]any `json:"args"`
				}
				if err := decoder.Decode(&request); err != nil {
					return
				}
				mu.Lock()
				var response broker.Response
				switch request.Action {
				case "server.status":
					response = okResult(map[string]any{"installed": true, "running": running})
				case "server.logs_recent":
					response = okResult(map[string]any{"lines": []any{"[12:00:00] INFO fixture log line"}})
				case "server.start":
					running = true
					response = okResult(map[string]any{"running": running})
				case "server.stop", "server.restart":
					response = errorResult("unavailable", "unexpected action in fixture")
				default:
					response = errorResult("bad_request", "Unknown action.")
				}
				mu.Unlock()
				_ = json.NewEncoder(conn).Encode(response)
			}(conn)
		}
	}()
	t.Cleanup(func() {
		_ = listener.Close()
		select {
		case <-serverDone:
		case <-time.After(2 * time.Second):
		}
	})

	cfg := Config{}
	store, err := auth.Open(filepath.Join(t.TempDir(), "dashboard.db"))
	if err != nil {
		t.Fatalf("auth.Open: %v", err)
	}
	t.Cleanup(func() { _ = store.Close() })
	if err := store.Bootstrap([]byte(testAdminPassword)); err != nil {
		t.Fatalf("Bootstrap: %v", err)
	}
	env := &testEnv{t: t, store: store, cfg: cfg, handler: New(store, *broker.New(socketPath), cfg)}
	session := env.login()

	page := env.get("/", session)
	if page.Code != http.StatusOK {
		t.Fatalf("GET / over real broker = %d body=%s", page.Code, truncate(page.Body.String(), 600))
	}
	requireContains(t, page.Body.String(), "Stopped")
	requireContains(t, page.Body.String(), "fixture log line")
	assertServerActions(t, page.Body.String(), true, false, false)

	csrf := env.csrfFor(session)
	rec := env.post("/server/start", url.Values{"csrf_token": {csrf}}, session)
	if rec.Code != http.StatusOK {
		t.Fatalf("POST start over real broker = %d", rec.Code)
	}
	requireContains(t, rec.Body.String(), "Server started")
	assertServerActions(t, rec.Body.String(), false, true, true)
	page = env.get("/", session)
	requireContains(t, page.Body.String(), "Running")
}
