package httpui

import (
	"net/http"
	"net/url"
	"strings"
	"testing"

	"bouloulou/web/internal/broker"
)

func TestBackupInventoryAndScheduleRequireSessionAndCSRF(t *testing.T) {
	e := newTestEnv(t)
	if got := e.get("/backups"); got.Code != http.StatusSeeOther {
		t.Fatalf("unauthenticated inventory = %d", got.Code)
	}
	if got := e.post("/backups/schedule", url.Values{"schedule": {"disabled"}}); got.Code != http.StatusSeeOther {
		t.Fatalf("unauthenticated schedule = %d", got.Code)
	}
	e.broker.setOperation(func(action string) (broker.Response, error) {
		switch action {
		case "backup.list":
			return broker.Response{Version: 3, OK: true, Result: map[string]any{
				"backups": []any{map[string]any{"id": "minecraft_2026-12-31_07-00", "size_bytes": float64(2048)}},
			}}, nil
		case "backup.schedule_get":
			return broker.Response{Version: 3, OK: true, Result: map[string]any{"schedule": "daily"}}, nil
		case "backup.schedule_set":
			return broker.Response{Version: 3, OK: true, Result: map[string]any{"schedule": "disabled"}}, nil
		}
		return errorResult("bad_request", "Unknown backup action"), nil
	})
	session := e.login()
	got := e.get("/backups", session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "minecraft_2026-12-31_07-00") ||
		!strings.Contains(got.Body.String(), "2 KiB") || !strings.Contains(got.Body.String(), "Daily at 07:00") {
		t.Fatalf("inventory/schedule missing: %d %s", got.Code, truncate(got.Body.String(), 350))
	}
	e.broker.resetCalls()
	if got := e.post("/backups/schedule", url.Values{"schedule": {"disabled"}}, session); got.Code != http.StatusForbidden {
		t.Fatalf("schedule without CSRF = %d", got.Code)
	}
	if got := e.post("/backups/schedule", url.Values{
		"schedule": {"custom"}, "csrf_token": {e.csrfFor(session)},
	}, session); got.Code != http.StatusBadRequest {
		t.Fatalf("custom schedule accepted = %d", got.Code)
	}
	if len(e.broker.callList()) != 0 {
		t.Fatalf("rejected schedule reached broker: %v", e.broker.callList())
	}
	got = e.post("/backups/schedule", url.Values{
		"schedule": {"disabled"}, "csrf_token": {e.csrfFor(session)},
	}, session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "Disabled") {
		t.Fatalf("schedule update missing: %d %s", got.Code, truncate(got.Body.String(), 300))
	}
}

func backupTestOperation(t *testing.T, extra func(action string, args any) (broker.Response, bool)) func(action string) (broker.Response, error) {
	return func(action string) (broker.Response, error) {
		switch action {
		case "backup.list":
			return broker.Response{Version: 3, OK: true, Result: map[string]any{
				"backups": []any{map[string]any{"id": "minecraft_2026-12-31_07-00", "size_bytes": float64(2048)}},
			}}, nil
		case "backup.schedule_get":
			return broker.Response{Version: 3, OK: true, Result: map[string]any{"schedule": "daily"}}, nil
		}
		if extra != nil {
			if response, handled := extra(action, nil); handled {
				return response, nil
			}
		}
		return errorResult("bad_request", "Unknown backup action"), nil
	}
}

func TestBackupCreateAndDeleteRequireCSRFAndConfirmation(t *testing.T) {
	e := newTestEnv(t)
	id := "minecraft_2026-12-31_07-00"
	operation := backupTestOperation(t, func(action string, args any) (broker.Response, bool) {
		switch action {
		case "backup.create":
			return broker.Response{Version: 3, OK: true, Result: map[string]any{"created": id}}, true
		case "backup.delete":
			return broker.Response{Version: 3, OK: true, Result: map[string]any{"deleted": id}}, true
		}
		return broker.Response{}, false
	})
	e.broker.setOperation(operation)
	if got := e.post("/backups/create", url.Values{"confirm": {"yes"}}); got.Code != http.StatusSeeOther {
		t.Fatalf("unauthenticated create = %d", got.Code)
	}
	session := e.login()
	csrf := e.csrfFor(session)
	e.broker.resetCalls()
	if got := e.post("/backups/create", url.Values{"confirm": {"yes"}}, session); got.Code != http.StatusForbidden {
		t.Fatalf("create without CSRF = %d", got.Code)
	}
	if got := e.post("/backups/create", url.Values{"csrf_token": {csrf}}, session); got.Code != http.StatusBadRequest {
		t.Fatalf("create without confirmation = %d", got.Code)
	}
	if len(e.broker.callList()) != 0 {
		t.Fatalf("rejected create reached broker: %v", e.broker.callList())
	}
	got := e.post("/backups/create", url.Values{"csrf_token": {csrf}, "confirm": {"yes"}}, session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "Backup created: "+id) ||
		!strings.Contains(got.Body.String(), "minecraft_2026-12-31_07-00") {
		t.Fatalf("create missing notice/inventory: %d %s", got.Code, truncate(got.Body.String(), 400))
	}
	if len(e.broker.callList()) == 0 || e.broker.callList()[0] != "backup.create" {
		t.Fatalf("create not dispatched: %v", e.broker.callList())
	}

	e.broker.resetCalls()
	if got := e.post("/backups/delete", url.Values{"id": {id}, "confirm": {"yes"}}, session); got.Code != http.StatusForbidden {
		t.Fatalf("delete without CSRF = %d", got.Code)
	}
	if got := e.post("/backups/delete", url.Values{"csrf_token": {csrf}, "id": {id}}, session); got.Code != http.StatusBadRequest {
		t.Fatalf("delete without confirmation = %d", got.Code)
	}
	if got := e.post("/backups/delete", url.Values{"csrf_token": {csrf}, "id": {"../" + id}, "confirm": {"yes"}}, session); got.Code != http.StatusBadRequest {
		t.Fatalf("invalid delete id = %d", got.Code)
	}
	if len(e.broker.callList()) != 0 {
		t.Fatalf("rejected delete reached broker: %v", e.broker.callList())
	}
	got = e.post("/backups/delete", url.Values{"csrf_token": {csrf}, "id": {id}, "confirm": {"yes"}}, session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "Backup deleted: "+id) {
		t.Fatalf("delete missing notice: %d %s", got.Code, truncate(got.Body.String(), 300))
	}
	if calls := e.broker.callList(); len(calls) == 0 || calls[0] != "backup.delete" {
		t.Fatalf("delete not dispatched first: %v", calls)
	}
	args, ok := e.broker.argList()[0].(map[string]any)
	if !ok || args["id"] != id {
		t.Fatalf("delete args = %#v", e.broker.argList()[0])
	}
}

