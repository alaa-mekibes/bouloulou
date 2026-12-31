package httpui

import (
	"net/http"
	"net/url"
	"strings"
	"testing"

	"bouloulou/web/internal/broker"
)

func botTestOperation(installed, running bool, extra func(action string) (broker.Response, bool)) func(action string) (broker.Response, error) {
	return func(action string) (broker.Response, error) {
		if action == "bot.status" {
			return broker.Response{Version: 4, OK: true, Result: map[string]any{
				"installed": installed, "running": running,
			}}, nil
		}
		if !installed {
			return errorResult("not_installed", "The Telegram bot is not installed."), nil
		}
		switch action {
		case "bot.settings_get_masked":
			return broker.Response{Version: 4, OK: true, Result: map[string]any{
				"installed": true, "token_configured": true, "chat_id": "42",
				"group_chat_id": "", "language": "en", "languages": []any{"ar", "en"},
			}}, nil
		case "backup_permissions.get":
			return broker.Response{Version: 4, OK: true, Result: map[string]any{
				"mode": "players", "players": []any{"alex"}, "allow_all": false, "configured": true,
			}}, nil
		case "fake_players.list":
			return broker.Response{Version: 4, OK: true, Result: map[string]any{
				"rules": map[string]any{
					"names": []any{"Bot"}, "prefixes": []any{}, "suffixes": []any{}, "patterns": []any{},
				},
			}}, nil
		}
		if extra != nil {
			if response, handled := extra(action); handled {
				return response, nil
			}
		}
		return errorResult("bad_request", "Unknown bot action"), nil
	}
}

func TestBotPageRequiresSessionAndShowsCliInstructionsWhenAbsent(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setOperation(botTestOperation(false, false, nil))
	if got := e.get("/bot"); got.Code != http.StatusSeeOther {
		t.Fatalf("unauthenticated bot page = %d", got.Code)
	}
	if got := e.post("/bot/restart", nil); got.Code != http.StatusSeeOther {
		t.Fatalf("unauthenticated restart = %d", got.Code)
	}
	e.broker.resetCalls()
	got := e.get("/bot", e.login())
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "bll") ||
		strings.Contains(got.Body.String(), `action="/bot/settings"`) {
		t.Fatalf("absent bot page = %d %s", got.Code, truncate(got.Body.String(), 400))
	}
	if calls := e.broker.callList(); len(calls) != 1 || calls[0] != "bot.status" {
		t.Fatalf("absent bot made extra calls: %v", calls)
	}
}

func TestBotSettingsNeverRenderTokenAndRequireConfirmationAndCSRF(t *testing.T) {
	e := newTestEnv(t)
	operation := botTestOperation(true, true, func(action string) (broker.Response, bool) {
		switch action {
		case "bot.restart":
			return broker.Response{Version: 4, OK: true, Result: map[string]any{"restarted": true}}, true
		case "bot.configure_existing":
			return broker.Response{Version: 4, OK: true, Result: map[string]any{
				"configured": true, "restarted": true,
			}}, true
		}
		return broker.Response{}, false
	})
	e.broker.setOperation(operation)
	session := e.login()
	csrf := e.csrfFor(session)
	e.broker.resetCalls()
	got := e.get("/bot", session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "Configured (hidden)") ||
		!strings.Contains(got.Body.String(), "Running") || !strings.Contains(got.Body.String(), "Listed players only") {
		t.Fatalf("bot page missing settings/permissions: %d %s", got.Code, truncate(got.Body.String(), 500))
	}

	e.broker.resetCalls()
	if got := e.post("/bot/settings", url.Values{
		"language": {"en"}, "token": {"123:new_TOKEN"}, "confirm_token": {"yes"},
	}, session); got.Code != http.StatusForbidden {
		t.Fatalf("settings without CSRF = %d", got.Code)
	}
	if got := e.post("/bot/settings", url.Values{
		"csrf_token": {csrf}, "language": {"en"}, "token": {"123:new_TOKEN"},
	}, session); got.Code != http.StatusBadRequest {
		t.Fatalf("token without confirmation = %d", got.Code)
	}
	if got := e.post("/bot/settings", url.Values{
		"csrf_token": {csrf}, "language": {"en"}, "token": {"not-a-token"},
		"confirm_token": {"yes"},
	}, session); got.Code != http.StatusBadRequest {
		t.Fatalf("invalid token accepted = %d", got.Code)
	}
	if len(e.broker.callList()) != 0 {
		t.Fatalf("rejected settings reached broker: %v", e.broker.callList())
	}
	got = e.post("/bot/settings", url.Values{
		"csrf_token": {csrf}, "language": {"ar"}, "token": {"123:new_TOKEN"},
		"confirm_token": {"yes"}, "chat_id": {"42"}, "group_chat_id": {""},
	}, session)
	if got.Code != http.StatusOK || strings.Contains(got.Body.String(), "new_TOKEN") ||
		!strings.Contains(got.Body.String(), "Bot settings saved and the service restarted.") {
		t.Fatalf("settings update leaked token or missed notice: %d %s", got.Code, truncate(got.Body.String(), 500))
	}
	if calls := e.broker.callList(); len(calls) == 0 || calls[0] != "bot.configure_existing" {
		t.Fatalf("settings not dispatched first: %v", calls)
	}
	args, ok := e.broker.argList()[0].(map[string]any)
	if !ok || args["token"] != "123:new_TOKEN" || args["confirm_token"] != true ||
		args["language"] != "ar" || args["group_chat_id"] != "" {
		t.Fatalf("settings args = %#v", e.broker.argList()[0])
	}

	e.broker.resetCalls()
	got = e.post("/bot/restart", url.Values{"csrf_token": {csrf}}, session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "Bot service restarted.") {
		t.Fatalf("restart response = %d %s", got.Code, truncate(got.Body.String(), 300))
	}
}

