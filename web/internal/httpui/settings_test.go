package httpui

import (
	"net/http"
	"net/url"
	"reflect"
	"strings"
	"testing"

	"bouloulou/web/internal/broker"
)

const settingsTestVersion = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

func settingsTestValues(motd string) map[string]any {
	return map[string]any{
		"motd": motd, "max-players": float64(20), "difficulty": "easy",
		"gamemode": "survival", "pvp": true, "spawn-protection": float64(16),
		"allow-nether": true, "enable-command-block": false, "force-gamemode": false,
		"view-distance": float64(10), "simulation-distance": float64(10),
	}
}

func settingsTestForm(csrf string) url.Values {
	return url.Values{
		"csrf_token": {csrf}, "version": {settingsTestVersion},
		"motd": {"New MOTD"}, "max-players": {"20"}, "difficulty": {"easy"},
		"gamemode": {"survival"}, "spawn-protection": {"16"},
		"view-distance": {"10"}, "simulation-distance": {"10"},
		"pvp": {"true"}, "allow-nether": {"true"},
	}
}

func settingsOperation(t *testing.T, mutate func(action string, args any) (broker.Response, bool)) func(string) (broker.Response, error) {
	t.Helper()
	return func(action string) (broker.Response, error) {
		switch action {
		case "bouloulou.version":
			return broker.Response{Version: 5, OK: true, Result: map[string]any{"version": "v1.5.2"}}, nil
		case "bouloulou.update_availability":
			return broker.Response{Version: 5, OK: true, Result: map[string]any{
				"status": "available", "installed": "v1.5.2", "latest": "v1.6.0",
			}}, nil
		case "server.settings_get":
			return broker.Response{Version: 5, OK: true, Result: map[string]any{
				"settings": settingsTestValues("Old MOTD"), "version": settingsTestVersion,
				"restart_required": false,
			}}, nil
		}
		if mutate != nil {
			if response, handled := mutate(action, nil); handled {
				return response, nil
			}
		}
		return errorResult("bad_request", "Unknown settings action"), nil
	}
}

func TestSettingsPageShowsTypedValuesAndReleaseStatus(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setOperation(settingsOperation(t, nil))
	if got := e.get("/settings"); got.Code != http.StatusSeeOther {
		t.Fatalf("unauthenticated settings = %d", got.Code)
	}
	got := e.get("/settings", e.login())
	body := got.Body.String()
	if got.Code != http.StatusOK || !strings.Contains(body, "Old MOTD") ||
		!strings.Contains(body, "v1.5.2") || !strings.Contains(body, "v1.6.0") ||
		!strings.Contains(body, "bll") || !strings.Contains(body, "/settings/validate") {
		t.Fatalf("settings page = %d %s", got.Code, truncate(body, 500))
	}
	calls := e.broker.callList()
	if !reflect.DeepEqual(calls, []string{"bouloulou.version", "bouloulou.update_availability", "server.settings_get"}) {
		t.Fatalf("settings calls = %v", calls)
	}
}

func TestSettingsPageShowsUnavailableAndUnknownStates(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setOperation(func(action string) (broker.Response, error) {
		switch action {
		case "bouloulou.version":
			return broker.Response{Version: 5, OK: true, Result: map[string]any{"version": "unknown"}}, nil
		case "bouloulou.update_availability":
			return broker.Response{Version: 5, OK: true, Result: map[string]any{"status": "unknown", "installed": "unknown", "latest": nil}}, nil
		case "server.settings_get":
			return errorResult("unavailable", "Start Minecraft first"), nil
		}
		return errorResult("bad_request", "Unknown"), nil
	})
	got := e.get("/settings", e.login())
	body := got.Body.String()
	if got.Code != http.StatusOK || !strings.Contains(body, "Update availability is unknown") ||
		!strings.Contains(body, "Start the server once") {
		t.Fatalf("settings unavailable state = %d %s", got.Code, truncate(body, 400))
	}
}

func TestSettingsValidateRequiresAuthCSRFAndValidTypedForm(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setOperation(settingsOperation(t, func(action string, args any) (broker.Response, bool) {
		if action == "server.settings_validate" {
			return broker.Response{Version: 5, OK: true, Result: map[string]any{
				"settings": settingsTestValues("New MOTD"), "version": settingsTestVersion,
				"changes": []any{map[string]any{"key": "motd", "old": "Old MOTD", "new": "New MOTD"}},
				"restart_required": true,
			}}, true
		}
		return broker.Response{}, false
	}))
	session := e.login()
	csrf := e.csrfFor(session)
	if got := e.post("/settings/validate", settingsTestForm(csrf)); got.Code != http.StatusSeeOther {
		t.Fatalf("unauthenticated validate = %d", got.Code)
	}
	e.broker.resetCalls()
	if got := e.post("/settings/validate", settingsTestForm("wrong"), session); got.Code != http.StatusForbidden {
		t.Fatalf("validate without CSRF = %d", got.Code)
	}
	for name, mutate := range map[string]func(url.Values){
		"missing field": func(values url.Values) { values.Del("motd") },
		"bad number":   func(values url.Values) { values.Set("view-distance", "99") },
		"bad checkbox": func(values url.Values) { values.Set("pvp", "yes") },
		"bad version":  func(values url.Values) { values.Set("version", "short") },
	} {
		t.Run(name, func(t *testing.T) {
			values := settingsTestForm(csrf)
			mutate(values)
			if got := e.post("/settings/validate", values, session); got.Code != http.StatusBadRequest {
				t.Fatalf("invalid validate = %d", got.Code)
			}
		})
	}
	if len(e.broker.callList()) != 0 {
		t.Fatalf("rejected validation reached broker: %v", e.broker.callList())
	}
	got := e.post("/settings/validate", settingsTestForm(csrf), session)
	body := got.Body.String()
	if got.Code != http.StatusOK || !strings.Contains(body, "Old MOTD") ||
		!strings.Contains(body, "New MOTD") || !strings.Contains(body, "requires a Minecraft server restart") ||
		!strings.Contains(body, `action="/settings/apply"`) {
		t.Fatalf("validate preview = %d %s", got.Code, truncate(body, 550))
	}
	if calls := e.broker.callList(); len(calls) == 0 || calls[0] != "server.settings_validate" {
		t.Fatalf("validate dispatch calls = %v", calls)
	}
	args, ok := e.broker.argList()[0].(map[string]any)
	if !ok || args["version"] != settingsTestVersion {
		t.Fatalf("validate args = %#v", e.broker.argList()[0])
	}
	settings, ok := args["settings"].(map[string]any)
	if !ok || settings["motd"] != "New MOTD" || settings["max-players"] != 20 ||
		settings["pvp"] != true || settings["enable-command-block"] != false {
		t.Fatalf("validate settings args = %#v", args["settings"])
	}
}

