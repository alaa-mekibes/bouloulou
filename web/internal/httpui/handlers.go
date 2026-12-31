package httpui

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/base64"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"

	"bouloulou/web/internal/auth"
	"bouloulou/web/internal/broker"
)

const (
	sessionCookieName   = "bll_session"
	themeCookieName     = "bll_theme"
	loginCSRFCookieName = "bll_login_csrf"

	sessionCookieMaxAge = 12 * 60 * 60
	themeCookieMaxAge   = 365 * 24 * 60 * 60
	loginCSRFCookieAge  = 60 * 60

	maxLoginBody    = 8 * 1024
	maxPasswordBody = 8 * 1024
	maxSmallBody    = 4 * 1024
	maxPasswordLen  = 1024

	recentLogLines = 20
	fullLogLines   = 100
	recentLogLabel = "Recent Minecraft logs"

	defaultTheme = "dark"
)

var (
	statusTimeout = 10 * time.Second
	logsTimeout   = 10 * time.Second
	powerTimeout  = 135 * time.Second
)

// Config controls explicit HTTPS mode, external origin validation and trusted
// reverse proxies. HTTPS is never inferred from forwarded headers.
type Config struct {
	// HTTPS marks the dashboard as served over HTTPS through a trusted reverse
	// proxy. It makes cookies Secure and makes the expected origin use https.
	HTTPS bool
	// ExternalOrigin is the browser-facing origin, for example
	// https://mc.example.com. It is compared with Origin/Referer headers.
	ExternalOrigin string
	// TrustedProxies lists IP addresses or CIDRs whose X-Forwarded-For header
	// is honored for login throttling. It never enables HTTPS.
	TrustedProxies []string
}

// Validate checks configuration values supplied by the CLI or library callers.
func (c Config) Validate() error {
	if c.HTTPS && c.ExternalOrigin == "" {
		return errors.New("HTTPS mode requires an external https origin")
	}
	if c.ExternalOrigin != "" {
		normalized := normalizeOrigin(c.ExternalOrigin)
		if normalized == "" {
			return errors.New("external origin must be an http(s) origin without path, query, fragment or credentials")
		}
		u, err := url.Parse(c.ExternalOrigin)
		if err != nil {
			return fmt.Errorf("invalid external origin: %w", err)
		}
		scheme := strings.ToLower(u.Scheme)
		if c.HTTPS && scheme != "https" {
			return errors.New("external origin must use https when HTTPS mode is enabled")
		}
		if !c.HTTPS && scheme != "http" {
			return errors.New("external origin must use http unless HTTPS mode is enabled")
		}
	}
	if c.HTTPS && len(c.TrustedProxies) == 0 {
		return errors.New("HTTPS mode requires at least one trusted proxy")
	}
	for _, raw := range c.TrustedProxies {
		if parseProxyNet(raw) == nil {
			return fmt.Errorf("invalid trusted proxy %q: expected an IP address or CIDR", raw)
		}
	}
	return nil
}

type brokerCaller interface {
	Call(ctx context.Context, action string, args any) (broker.Response, error)
	CallV2(ctx context.Context, action string, args any) (broker.Response, error)
	CallV3(ctx context.Context, action string, args any) (broker.Response, error)
	CallV4(ctx context.Context, action string, args any) (broker.Response, error)
	CallV5(ctx context.Context, action string, args any) (broker.Response, error)
}

type feedback struct {
	Kind    string // success, error, busy, warning, info
	Title   string
	Message string
}

type serverView struct {
	State      string // running, stopped, absent, unavailable, busy
	Label      string
	Detail     string
	CanStart   bool
	CanStop    bool
	CanRestart bool
}

type logsView struct {
	State   string // ok, empty, error, pending
	Lines   []string
	Message string
	Label   string
}

type confirmView struct {
	Action      string
	Value       string
	Title       string
	Description string
	Submit      string
	Available   bool
	Message     string
}

type pageData struct {
	Page          string
	Title         string
	Theme         string
	CSRF          string
	Feedback      *feedback
	Server        serverView
	Logs          logsView
	Confirm       confirmView
	LoginMessage  string
	ThemeSaved    bool
	PasswordError string
	ConsoleReady  bool
	ConsoleOutput string
	ConsoleError  string
	ConsoleRan    bool
	PlayersReady  bool
	Players       []string
	PlayersCount  int
	PlayersMax    int
	PlayersError  string
	PlayersOutput string
	Stats         []playerStat
	StatsError    string
	Metrics       metricsView
	Backups       []backupEntry
	BackupError   string
	Schedule      string
	ScheduleError string
	BackupNotice  string
	BackupWarning string
	RestoreConfirm *restoreConfirmation
	Bot            botView
	Settings       settingsView

	ErrorTitle   string
	ErrorMessage string
	BackURL      string
	BackLabel    string
}