func TestBotPermissionsAndFakeRulesDispatchValidatedArguments(t *testing.T) {
	e := newTestEnv(t)
	operation := botTestOperation(true, true, func(action string) (broker.Response, bool) {
		switch action {
		case "backup_permissions.set":
			return broker.Response{Version: 4, OK: true, Result: map[string]any{
				"mode": "players", "players": []any{"alex", "sam"}, "allow_all": false, "configured": true,
			}}, true
		case "fake_players.add":
			return broker.Response{Version: 4, OK: true, Result: map[string]any{"changed": true}}, true
		case "fake_players.remove":
			return broker.Response{Version: 4, OK: true, Result: map[string]any{"changed": false}}, true
		}
		return broker.Response{}, false
	})
	e.broker.setOperation(operation)
	session := e.login()
	csrf := e.csrfFor(session)
	e.broker.resetCalls()
	if got := e.post("/bot/permissions", url.Values{
		"mode": {"players"}, "players": {"alex, sam", "evil"},
	}, session); got.Code != http.StatusForbidden {
		t.Fatalf("permissions without CSRF = %d", got.Code)
	}
	if got := e.post("/bot/permissions", url.Values{
		"csrf_token": {csrf}, "mode": {"players"},
	}, session); got.Code != http.StatusBadRequest {
		t.Fatalf("players mode without names = %d", got.Code)
	}
	if got := e.post("/bot/fake-players/add", url.Values{
		"csrf_token": {csrf}, "kind": {"bad"}, "value": {"x"},
	}, session); got.Code != http.StatusBadRequest {
		t.Fatalf("invalid fake rule kind = %d", got.Code)
	}
	if len(e.broker.callList()) != 0 {
		t.Fatalf("rejected bot management reached broker: %v", e.broker.callList())
	}
	got := e.post("/bot/permissions", url.Values{
		"csrf_token": {csrf}, "mode": {"players"}, "players": {"alex, sam, alex"},
	}, session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "Backup permissions saved.") {
		t.Fatalf("permissions update = %d %s", got.Code, truncate(got.Body.String(), 300))
	}
	if calls := e.broker.callList(); len(calls) == 0 || calls[0] != "backup_permissions.set" {
		t.Fatalf("permissions not dispatched: %v", calls)
	}
	args, ok := e.broker.argList()[0].(map[string]any)
	players, _ := args["players"].([]string)
	if !ok || args["mode"] != "players" || len(players) != 2 || players[0] != "alex" || players[1] != "sam" {
		t.Fatalf("permissions args = %#v", e.broker.argList()[0])
	}

	e.broker.resetCalls()
	got = e.post("/bot/fake-players/add", url.Values{
		"csrf_token": {csrf}, "kind": {"patterns"}, "value": {` ^Bot[0-9]+$ `},
	}, session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "Fake-player rule added.") {
		t.Fatalf("add fake rule = %d %s", got.Code, truncate(got.Body.String(), 300))
	}
	args, ok = e.broker.argList()[0].(map[string]any)
	if !ok || args["kind"] != "patterns" || args["value"] != `^Bot[0-9]+$` {
		t.Fatalf("add fake rule args = %#v", e.broker.argList()[0])
	}
	e.broker.resetCalls()
	got = e.post("/bot/fake-players/remove", url.Values{
		"csrf_token": {csrf}, "kind": {"names"}, "value": {"Missing"},
	}, session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "No change") {
		t.Fatalf("remove missing rule = %d %s", got.Code, truncate(got.Body.String(), 300))
	}
}

func TestBotPageHandlesBrokerFailuresWithoutMutation(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setOperation(func(action string) (broker.Response, error) {
		if action == "bot.status" {
			return broker.Response{Version: 4, OK: true, Result: map[string]any{
				"installed": true, "running": true,
			}}, nil
		}
		return errorResult("invalid_config", "The bot configuration is unavailable or invalid."), nil
	})
	got := e.get("/bot", e.login())
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "unavailable or invalid") {
		t.Fatalf("invalid config page = %d %s", got.Code, truncate(got.Body.String(), 300))
	}
	e.broker.setOperation(func(action string) (broker.Response, error) {
		return errorResult("busy", "Another server operation is in progress."), nil
	})
	session := e.login()
	csrf := e.csrfFor(session)
	got = e.post("/bot/settings", url.Values{"csrf_token": {csrf}, "language": {"en"}}, session)
	if got.Code != http.StatusConflict && got.Code != http.StatusBadGateway {
		t.Fatalf("broker failure status = %d %s", got.Code, truncate(got.Body.String(), 200))
	}
}
