package httpui

import (
	"context"
	"net/http"
	"regexp"
	"strings"
	"time"

	"bouloulou/web/internal/broker"
)

var (
	botLanguagePattern = regexp.MustCompile(`^[A-Za-z0-9_-]{1,32}$`)
	botChatPattern     = regexp.MustCompile(`^-?[0-9]{1,24}$`)
	botTokenPattern    = regexp.MustCompile(`^[0-9]+:[A-Za-z0-9_-]{1,200}$`)
	botPlayerPattern   = regexp.MustCompile(`^[^\s,"'\\]{1,32}$`)
)

type fakeRuleGroup struct {
	Kind    string
	Label   string
	Entries []string
}

type botView struct {
	StatusError string
	Installed   bool
	Running     bool

	SettingsReady   bool
	SettingsError   string
	TokenConfigured bool
	ChatID          string
	GroupChatID     string
	Language        string
	Languages       []string

	PermissionsReady bool
	PermissionsError string
	PermissionMode   string
	PermissionNames  []string

	RulesReady  bool
	RulesError  string
	RuleGroups  []fakeRuleGroup
	Notice      string
}

var ruleKinds = []struct {
	Kind  string
	Label string
}{
	{"names", "Exact names"},
	{"prefixes", "Prefixes"},
	{"suffixes", "Suffixes"},
	{"patterns", "Regular expressions"},
}

func (h *Handler) botPage(w http.ResponseWriter, r *http.Request, csrf string, status int, notice string) {
	data := &pageData{
		Page: "bot", Title: "Bot", Theme: themeFromRequest(r),
		CSRF: csrf, Bot: botView{Notice: notice},
	}
	ctx, cancel := context.WithTimeout(r.Context(), 20*time.Second)
	defer cancel()
	state, err := h.broker.CallV4(ctx, "bot.status", nil)
	if err != nil {
		data.Bot.StatusError = describeTransportError(err)
		h.render(w, r, status, "bot-page", data)
		return
	}
	if !state.OK {
		data.Bot.StatusError = brokerErrorInfo(state).message
		h.render(w, r, status, "bot-page", data)
		return
	}
	installed, okInstalled := state.Result["installed"].(bool)
	running, okRunning := state.Result["running"].(bool)
	if !okInstalled || !okRunning {
		data.Bot.StatusError = "The bot service returned an invalid status."
		h.render(w, r, status, "bot-page", data)
		return
	}
	data.Bot.Installed, data.Bot.Running = installed, running
	if !installed {
		h.render(w, r, status, "bot-page", data)
		return
	}

	settings, err := h.broker.CallV4(ctx, "bot.settings_get_masked", nil)
	if err != nil {
		data.Bot.SettingsError = describeTransportError(err)
	} else if !settings.OK {
		data.Bot.SettingsError = brokerErrorInfo(settings).message
	} else if h.readBotSettings(settings.Result, &data.Bot) {
		data.Bot.SettingsReady = true
	} else {
		data.Bot.SettingsError = "The bot settings are unavailable."
	}

	permissions, err := h.broker.CallV4(ctx, "backup_permissions.get", nil)
	if err != nil {
		data.Bot.PermissionsError = describeTransportError(err)
	} else if !permissions.OK {
		data.Bot.PermissionsError = brokerErrorInfo(permissions).message
	} else if h.readBotPermissions(permissions.Result, &data.Bot) {
		data.Bot.PermissionsReady = true
	} else {
		data.Bot.PermissionsError = "The backup permissions are unavailable."
	}

	rules, err := h.broker.CallV4(ctx, "fake_players.list", nil)
	if err != nil {
		data.Bot.RulesError = describeTransportError(err)
	} else if !rules.OK {
		data.Bot.RulesError = brokerErrorInfo(rules).message
	} else if h.readFakeRules(rules.Result, &data.Bot) {
		data.Bot.RulesReady = true
	} else {
		data.Bot.RulesError = "The fake-player rules are unavailable."
	}
	h.render(w, r, status, "bot-page", data)
}

func (h *Handler) readBotSettings(result map[string]any, view *botView) bool {
	configured, configuredOK := result["token_configured"].(bool)
	chat, chatOK := result["chat_id"].(string)
	group, groupOK := result["group_chat_id"].(string)
	language, languageOK := result["language"].(string)
	languages, languagesOK := result["languages"].([]any)
	if !configuredOK || !chatOK || !groupOK || !languageOK || !languagesOK ||
		len(chat) > 24 || len(group) > 24 || len(languages) > 50 ||
		(chat != "" && !botChatPattern.MatchString(chat)) ||
		(group != "" && !botChatPattern.MatchString(group)) ||
		(language != "" && !botLanguagePattern.MatchString(language)) {
		return false
	}
	for _, raw := range languages {
		value, ok := raw.(string)
		if !ok || !botLanguagePattern.MatchString(value) {
			return false
		}
		view.Languages = append(view.Languages, value)
	}
	view.TokenConfigured = configured
	view.ChatID = chat
	view.GroupChatID = group
	view.Language = language
	return true
}