// Handler is the dashboard HTTP handler.
type Handler struct {
	store  *auth.Store
	broker brokerCaller
	cfg    Config

	configErr      error
	externalOrigin string
	trustedProxies []*net.IPNet
	powerMu        sync.Mutex
	streamMu       sync.Mutex
	activeStreams  int
	commandMu      sync.Mutex
	commandWindow  time.Time
	commandCount   int
	mux            *http.ServeMux
}

func (h *Handler) allowCommand() bool {
	h.commandMu.Lock()
	defer h.commandMu.Unlock()
	now := time.Now()
	if now.Sub(h.commandWindow) >= time.Minute {
		h.commandWindow = now
		h.commandCount = 0
	}
	if h.commandCount >= 10 {
		return false
	}
	h.commandCount++
	return true
}

// New returns the dashboard HTTP handler around the real broker client.
func New(store *auth.Store, client broker.Client, cfg Config) http.Handler {
	return newHandler(store, &client, cfg)
}

func newHandler(store *auth.Store, caller brokerCaller, cfg Config) http.Handler {
	h := &Handler{
		store:          store,
		broker:         caller,
		cfg:            cfg,
		externalOrigin: normalizeOrigin(cfg.ExternalOrigin),
	}
	if err := cfg.Validate(); err != nil {
		h.configErr = err
		return h
	}
	if cfg.ExternalOrigin != "" && h.externalOrigin == "" {
		// Fail closed on a malformed configured origin: no browser request
		// can match an empty origin.
		h.externalOrigin = "invalid-origin"
	}
	for _, raw := range cfg.TrustedProxies {
		if network := parseProxyNet(raw); network != nil {
			h.trustedProxies = append(h.trustedProxies, network)
		}
	}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /login", h.handleLoginGet)
	mux.HandleFunc("POST /login", h.handleLoginPost)
	mux.HandleFunc("POST /logout", h.handleLogoutPost)
	mux.HandleFunc("GET /{$}", h.handleServerPage)
	mux.HandleFunc("GET /logs", h.handleLogsPage)
	mux.HandleFunc("GET /account", h.handleAccountPage)
	mux.HandleFunc("GET /console", h.handleConsoleGet)
	mux.HandleFunc("POST /console", h.handleConsolePost)
	mux.HandleFunc("GET /players", h.handlePlayersGet)
	mux.HandleFunc("GET /backups", h.handleBackupsGet)
	mux.HandleFunc("POST /backups/schedule", h.handleSchedulePost)
	mux.HandleFunc("POST /backups/create", h.handleBackupCreate)
	mux.HandleFunc("POST /backups/restore/validate", h.handleRestoreValidate)
	mux.HandleFunc("POST /backups/restore", h.handleRestorePost)
	mux.HandleFunc("POST /backups/delete", h.handleBackupDelete)
	mux.HandleFunc("GET /bot", h.handleBotGet)
	mux.HandleFunc("POST /bot/restart", h.handleBotRestart)
	mux.HandleFunc("POST /bot/settings", h.handleBotSettings)
	mux.HandleFunc("POST /bot/permissions", h.handleBotPermissions)
	mux.HandleFunc("POST /bot/fake-players/add", h.handleFakePlayerAdd)
	mux.HandleFunc("POST /bot/fake-players/remove", h.handleFakePlayerRemove)
	mux.HandleFunc("GET /settings", h.handleSettingsGet)
	mux.HandleFunc("POST /settings/validate", h.handleSettingsValidate)
	mux.HandleFunc("POST /settings/apply", h.handleSettingsApply)
	mux.HandleFunc("GET /events", h.handleEvents)
	mux.HandleFunc("POST /players/{action}", h.handlePlayerAction)
	mux.HandleFunc("GET /server/{action}/confirm", h.handleConfirmGet)
	mux.HandleFunc("POST /server/{action}", h.handleServerAction)
	mux.HandleFunc("POST /password", h.handlePasswordPost)
	mux.HandleFunc("POST /theme", h.handleThemePost)
	mux.HandleFunc("GET /static/", h.handleStatic)
	mux.HandleFunc("GET /favicon.ico", func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusNoContent)
	})
	mux.HandleFunc("/", h.handleNotFound)
	h.mux = mux
	return h
}