func TestBackupRestoreRequiresValidationTokenAndConfirmation(t *testing.T) {
	e := newTestEnv(t)
	id := "minecraft_2026-12-31_07-00"
	token := "abcdefghijklmnopqrstuvwxyz1234567890"
	operation := backupTestOperation(t, func(action string, args any) (broker.Response, bool) {
		switch action {
		case "backup.restore_validate":
			return broker.Response{Version: 3, OK: true, Result: map[string]any{
				"id": id, "token": token,
			}}, true
		case "backup.restore":
			return broker.Response{Version: 3, OK: true, Result: map[string]any{"restored": id}}, true
		}
		return broker.Response{}, false
	})
	e.broker.setOperation(operation)
	session := e.login()
	csrf := e.csrfFor(session)
	e.broker.resetCalls()
	if got := e.post("/backups/restore/validate", url.Values{"id": {id}}, session); got.Code != http.StatusForbidden {
		t.Fatalf("validate without CSRF = %d", got.Code)
	}
	if got := e.post("/backups/restore/validate", url.Values{"csrf_token": {csrf}, "id": {"bad"}}, session); got.Code != http.StatusBadRequest {
		t.Fatalf("validate invalid id = %d", got.Code)
	}
	if len(e.broker.callList()) != 0 {
		t.Fatalf("rejected validation reached broker: %v", e.broker.callList())
	}
	got := e.post("/backups/restore/validate", url.Values{"csrf_token": {csrf}, "id": {id}}, session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), `name="token" value="`+token+`"`) ||
		!strings.Contains(got.Body.String(), "Confirm restore") {
		t.Fatalf("validation confirmation missing: %d %s", got.Code, truncate(got.Body.String(), 450))
	}
	if calls := e.broker.callList(); len(calls) == 0 || calls[0] != "backup.restore_validate" {
		t.Fatalf("validation not dispatched: %v", calls)
	}

	e.broker.resetCalls()
	if got := e.post("/backups/restore", url.Values{
		"id": {id}, "token": {token}, "confirm": {"yes"},
	}, session); got.Code != http.StatusForbidden {
		t.Fatalf("restore without CSRF = %d", got.Code)
	}
	if got := e.post("/backups/restore", url.Values{
		"csrf_token": {csrf}, "id": {id}, "token": {token},
	}, session); got.Code != http.StatusBadRequest {
		t.Fatalf("restore without confirmation = %d", got.Code)
	}
	if got := e.post("/backups/restore", url.Values{
		"csrf_token": {csrf}, "id": {id}, "token": {"short"}, "confirm": {"yes"},
	}, session); got.Code != http.StatusBadRequest {
		t.Fatalf("restore with invalid token = %d", got.Code)
	}
	if len(e.broker.callList()) != 0 {
		t.Fatalf("rejected restore reached broker: %v", e.broker.callList())
	}
	got = e.post("/backups/restore", url.Values{
		"csrf_token": {csrf}, "id": {id}, "token": {token}, "confirm": {"yes"},
	}, session)
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "Backup restored: "+id) {
		t.Fatalf("restore missing notice: %d %s", got.Code, truncate(got.Body.String(), 300))
	}
	if calls := e.broker.callList(); len(calls) == 0 || calls[0] != "backup.restore" {
		t.Fatalf("restore not dispatched first: %v", calls)
	}
	args, ok := e.broker.argList()[0].(map[string]any)
	if !ok || args["id"] != id || args["token"] != token {
		t.Fatalf("restore args = %#v", e.broker.argList()[0])
	}
}