func (h *Handler) readBotPermissions(result map[string]any, view *botView) bool {
	mode, modeOK := result["mode"].(string)
	players, playersOK := result["players"].([]any)
	if !modeOK || !playersOK || len(players) > 128 ||
		(mode != "players" && mode != "everyone" && mode != "none") {
		return false
	}
	for _, raw := range players {
		name, ok := raw.(string)
		if !ok || !botPlayerPattern.MatchString(name) {
			return false
		}
		view.PermissionNames = append(view.PermissionNames, name)
	}
	view.PermissionMode = mode
	return true
}

func (h *Handler) readFakeRules(result map[string]any, view *botView) bool {
	rules, ok := result["rules"].(map[string]any)
	if !ok {
		return false
	}
	for _, kind := range ruleKinds {
		rawEntries, ok := rules[kind.Kind].([]any)
		if !ok || len(rawEntries) > 500 {
			return false
		}
		entries := make([]string, 0, len(rawEntries))
		for _, raw := range rawEntries {
			value, ok := raw.(string)
			if !ok || len(value) > 256 {
				return false
			}
			entries = append(entries, value)
		}
		view.RuleGroups = append(view.RuleGroups, fakeRuleGroup{
			Kind: kind.Kind, Label: kind.Label, Entries: entries,
		})
	}
	return true
}

func (h *Handler) handleBotGet(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if ok {
		h.botPage(w, r, csrf, http.StatusOK, "")
	}
}

func (h *Handler) verifyBotForm(w http.ResponseWriter, r *http.Request, csrf string) bool {
	if !h.parseForm(w, r, maxSmallBody) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid request", "The bot request could not be read.")
		return false
	}
	if !h.checkOrigin(r) || !h.checkCSRF(r, csrf) {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The request origin or security token is invalid.")
		return false
	}
	return true
}

func botFailureStatus(code string) int {
	switch code {
	case "busy", "timeout":
		return http.StatusConflict
	case "not_installed":
		return http.StatusNotFound
	case "bad_request", "confirmation_required", "invalid_config":
		return http.StatusBadRequest
	default:
		return http.StatusBadGateway
	}
}

func (h *Handler) renderBotBrokerFailure(w http.ResponseWriter, r *http.Request, title string, response broker.Response) {
	failure := brokerErrorInfo(response)
	h.renderError(w, r, botFailureStatus(failure.code), title, failure.message)
}

func (h *Handler) handleBotRestart(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	if !h.verifyBotForm(w, r, csrf) {
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 40*time.Second)
	defer cancel()
	response, err := h.broker.CallV4(ctx, "bot.restart", map[string]any{})
	if err != nil {
		h.renderError(w, r, http.StatusBadGateway, "Restart failed", describeTransportError(err))
		return
	}
	if !response.OK {
		h.renderBotBrokerFailure(w, r, "Restart failed", response)
		return
	}
	if restarted, ok := response.Result["restarted"].(bool); !ok || !restarted {
		h.renderError(w, r, http.StatusBadGateway, "Restart failed", "The bot service returned an invalid response.")
		return
	}
	h.botPage(w, r, csrf, http.StatusOK, "Bot service restarted.")
}

func (h *Handler) handleBotSettings(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	if !h.verifyBotForm(w, r, csrf) {
		return
	}
	if len(r.PostForm["language"]) != 1 || len(r.PostForm["token"]) > 1 ||
		len(r.PostForm["chat_id"]) > 1 || len(r.PostForm["group_chat_id"]) > 1 {
		h.renderError(w, r, http.StatusBadRequest, "Invalid settings", "The bot settings request is invalid.")
		return
	}
	language := r.PostForm.Get("language")
	if !botLanguagePattern.MatchString(language) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid settings", "Choose a valid language.")
		return
	}
	args := map[string]any{"language": language}
	token := r.PostForm.Get("token")
	if token != "" {
		if !botTokenPattern.MatchString(token) {
			h.renderError(w, r, http.StatusBadRequest, "Invalid settings", "Enter a valid Telegram bot token.")
			return
		}
		if len(r.PostForm["confirm_token"]) != 1 || r.PostForm.Get("confirm_token") != "yes" {
			h.renderError(w, r, http.StatusBadRequest, "Confirmation required", "Confirm replacing the bot token before saving.")
			return
		}
		args["token"] = token
		args["confirm_token"] = true
	}
	if chat := r.PostForm.Get("chat_id"); chat != "" {
		if !botChatPattern.MatchString(chat) {
			h.renderError(w, r, http.StatusBadRequest, "Invalid settings", "Enter a valid chat ID or leave it blank.")
			return
		}
		args["chat_id"] = chat
	}
	group := r.PostForm.Get("group_chat_id")
	if group != "" && !botChatPattern.MatchString(group) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid settings", "Enter a valid group chat ID or leave it blank to clear it.")
		return
	}
	args["group_chat_id"] = group
	ctx, cancel := context.WithTimeout(r.Context(), 45*time.Second)
	defer cancel()
	response, err := h.broker.CallV4(ctx, "bot.configure_existing", args)
	if err != nil {
		h.renderError(w, r, http.StatusBadGateway, "Save failed", describeTransportError(err))
		return
	}
	if !response.OK {
		h.renderBotBrokerFailure(w, r, "Save failed", response)
		return
	}
	configured, configuredOK := response.Result["configured"].(bool)
	restarted, restartedOK := response.Result["restarted"].(bool)
	if !configuredOK || !configured || !restartedOK || !restarted {
		h.renderError(w, r, http.StatusBadGateway, "Save failed", "The bot service returned an invalid response.")
		return
	}
	h.botPage(w, r, csrf, http.StatusOK, "Bot settings saved and the service restarted.")
}