func (h *Handler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("X-Frame-Options", "DENY")
	w.Header().Set("Referrer-Policy", "same-origin")
	w.Header().Set("Content-Security-Policy",
		"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
	if h.configErr != nil {
		w.Header().Set("Cache-Control", "no-store")
		http.Error(w, "The dashboard is not configured correctly.", http.StatusInternalServerError)
		return
	}
	h.mux.ServeHTTP(w, r)
}

func normalizeOrigin(raw string) string {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return ""
	}
	u, err := url.Parse(raw)
	if err != nil || u.Scheme == "" || u.Host == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		return ""
	}
	if u.Path != "" && u.Path != "/" {
		return ""
	}
	scheme := strings.ToLower(u.Scheme)
	if scheme != "http" && scheme != "https" {
		return ""
	}
	hostname := strings.ToLower(u.Hostname())
	if hostname == "" {
		return ""
	}
	port := u.Port()
	if (scheme == "http" && port == "80") || (scheme == "https" && port == "443") {
		port = ""
	}
	if strings.Contains(hostname, ":") {
		hostname = "[" + hostname + "]"
	}
	if port != "" {
		hostname += ":" + port
	}
	return scheme + "://" + hostname
}

func parseProxyNet(raw string) *net.IPNet {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return nil
	}
	if _, network, err := net.ParseCIDR(raw); err == nil {
		return network
	}
	ip := net.ParseIP(raw)
	if ip == nil {
		return nil
	}
	if v4 := ip.To4(); v4 != nil {
		return &net.IPNet{IP: v4, Mask: net.CIDRMask(32, 32)}
	}
	return &net.IPNet{IP: ip, Mask: net.CIDRMask(128, 128)}
}

func isHX(r *http.Request) bool {
	return strings.EqualFold(strings.TrimSpace(r.Header.Get("HX-Request")), "true")
}

func (h *Handler) render(w http.ResponseWriter, _ *http.Request, status int, name string, data *pageData) {
	if data.Theme == "" {
		data.Theme = defaultTheme
	}
	var buf bytes.Buffer
	if err := parsedTemplates.ExecuteTemplate(&buf, name, data); err != nil {
		http.Error(w, "The page could not be rendered.", http.StatusInternalServerError)
		return
	}
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_, _ = w.Write(buf.Bytes())
}

func (h *Handler) renderError(w http.ResponseWriter, r *http.Request, status int, title, message string) {
	data := &pageData{
		Theme:        themeFromRequest(r),
		Title:        title,
		ErrorTitle:   title,
		ErrorMessage: message,
	}
	if isHX(r) {
		h.render(w, r, status, "error-fragment", data)
		return
	}
	data.BackURL, data.BackLabel = "/login", "Sign in"
	if _, _, ok := h.authenticate(r); ok {
		data.BackURL, data.BackLabel = "/", "Back to server"
	}
	h.render(w, r, status, "error-page", data)
}

func redirectTo(w http.ResponseWriter, r *http.Request, location string) {
	if isHX(r) {
		w.Header().Set("HX-Redirect", location)
		w.Header().Set("Cache-Control", "no-store")
		w.WriteHeader(http.StatusOK)
		return
	}
	http.Redirect(w, r, location, http.StatusSeeOther)
}

func (h *Handler) parseForm(w http.ResponseWriter, r *http.Request, limit int64) bool {
	r.Body = http.MaxBytesReader(w, r.Body, limit)
	if err := r.ParseForm(); err != nil {
		return false
	}
	return true
}

func (h *Handler) expectedOrigin(r *http.Request) string {
	if h.externalOrigin != "" {
		return h.externalOrigin
	}
	scheme := "http"
	if h.cfg.HTTPS {
		scheme = "https"
	}
	if !isLoopbackHost(r.Host) {
		return ""
	}
	return normalizeOrigin(scheme + "://" + r.Host)
}

func isLoopbackHost(host string) bool {
	host = strings.TrimSpace(host)
	if host == "" {
		return false
	}
	hostname := host
	if parsed, _, err := net.SplitHostPort(host); err == nil {
		hostname = parsed
	} else if strings.HasPrefix(host, "[") && strings.HasSuffix(host, "]") {
		hostname = host[1 : len(host)-1]
	} else if strings.Contains(host, ":") && net.ParseIP(host) == nil {
		return false
	}
	hostname = strings.ToLower(strings.Trim(hostname, "[]"))
	if hostname == "localhost" {
		return true
	}
	ip := net.ParseIP(hostname)
	return ip != nil && ip.IsLoopback()
}

func (h *Handler) checkOrigin(r *http.Request) bool {
	expected := h.expectedOrigin(r)
	if expected == "" || expected == "invalid-origin" {
		return false
	}
	origin := strings.TrimSpace(r.Header.Get("Origin"))
	if origin != "" {
		actual := normalizeOrigin(origin)
		return actual != "" && subtle.ConstantTimeCompare([]byte(actual), []byte(expected)) == 1
	}
	referer := strings.TrimSpace(r.Header.Get("Referer"))
	if referer != "" {
		u, err := url.Parse(referer)
		if err != nil || u.Scheme == "" || u.Host == "" {
			return false
		}
		actual := normalizeOrigin(u.Scheme + "://" + u.Host)
		return actual != "" && subtle.ConstantTimeCompare([]byte(actual), []byte(expected)) == 1
	}
	return true
}