func TestSettingsValidateConflictReturns409(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setOperation(settingsOperation(t, func(action string, args any) (broker.Response, bool) {
		if action == "server.settings_validate" {
			return errorResult("conflict", "Settings changed; reload before applying."), true
		}
		return broker.Response{}, false
	}))
	session := e.login()
	got := e.post("/settings/validate", settingsTestForm(e.csrfFor(session)), session)
	if got.Code != http.StatusConflict || !strings.Contains(got.Body.String(), "Settings changed") {
		t.Fatalf("stale validation = %d %s", got.Code, truncate(got.Body.String(), 300))
	}
}

func TestSettingsApplyRequiresCSRFAndShowsRestartNotice(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setOperation(settingsOperation(t, func(action string, args any) (broker.Response, bool) {
		if action == "server.settings_apply" {
			return broker.Response{Version: 5, OK: true, Result: map[string]any{
				"settings": settingsTestValues("New MOTD"), "version": settingsTestVersion,
				"changes": []any{map[string]any{"key": "motd", "old": "Old MOTD", "new": "New MOTD"}},
				"restart_required": true,
			}}, true
		}
		return broker.Response{}, false
	}))
	session := e.login()
	csrf := e.csrfFor(session)
	if got := e.post("/settings/apply", settingsTestForm(csrf)); got.Code != http.StatusSeeOther {
		t.Fatalf("unauthenticated apply = %d", got.Code)
	}
	e.broker.resetCalls()
	if got := e.post("/settings/apply", settingsTestForm("wrong"), session); got.Code != http.StatusForbidden {
		t.Fatalf("apply without CSRF = %d", got.Code)
	}
	if len(e.broker.callList()) != 0 {
		t.Fatalf("rejected apply reached broker: %v", e.broker.callList())
	}
	got := e.post("/settings/apply", settingsTestForm(csrf), session)
	body := got.Body.String()
	if got.Code != http.StatusOK || !strings.Contains(body, "Settings applied") ||
		!strings.Contains(body, "Restart the Minecraft server") ||
		!strings.Contains(body, "Old MOTD") {
		t.Fatalf("apply page = %d %s", got.Code, truncate(body, 500))
	}
	if calls := e.broker.callList(); len(calls) == 0 || calls[0] != "server.settings_apply" {
		t.Fatalf("apply calls = %v", calls)
	}
}

func TestSettingsRejectsMalformedBrokerSettingsAndChanges(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setOperation(func(action string) (broker.Response, error) {
		switch action {
		case "bouloulou.version":
			return broker.Response{Version: 5, OK: true, Result: map[string]any{"version": "v1.5.2"}}, nil
		case "bouloulou.update_availability":
			return broker.Response{Version: 5, OK: true, Result: map[string]any{"status": "current", "installed": "v1.5.2", "latest": "v1.5.2"}}, nil
		case "server.settings_get":
			return broker.Response{Version: 5, OK: true, Result: map[string]any{
				"settings": map[string]any{"motd": "only one"}, "version": settingsTestVersion,
			}}, nil
		}
		return errorResult("bad_request", "Unknown"), nil
	})
	body := e.get("/settings", e.login()).Body.String()
	if !strings.Contains(body, "unavailable or malformed") || strings.Contains(body, "only one") {
		t.Fatalf("malformed settings rendered: %s", truncate(body, 400))
	}
	e.broker.setOperation(settingsOperation(t, func(action string, args any) (broker.Response, bool) {
		if action == "server.settings_validate" {
			return broker.Response{Version: 5, OK: true, Result: map[string]any{
				"settings": settingsTestValues("New MOTD"), "version": settingsTestVersion,
				"changes": []any{map[string]any{"key": "motd", "old": "Old MOTD", "new": "New MOTD"}},
				"restart_required": false,
			}}, true
		}
		return broker.Response{}, false
	}))
	session := e.login()
	got := e.post("/settings/validate", settingsTestForm(e.csrfFor(session)), session)
	if got.Code != http.StatusBadGateway {
		t.Fatalf("inconsistent changes status = %d %s", got.Code, truncate(got.Body.String(), 300))
	}
}