func parseBotPlayers(raw string) ([]string, bool) {
	if len(raw) > 4*1024 {
		return nil, false
	}
	fields := strings.FieldsFunc(raw, func(r rune) bool {
		return r == ',' || r == '\n' || r == '\r'
	})
	players := make([]string, 0, len(fields))
	seen := map[string]bool{}
	for _, field := range fields {
		name := strings.TrimSpace(field)
		if name == "" {
			continue
		}
		if !botPlayerPattern.MatchString(name) || seen[name] {
			continue
		}
		seen[name] = true
		players = append(players, name)
	}
	return players, len(players) <= 128
}

func (h *Handler) handleBotPermissions(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	if !h.verifyBotForm(w, r, csrf) {
		return
	}
	if len(r.PostForm["mode"]) != 1 || len(r.PostForm["players"]) > 1 {
		h.renderError(w, r, http.StatusBadRequest, "Invalid permissions", "Choose a valid backup permission mode.")
		return
	}
	mode := r.PostForm.Get("mode")
	args := map[string]any{"mode": mode}
	switch mode {
	case "everyone", "none":
	case "players":
		players, ok := parseBotPlayers(r.PostForm.Get("players"))
		if !ok || len(players) == 0 {
			h.renderError(w, r, http.StatusBadRequest, "Invalid permissions", "Enter at least one valid Minecraft username, or choose Nobody.")
			return
		}
		args["players"] = players
	default:
		h.renderError(w, r, http.StatusBadRequest, "Invalid permissions", "Choose a valid backup permission mode.")
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 30*time.Second)
	defer cancel()
	response, err := h.broker.CallV4(ctx, "backup_permissions.set", args)
	if err != nil {
		h.renderError(w, r, http.StatusBadGateway, "Save failed", describeTransportError(err))
		return
	}
	if !response.OK {
		h.renderBotBrokerFailure(w, r, "Save failed", response)
		return
	}
	returned, ok := response.Result["mode"].(string)
	if !ok || (returned != mode && !(mode == "players" && returned == "none")) {
		h.renderError(w, r, http.StatusBadGateway, "Save failed", "The bot service returned invalid backup permissions.")
		return
	}
	h.botPage(w, r, csrf, http.StatusOK, "Backup permissions saved.")
}

func (h *Handler) editFakeRule(w http.ResponseWriter, r *http.Request, csrf string, operation string) {
	if !h.verifyBotForm(w, r, csrf) {
		return
	}
	if len(r.PostForm["kind"]) != 1 || len(r.PostForm["value"]) != 1 {
		h.renderError(w, r, http.StatusBadRequest, "Invalid rule", "Choose a rule kind and enter one rule value.")
		return
	}
	kind := r.PostForm.Get("kind")
	validKind := false
	for _, known := range ruleKinds {
		if kind == known.Kind {
			validKind = true
			break
		}
	}
	value := strings.TrimSpace(r.PostForm.Get("value"))
	if !validKind || value == "" || len(value) > 256 {
		h.renderError(w, r, http.StatusBadRequest, "Invalid rule", "Choose a valid rule kind and a non-empty rule up to 256 characters.")
		return
	}
	action := "fake_players.add"
	if operation == "remove" {
		action = "fake_players.remove"
	}
	ctx, cancel := context.WithTimeout(r.Context(), 20*time.Second)
	defer cancel()
	response, err := h.broker.CallV4(ctx, action, map[string]any{"kind": kind, "value": value})
	if err != nil {
		h.renderError(w, r, http.StatusBadGateway, "Rule update failed", describeTransportError(err))
		return
	}
	if !response.OK {
		h.renderBotBrokerFailure(w, r, "Rule update failed", response)
		return
	}
	changed, ok := response.Result["changed"].(bool)
	if !ok {
		h.renderError(w, r, http.StatusBadGateway, "Rule update failed", "The bot service returned an invalid rule response.")
		return
	}
	notice := "No change; that rule was not present."
	if operation == "add" {
		if changed {
			notice = "Fake-player rule added."
		} else {
			notice = "No change; that rule already exists."
		}
	} else if changed {
		notice = "Fake-player rule removed."
	}
	h.botPage(w, r, csrf, http.StatusOK, notice)
}

func (h *Handler) handleFakePlayerAdd(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if ok {
		h.editFakeRule(w, r, csrf, "add")
	}
}

func (h *Handler) handleFakePlayerRemove(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if ok {
		h.editFakeRule(w, r, csrf, "remove")
	}
}