func (h *Handler) checkCSRF(r *http.Request, expected string) bool {
	if expected == "" {
		return false
	}
	provided := r.Header.Get("X-CSRF-Token")
	if provided == "" {
		provided = r.PostForm.Get("csrf_token")
	}
	if provided == "" || len(provided) != len(expected) {
		return false
	}
	return subtle.ConstantTimeCompare([]byte(provided), []byte(expected)) == 1
}

func (h *Handler) authenticate(r *http.Request) (string, string, bool) {
	token := sessionToken(r)
	if token == "" {
		return "", "", false
	}
	adminID, csrf, ok := h.store.LookupSession(token)
	if !ok || adminID != 1 || csrf == "" {
		return "", "", false
	}
	return token, csrf, true
}

func sessionToken(r *http.Request) string {
	cookie, err := r.Cookie(sessionCookieName)
	if err != nil || len(cookie.Value) == 0 || len(cookie.Value) > 256 {
		return ""
	}
	return cookie.Value
}

func (h *Handler) requireAuth(w http.ResponseWriter, r *http.Request) (string, string, bool) {
	token, csrf, ok := h.authenticate(r)
	if !ok {
		redirectTo(w, r, "/login")
		return "", "", false
	}
	return token, csrf, true
}

func themeFromRequest(r *http.Request) string {
	cookie, err := r.Cookie(themeCookieName)
	if err != nil || len(cookie.Value) > 16 {
		return defaultTheme
	}
	switch cookie.Value {
	case "dark", "light", "system":
		return cookie.Value
	}
	return defaultTheme
}

func (h *Handler) setEventCookie(w http.ResponseWriter, name, value, path string, maxAge int) {
	http.SetCookie(w, &http.Cookie{
		Name:     name,
		Value:    value,
		Path:     path,
		MaxAge:   maxAge,
		HttpOnly: true,
		SameSite: http.SameSiteLaxMode,
		Secure:   h.cfg.HTTPS,
	})
}

func (h *Handler) clearCookie(w http.ResponseWriter, name, path string) {
	http.SetCookie(w, &http.Cookie{
		Name:     name,
		Value:    "",
		Path:     path,
		MaxAge:   -1,
		HttpOnly: true,
		SameSite: http.SameSiteLaxMode,
		Secure:   h.cfg.HTTPS,
		Expires:  time.Unix(1, 0),
	})
}

func newRandomToken() (string, error) {
	buf := make([]byte, 32)
	if _, err := rand.Read(buf); err != nil {
		return "", err
	}
	return base64.RawURLEncoding.EncodeToString(buf), nil
}

func validLoginToken(value string) bool {
	if len(value) < 32 || len(value) > 128 {
		return false
	}
	for _, r := range value {
		if !(r >= 'A' && r <= 'Z' || r >= 'a' && r <= 'z' || r >= '0' && r <= '9' || r == '-' || r == '_') {
			return false
		}
	}
	return true
}

func (h *Handler) issueLoginCSRF(w http.ResponseWriter, r *http.Request, existing string) string {
	token := existing
	if !validLoginToken(token) {
		fresh, err := newRandomToken()
		if err != nil {
			return ""
		}
		token = fresh
	}
	h.setEventCookie(w, loginCSRFCookieName, token, "/login", loginCSRFCookieAge)
	return token
}

func (h *Handler) peerAddress(r *http.Request) string {
	host := r.RemoteAddr
	if parsedHost, _, err := net.SplitHostPort(r.RemoteAddr); err == nil {
		host = parsedHost
	}
	host = strings.Trim(host, "[]")
	remoteIP := net.ParseIP(host)
	if remoteIP == nil || len(h.trustedProxies) == 0 || !ipInNetworks(remoteIP, h.trustedProxies) {
		if host == "" {
			return "unknown"
		}
		return host
	}
	var chain []net.IP
	for _, header := range r.Header.Values("X-Forwarded-For") {
		for _, part := range strings.Split(header, ",") {
			if ip := parseForwardedIP(part); ip != nil {
				chain = append(chain, ip)
			}
		}
	}
	if len(chain) == 0 {
		return host
	}
	for i := len(chain) - 1; i >= 0; i-- {
		if !ipInNetworks(chain[i], h.trustedProxies) {
			return chain[i].String()
		}
	}
	return chain[0].String()
}

func parseForwardedIP(value string) net.IP {
	value = strings.TrimSpace(value)
	value = strings.Trim(value, `"`)
	if value == "" {
		return nil
	}
	if ip := net.ParseIP(value); ip != nil {
		return ip
	}
	if host, _, err := net.SplitHostPort(value); err == nil {
		return net.ParseIP(host)
	}
	return nil
}

func ipInNetworks(ip net.IP, networks []*net.IPNet) bool {
	for _, network := range networks {
		if network.Contains(ip) {
			return true
		}
	}
	return false
}

func (h *Handler) handleLoginGet(w http.ResponseWriter, r *http.Request) {
	if _, _, ok := h.authenticate(r); ok {
		redirectTo(w, r, "/")
		return
	}
	existing := ""
	if cookie, err := r.Cookie(loginCSRFCookieName); err == nil {
		existing = cookie.Value
	}
	token := h.issueLoginCSRF(w, r, existing)
	data := &pageData{Page: "login", Title: "Sign in", Theme: themeFromRequest(r), CSRF: token}
	if token == "" {
		h.renderError(w, r, http.StatusInternalServerError, "Sign-in unavailable", "Sign-in is temporarily unavailable.")
		return
	}
	switch r.URL.Query().Get("changed") {
	case "1":
		data.LoginMessage = "Password changed. Sign in with your new password."
	default:
		if r.URL.Query().Get("logout") == "1" {
			data.LoginMessage = "You have been signed out."
		}
	}
	h.render(w, r, http.StatusOK, "login-page", data)
}

func (h *Handler) handleLoginPost(w http.ResponseWriter, r *http.Request) {
	if !h.parseForm(w, r, maxLoginBody) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid request", "The sign-in request could not be read.")
		return
	}
	if !h.checkOrigin(r) {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The request origin is not trusted.")
		return
	}
	cookie, err := r.Cookie(loginCSRFCookieName)
	if err != nil || !validLoginToken(cookie.Value) {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The sign-in form expired. Reload the page and try again.")
		return
	}
	token := r.PostForm.Get("csrf_token")
	if len(token) != len(cookie.Value) || subtle.ConstantTimeCompare([]byte(token), []byte(cookie.Value)) != 1 {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The sign-in form expired. Reload the page and try again.")
		return
	}
	password := r.PostForm.Get("password")
	if len(password) == 0 || len(password) > maxPasswordLen {
		h.renderLoginFailure(w, r, cookie.Value, http.StatusUnauthorized)
		return
	}
	verified, err := h.store.Verify([]byte(password), h.peerAddress(r))
	if err != nil {
		h.renderError(w, r, http.StatusInternalServerError, "Sign-in unavailable", "Sign-in is temporarily unavailable.")
		return
	}
	if !verified {
		h.renderLoginFailure(w, r, cookie.Value, http.StatusUnauthorized)
		return
	}
	if previous := sessionToken(r); previous != "" {
		if err := h.store.RevokeSession(previous); err != nil {
			h.renderError(w, r, http.StatusInternalServerError, "Sign-in unavailable", "Sign-in is temporarily unavailable.")
			return
		}
	}
	session, err := h.store.CreateSession(1)
	if err != nil {
		h.renderError(w, r, http.StatusInternalServerError, "Sign-in unavailable", "Sign-in is temporarily unavailable.")
		return
	}
	h.setEventCookie(w, sessionCookieName, session, "/", sessionCookieMaxAge)
	h.clearCookie(w, loginCSRFCookieName, "/login")
	redirectTo(w, r, "/")
}

func (h *Handler) renderLoginFailure(w http.ResponseWriter, r *http.Request, existingToken string, status int) {
	token := h.issueLoginCSRF(w, r, existingToken)
	if token == "" {
		h.renderError(w, r, http.StatusInternalServerError, "Sign-in unavailable", "Sign-in is temporarily unavailable.")
		return
	}
	h.render(w, r, status, "login-page", &pageData{
		Page:  "login",
		Title: "Sign in",
		Theme: themeFromRequest(r),
		CSRF:  token,
		Feedback: &feedback{
			Kind:    "error",
			Title:   "Invalid password",
			Message: "Check the password and try again.",
		},
	})
}

func (h *Handler) handleLogoutPost(w http.ResponseWriter, r *http.Request) {
	token, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	if !h.parseForm(w, r, maxSmallBody) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid request", "The request could not be read.")
		return
	}
	if !h.checkOrigin(r) {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The request origin is not trusted.")
		return
	}
	if !h.checkCSRF(r, csrf) {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The security token was missing or invalid. Reload and try again.")
		return
	}
	if err := h.store.RevokeSession(token); err != nil {
		h.renderError(w, r, http.StatusInternalServerError, "Sign-out failed", "The session could not be revoked. Try again.")
		return
	}
	h.clearCookie(w, sessionCookieName, "/")
	redirectTo(w, r, "/login?logout=1")
}

func (h *Handler) handleServerPage(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	ctx := r.Context()
	server := h.fetchStatus(ctx)
	logs := h.fetchLogs(ctx, recentLogLines, recentLogLabel)
	metrics := h.fetchMetrics(ctx, server)
	h.render(w, r, http.StatusOK, "server-page", &pageData{
		Page:   "server",
		Title:  "Server",
		Theme:  themeFromRequest(r),
		CSRF:   csrf,
		Server: server,
		Logs:   logs,
		Metrics: metrics,
	})
}

func (h *Handler) handleLogsPage(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	logs := h.fetchLogs(r.Context(), fullLogLines, recentLogLabel)
	h.render(w, r, http.StatusOK, "logs-page", &pageData{
		Page:  "logs",
		Title: "Logs",
		Theme: themeFromRequest(r),
		CSRF:  csrf,
		Logs:  logs,
	})
}

func (h *Handler) handleAccountPage(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	h.render(w, r, http.StatusOK, "account-page", &pageData{
		Page:  "account",
		Title: "Account",
		Theme: themeFromRequest(r),
		CSRF:  csrf,
	})
}

func (h *Handler) handleThemePost(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	if !h.parseForm(w, r, maxSmallBody) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid request", "The theme request could not be read.")
		return
	}
	if !h.checkOrigin(r) {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The request origin is not trusted.")
		return
	}
	if !h.checkCSRF(r, csrf) {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The security token was missing or invalid. Reload and try again.")
		return
	}
	theme := r.PostForm.Get("theme")
	if theme != "dark" && theme != "light" && theme != "system" {
		h.renderError(w, r, http.StatusBadRequest, "Invalid theme", "Choose dark, light or system.")
		return
	}
	h.setEventCookie(w, themeCookieName, theme, "/", themeCookieMaxAge)
	if isHX(r) {
		h.render(w, r, http.StatusOK, "theme-panel", &pageData{
			Page:       "account",
			Theme:      theme,
			CSRF:       csrf,
			ThemeSaved: true,
		})
		return
	}
	h.render(w, r, http.StatusOK, "account-page", &pageData{
		Page:     "account",
		Title:    "Account",
		Theme:    theme,
		CSRF:     csrf,
		Feedback: &feedback{Kind: "success", Title: "Theme preference saved."},
	})
}

func (h *Handler) handlePasswordPost(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	if !h.parseForm(w, r, maxPasswordBody) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid request", "The password request could not be read.")
		return
	}
	if !h.checkOrigin(r) {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The request origin is not trusted.")
		return
	}
	if !h.checkCSRF(r, csrf) {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The security token was missing or invalid. Reload and try again.")
		return
	}
	newPassword := r.PostForm.Get("new_password")
	confirmPassword := r.PostForm.Get("confirm_password")
	var failure string
	switch {
	case len(newPassword) == 0 || len(newPassword) > maxPasswordLen:
		failure = "Password must be between 1 and 1024 bytes."
	case newPassword != confirmPassword:
		failure = "New passwords do not match."
	default:
		err := h.store.ChangePassword([]byte(r.PostForm.Get("current_password")), []byte(newPassword))
		switch {
		case err == nil:
		case errors.Is(err, auth.ErrInvalidCredentials):
			failure = "Current password is incorrect."
		case errors.Is(err, auth.ErrInvalidPassword):
			failure = "Password must be between 1 and 1024 bytes."
		default:
			failure = "The password could not be changed. Try again."
		}
	}
	if failure != "" {
		if isHX(r) {
			h.render(w, r, http.StatusOK, "password-panel", &pageData{
				Page:          "account",
				Theme:         themeFromRequest(r),
				CSRF:          csrf,
				PasswordError: failure,
			})
			return
		}
		h.render(w, r, http.StatusBadRequest, "account-page", &pageData{
			Page:  "account",
			Title: "Account",
			Theme: themeFromRequest(r),
			CSRF:  csrf,
			Feedback: &feedback{
				Kind:    "error",
				Title:   "Password not changed",
				Message: failure,
			},
		})
		return
	}
	h.clearCookie(w, sessionCookieName, "/")
	redirectTo(w, r, "/login?changed=1")
}

func (h *Handler) handleConfirmGet(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	action := r.PathValue("action")
	if action != "stop" && action != "restart" {
		h.handleNotFound(w, r)
		return
	}
	server := h.fetchStatus(r.Context())
	confirm := confirmView{
		Action: "/server/" + action,
		Value:  action,
	}
	if action == "stop" {
		confirm.Title = "Stop Minecraft server?"
		confirm.Description = "Players will be disconnected and the server will stop. You can start it again later."
		confirm.Submit = "Stop server"
	} else {
		confirm.Title = "Restart Minecraft server?"
		confirm.Description = "Players will be disconnected briefly while the server restarts."
		confirm.Submit = "Restart server"
	}
	switch server.State {
	case "running":
		confirm.Available = true
	case "stopped":
		if action == "stop" {
			confirm.Message = "Minecraft server is not running, so it cannot be stopped."
		} else {
			confirm.Message = "Minecraft server is not running, so it cannot be restarted."
		}
	case "absent":
		confirm.Message = "Minecraft server is not installed."
	case "busy":
		confirm.Message = "Another server operation is in progress."
	default:
		confirm.Message = "The server is unavailable. " + server.Detail
	}
	h.render(w, r, http.StatusOK, "confirm-page", &pageData{
		Page:    "server",
		Title:   "Confirm " + action,
		Theme:   themeFromRequest(r),
		CSRF:    csrf,
		Confirm: confirm,
	})
}

func (h *Handler) handleServerAction(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	action := r.PathValue("action")
	if action != "start" && action != "stop" && action != "restart" {
		h.handleNotFound(w, r)
		return
	}
	if !h.parseForm(w, r, maxSmallBody) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid request", "The server request could not be read.")
		return
	}
	if !h.checkOrigin(r) {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The request origin is not trusted.")
		return
	}
	if !h.checkCSRF(r, csrf) {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The security token was missing or invalid. Reload and try again.")
		return
	}
	if action == "stop" || action == "restart" {
		confirm := r.PostForm.Get("confirm")
		if len(confirm) != len(action) || subtle.ConstantTimeCompare([]byte(confirm), []byte(action)) != 1 {
			h.renderError(w, r, http.StatusBadRequest, "Confirmation required", "Confirm the action from the confirmation dialog or page.")
			return
		}
	}
	if !h.powerMu.TryLock() {
		h.renderBusyState(w, r, csrf, "Another server operation is in progress. Wait for it to finish, then refresh the status.")
		return
	}
	defer h.powerMu.Unlock()

	ctx, cancel := context.WithTimeout(r.Context(), powerTimeout)
	defer cancel()
	response, err := h.broker.Call(ctx, "server."+action, map[string]any{})
	cancel()

	refreshCtx := r.Context()
	var fb *feedback
	var server serverView
	var logs logsView
	switch {
	case err != nil:
		server = h.fetchStatus(refreshCtx)
		fb = &feedback{Kind: "error", Title: "Action failed", Message: describeTransportError(err)}
		logs = h.fetchLogs(refreshCtx, recentLogLines, recentLogLabel)
	case !response.OK:
		failure := brokerErrorInfo(response)
		if failure.code == "busy" {
			server = busyServerView(failure.message)
			fb = &feedback{Kind: "busy", Title: "Server is busy", Message: failure.message}
		} else {
			server = h.fetchStatus(refreshCtx)
			fb = &feedback{Kind: "error", Title: "Action failed", Message: failure.message}
		}
		logs = h.fetchLogs(refreshCtx, recentLogLines, recentLogLabel)
	default:
		running, valid := response.Result["running"].(bool)
		expectedRunning := action != "stop"
		if !valid || running != expectedRunning {
			server = h.fetchStatus(refreshCtx)
			fb = &feedback{Kind: "error", Title: "Action failed", Message: "The server service returned an invalid response."}
		} else {
			titles := map[string]string{
				"start":   "Server started",
				"stop":    "Server stopped",
				"restart": "Server restarted",
			}
			server = h.fetchStatus(refreshCtx)
			fb = &feedback{Kind: "success", Title: titles[action], Message: "The status below was refreshed after the operation."}
		}
		logs = h.fetchLogs(refreshCtx, recentLogLines, recentLogLabel)
	}
	h.renderServerOutcome(w, r, csrf, server, logs, fb)
}

func (h *Handler) renderBusyState(w http.ResponseWriter, r *http.Request, csrf, message string) {
	h.renderServerOutcome(w, r, csrf, busyServerView(message), logsView{State: "pending"}, &feedback{
		Kind:    "busy",
		Title:   "Server is busy",
		Message: message,
	})
}

func (h *Handler) renderServerOutcome(w http.ResponseWriter, r *http.Request, csrf string, server serverView, logs logsView, fb *feedback) {
	data := &pageData{
		Page:     "server",
		Title:    "Server",
		Theme:    themeFromRequest(r),
		CSRF:     csrf,
		Server:   server,
		Logs:     logs,
		Feedback: fb,
	}
	if isHX(r) {
		h.render(w, r, http.StatusOK, "server-panel", data)
		return
	}
	h.render(w, r, http.StatusOK, "server-page", data)
}

func busyServerView(message string) serverView {
	if message == "" {
		message = "Another server operation is in progress."
	}
	return serverView{State: "busy", Label: "Busy", Detail: message}
}

func serverViewFor(installed, running bool) serverView {
	if !installed {
		return serverView{State: "absent", Label: "Not installed", Detail: "Minecraft server is not installed."}
	}
	if running {
		return serverView{State: "running", Label: "Running", Detail: "Minecraft server is running.", CanStop: true, CanRestart: true}
	}
	return serverView{State: "stopped", Label: "Stopped", Detail: "Minecraft server is stopped.", CanStart: true}
}

func unavailableServerView(message string) serverView {
	if message == "" {
		message = "The server service is unavailable."
	}
	return serverView{State: "unavailable", Label: "Unavailable", Detail: message}
}

type brokerFailure struct {
	code    string
	message string
}

func brokerErrorInfo(response broker.Response) brokerFailure {
	failure := brokerFailure{code: "operation_failed", message: "The server service returned an error."}
	if response.Error != nil {
		if response.Error.Code != "" {
			failure.code = response.Error.Code
		}
		if response.Error.Message != "" {
			failure.message = response.Error.Message
		}
	}
	return failure
}

func (h *Handler) fetchStatus(parent context.Context) serverView {
	ctx, cancel := context.WithTimeout(parent, statusTimeout)
	defer cancel()
	response, err := h.broker.Call(ctx, "server.status", map[string]any{})
	if err != nil {
		return unavailableServerView(describeTransportError(err))
	}
	if !response.OK {
		failure := brokerErrorInfo(response)
		switch failure.code {
		case "busy":
			return busyServerView(failure.message)
		case "not_installed":
			return serverView{State: "absent", Label: "Not installed", Detail: failure.message}
		case "unavailable":
			return unavailableServerView(failure.message)
		default:
			return unavailableServerView(failure.message)
		}
	}
	installed, okInstalled := response.Result["installed"].(bool)
	running, okRunning := response.Result["running"].(bool)
	if !okInstalled || !okRunning {
		return unavailableServerView("The server service returned an invalid status.")
	}
	return serverViewFor(installed, running)
}

func (h *Handler) fetchLogs(parent context.Context, lines int, label string) logsView {
	if lines < 1 {
		lines = 1
	}
	if lines > 100 {
		lines = 100
	}
	ctx, cancel := context.WithTimeout(parent, logsTimeout)
	defer cancel()
	response, err := h.broker.Call(ctx, "server.logs_recent", map[string]any{"lines": lines})
	if err != nil {
		return logsView{State: "error", Message: describeTransportError(err), Label: label}
	}
	if !response.OK {
		return logsView{State: "error", Message: brokerErrorInfo(response).message, Label: label}
	}
	parsed, err := parseLogLines(response.Result["lines"])
	if err != nil {
		return logsView{State: "error", Message: "The server service returned invalid log data.", Label: label}
	}
	if len(parsed) == 0 {
		return logsView{State: "empty", Label: label}
	}
	return logsView{State: "ok", Lines: parsed, Label: label}
}

func parseLogLines(value any) ([]string, error) {
	switch typed := value.(type) {
	case []any:
		lines := make([]string, 0, len(typed))
		for _, item := range typed {
			line, ok := item.(string)
			if !ok {
				return nil, errors.New("log line is not a string")
			}
			lines = append(lines, line)
		}
		return lines, nil
	case []string:
		return append([]string(nil), typed...), nil
	default:
		return nil, errors.New("missing log lines")
	}
}

func describeTransportError(err error) string {
	if err == nil {
		return "The server service is unavailable."
	}
	if errors.Is(err, context.DeadlineExceeded) || strings.Contains(strings.ToLower(err.Error()), "timeout") {
		return "The server service timed out. Try again."
	}
	if strings.Contains(strings.ToLower(err.Error()), "incompatible broker protocol") {
		return "The dashboard and server service protocol versions are incompatible."
	}
	return "The server service is unavailable. Check that the dashboard broker is running."
}

func (h *Handler) handleStatic(w http.ResponseWriter, r *http.Request) {
	name := strings.TrimPrefix(r.URL.Path, "/static/")
	if name == "" || strings.Contains(name, "..") || strings.Contains(name, "\\") || strings.HasPrefix(name, "/") {
		http.NotFound(w, r)
		return
	}
	data, err := staticFS.ReadFile("static/" + name)
	if err != nil {
		http.NotFound(w, r)
		return
	}
	contentType := "application/octet-stream"
	switch {
	case strings.HasSuffix(name, ".css"):
		contentType = "text/css; charset=utf-8"
	case strings.HasSuffix(name, ".js"):
		contentType = "text/javascript; charset=utf-8"
	case strings.HasSuffix(name, ".svg"):
		contentType = "image/svg+xml"
	case strings.HasSuffix(name, "LICENSE"):
		contentType = "text/plain; charset=utf-8"
	}
	w.Header().Set("Content-Type", contentType)
	w.Header().Set("Cache-Control", "public, max-age=86400")
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write(data)
}

func (h *Handler) handleNotFound(w http.ResponseWriter, r *http.Request) {
	h.renderError(w, r, http.StatusNotFound, "Page not found", "The page you requested does not exist.")
}
