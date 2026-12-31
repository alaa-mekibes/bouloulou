package auth

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func errorsIs(err, target error) bool { return errors.Is(err, target) }

func setFakeClock(store *Store, clock *time.Time) {
	store.now = func() time.Time { return *clock }
}

func adminCount(t *testing.T, store *Store) int {
	t.Helper()
	return countRows(t, store, "SELECT COUNT(*) FROM admin")
}

func TestLoginThrottleSurvivesRestart(t *testing.T) {
	path := filepath.Join(t.TempDir(), "dashboard.db")
	store, err := Open(path)
	if err != nil {
		t.Fatalf("Open: %v", err)
	}
	password := []byte("throttle test password")
	if err := store.Bootstrap(password); err != nil {
		t.Fatalf("Bootstrap: %v", err)
	}
	clock := time.Unix(1_800_000_000, 0)
	setFakeClock(store, &clock)
	lockedPeer := "203.0.113.7"
	otherPeer := "203.0.113.8"

	for i := 0; i < maxLoginFailures; i++ {
		ok, err := store.Verify([]byte("wrong password"), lockedPeer)
		if err != nil || ok {
			t.Fatalf("attempt %d = %v, %v; want false, nil", i, ok, err)
		}
	}
	// Once the threshold is reached, even the correct password is rejected.
	if ok, err := store.Verify(password, lockedPeer); err != nil || ok {
		t.Fatalf("Verify(correct, locked peer) = %v, %v; want false, nil", ok, err)
	}
	// Another peer is throttled independently.
	if ok, err := store.Verify(password, otherPeer); err != nil || !ok {
		t.Fatalf("Verify(correct, other peer) = %v, %v; want true, nil", ok, err)
	}

	// Restart the service: the lockout persists.
	if err := store.Close(); err != nil {
		t.Fatalf("Close: %v", err)
	}
	restarted, err := Open(path)
	if err != nil {
		t.Fatalf("reopen: %v", err)
	}
	defer restarted.Close()
	setFakeClock(restarted, &clock)
	if ok, err := restarted.Verify(password, lockedPeer); err != nil || ok {
		t.Fatalf("Verify(correct, locked peer after restart) = %v, %v; want false, nil", ok, err)
	}
	clock = clock.Add(loginLockout - time.Second)
	if ok, err := restarted.Verify(password, lockedPeer); err != nil || ok {
		t.Fatalf("Verify(correct, locked peer before deadline) = %v, %v; want false, nil", ok, err)
	}
	clock = clock.Add(2 * time.Second)
	if ok, err := restarted.Verify(password, lockedPeer); err != nil || !ok {
		t.Fatalf("Verify(correct, after lockout) = %v, %v; want true, nil", ok, err)
	}

	// A successful login clears prior failures for that peer.
	for i := 0; i < maxLoginFailures-1; i++ {
		if ok, _ := restarted.Verify([]byte("wrong password"), otherPeer); ok {
			t.Fatal("wrong password accepted")
		}
	}
	if ok, err := restarted.Verify(password, otherPeer); err != nil || !ok {
		t.Fatalf("Verify(correct after some failures) = %v, %v; want true, nil", ok, err)
	}
	if ok, _ := restarted.Verify([]byte("wrong password"), otherPeer); ok {
		t.Fatal("wrong password accepted after reset")
	}
	if ok, err := restarted.Verify(password, otherPeer); err != nil || !ok {
		t.Fatalf("Verify(correct after single new failure) = %v, %v; want true, nil", ok, err)
	}

	// Without an administrator, Verify does not reveal account absence and
	// does not panic; it simply rejects.
	emptyPath := filepath.Join(t.TempDir(), "empty.db")
	empty, err := Open(emptyPath)
	if err != nil {
		t.Fatalf("Open empty: %v", err)
	}
	defer empty.Close()
	setFakeClock(empty, &clock)
	for i := 0; i < maxLoginFailures+1; i++ {
		if ok, err := empty.Verify(password, "203.0.113.9"); err != nil || ok {
			t.Fatalf("Verify without admin = %v, %v; want false, nil", ok, err)
		}
	}
}

func TestSessionExpiryAndTokenDigest(t *testing.T) {
	path := filepath.Join(t.TempDir(), "dashboard.db")
	store, err := Open(path)
	if err != nil {
		t.Fatalf("Open: %v", err)
	}
	if err := store.Bootstrap([]byte("session test password")); err != nil {
		t.Fatalf("Bootstrap: %v", err)
	}
	clock := time.Unix(1_800_000_000, 0)
	setFakeClock(store, &clock)

	rawToken, err := store.CreateSession(1)
	if err != nil {
		t.Fatalf("CreateSession: %v", err)
	}
	if len(rawToken) < 32 {
		t.Fatalf("raw token length = %d, want at least 32", len(rawToken))
	}
	var storedDigest, storedCSRF string
	if err := store.db.QueryRow("SELECT token_hash, csrf_token FROM sessions").Scan(&storedDigest, &storedCSRF); err != nil {
		t.Fatalf("read session row: %v", err)
	}
	sum := sha256.Sum256([]byte(rawToken))
	wantDigest := hex.EncodeToString(sum[:])
	if storedDigest != wantDigest {
		t.Fatalf("stored digest = %q, want sha256 hex %q", storedDigest, wantDigest)
	}
	if storedDigest == rawToken {
		t.Fatal("raw session token stored in database")
	}
	if storedCSRF == "" {
		t.Fatal("empty csrf token stored")
	}

	adminID, csrf, ok := store.LookupSession(rawToken)
	if !ok || adminID != 1 || csrf != storedCSRF {
		t.Fatalf("LookupSession = %d, %q, %v; want 1, %q, true", adminID, csrf, ok, storedCSRF)
	}
	if adminID, csrf, ok := store.LookupSession(rawToken + "x"); ok || adminID != 0 || csrf != "" {
		t.Fatalf("LookupSession(forged) = %d, %q, %v; want zero, false", adminID, csrf, ok)
	}
	if _, _, ok := store.LookupSession(""); ok {
		t.Fatal("empty token accepted")
	}
	if _, _, ok := store.LookupSession(string(make([]byte, maxTokenLength+1))); ok {
		t.Fatal("oversized token accepted")
	}

	secondToken, err := store.CreateSession(1)
	if err != nil {
		t.Fatalf("CreateSession second: %v", err)
	}
	if secondToken == rawToken {
		t.Fatal("duplicate raw session token")
	}
	_, secondCSRF, ok := store.LookupSession(secondToken)
	if !ok || secondCSRF == storedCSRF {
		t.Fatal("second session did not get a distinct csrf token")
	}
	if _, err := store.CreateSession(2); err == nil {
		t.Fatal("CreateSession for missing admin succeeded")
	}

	// Session survives a restart within its lifetime.
	if err := store.Close(); err != nil {
		t.Fatalf("Close: %v", err)
	}
	reopened, err := Open(path)
	if err != nil {
		t.Fatalf("reopen: %v", err)
	}
	defer reopened.Close()
	setFakeClock(reopened, &clock)
	if adminID, _, ok := reopened.LookupSession(rawToken); !ok || adminID != 1 {
		t.Fatalf("session lost across restart: %d, %v", adminID, ok)
	}
	clock = clock.Add(sessionTTL - time.Second)
	if _, _, ok := reopened.LookupSession(rawToken); !ok {
		t.Fatal("session expired one second early")
	}
	clock = clock.Add(2 * time.Second)
	if _, _, ok := reopened.LookupSession(rawToken); ok {
		t.Fatal("expired session still accepted")
	}
	if _, _, ok := reopened.LookupSession(secondToken); ok {
		t.Fatal("second expired session still accepted")
	}
}

func TestChangeAndResetRevokeAllSessions(t *testing.T) {
	fresh := openTestStore(t)
	if err := fresh.ResetPassword([]byte("new password")); !errorsIs(err, ErrNoAdmin) {
		t.Fatalf("ResetPassword without admin error = %v, want ErrNoAdmin", err)
	}

	store := openTestStore(t)
	clock := time.Unix(1_800_000_000, 0)
	setFakeClock(store, &clock)
	oldPassword := []byte("old password value")
	newPassword := []byte("new password value")
	finalPassword := []byte("final password value")
	if err := store.Bootstrap(oldPassword); err != nil {
		t.Fatalf("Bootstrap: %v", err)
	}
	first, err := store.CreateSession(1)
	if err != nil {
		t.Fatalf("CreateSession first: %v", err)
	}
	second, err := store.CreateSession(1)
	if err != nil {
		t.Fatalf("CreateSession second: %v", err)
	}

	// Wrong current password changes nothing.
	if err := store.ChangePassword([]byte("not the old password"), newPassword); !errorsIs(err, ErrInvalidCredentials) {
		t.Fatalf("ChangePassword(wrong old) error = %v, want ErrInvalidCredentials", err)
	}
	if _, _, ok := store.LookupSession(first); !ok {
		t.Fatal("session revoked by rejected password change")
	}
	if ok, _ := store.Verify(oldPassword, "198.51.100.1"); !ok {
		t.Fatal("old password changed by rejected request")
	}

	// Invalid new password changes nothing.
	oversized := make([]byte, maxPasswordLength+1)
	if err := store.ChangePassword(oldPassword, oversized); !errorsIs(err, ErrInvalidPassword) {
		t.Fatalf("ChangePassword(oversized) error = %v, want ErrInvalidPassword", err)
	}
	if _, _, ok := store.LookupSession(second); !ok {
		t.Fatal("session revoked by invalid new password")
	}

	// Successful change revokes every session and updates the hash atomically.
	if err := store.ChangePassword(oldPassword, newPassword); err != nil {
		t.Fatalf("ChangePassword: %v", err)
	}
	if _, _, ok := store.LookupSession(first); ok {
		t.Fatal("first session survived password change")
	}
	if _, _, ok := store.LookupSession(second); ok {
		t.Fatal("second session survived password change")
	}
	if got := countRows(t, store, "SELECT COUNT(*) FROM sessions"); got != 0 {
		t.Fatalf("session rows after password change = %d, want 0", got)
	}
	if ok, _ := store.Verify(oldPassword, "198.51.100.2"); ok {
		t.Fatal("old password still accepted after change")
	}
	if ok, err := store.Verify(newPassword, "198.51.100.2"); err != nil || !ok {
		t.Fatalf("Verify(new) = %v, %v; want true, nil", ok, err)
	}

	third, err := store.CreateSession(1)
	if err != nil {
		t.Fatalf("CreateSession third: %v", err)
	}
	if err := store.ResetPassword(oversized); !errorsIs(err, ErrInvalidPassword) {
		t.Fatalf("ResetPassword(oversized) error = %v, want ErrInvalidPassword", err)
	}
	if _, _, ok := store.LookupSession(third); !ok {
		t.Fatal("session revoked by rejected reset")
	}
	if err := store.ResetPassword(finalPassword); err != nil {
		t.Fatalf("ResetPassword: %v", err)
	}
	if _, _, ok := store.LookupSession(third); ok {
		t.Fatal("session survived reset")
	}
	if got := countRows(t, store, "SELECT COUNT(*) FROM sessions"); got != 0 {
		t.Fatalf("session rows after reset = %d, want 0", got)
	}
	if ok, _ := store.Verify(newPassword, "198.51.100.3"); ok {
		t.Fatal("previous password still accepted after reset")
	}
	if ok, err := store.Verify(finalPassword, "198.51.100.3"); err != nil || !ok {
		t.Fatalf("Verify(final) = %v, %v; want true, nil", ok, err)
	}
}

func TestLookupSessionRequiresExistingAdmin(t *testing.T) {
	store := openTestStore(t)
	if err := store.Bootstrap([]byte("session admin password")); err != nil {
		t.Fatalf("Bootstrap: %v", err)
	}
	token, err := store.CreateSession(1)
	if err != nil {
		t.Fatalf("CreateSession: %v", err)
	}
	if adminID, _, ok := store.LookupSession(token); !ok || adminID != 1 {
		t.Fatalf("LookupSession before admin loss = %d, %v; want 1, true", adminID, ok)
	}
	// Simulate a restored/corrupt database that lost its admin row while a
	// session survived.
	if _, err := store.db.Exec("PRAGMA foreign_keys = OFF"); err != nil {
		t.Fatalf("disable foreign keys: %v", err)
	}
	if _, err := store.db.Exec("DELETE FROM admin"); err != nil {
		t.Fatalf("delete admin: %v", err)
	}
	if _, _, ok := store.LookupSession(token); ok {
		t.Fatal("LookupSession accepted a session whose admin row is missing")
	}
}

func TestPasswordMutationRollsBackAtomically(t *testing.T) {
	store := openTestStore(t)
	clock := time.Unix(1_800_000_000, 0)
	setFakeClock(store, &clock)
	oldPassword := []byte("original password value")
	newPassword := []byte("replacement password value")
	if err := store.Bootstrap(oldPassword); err != nil {
		t.Fatalf("Bootstrap: %v", err)
	}
	token, err := store.CreateSession(1)
	if err != nil {
		t.Fatalf("CreateSession: %v", err)
	}
	for i := 0; i < 2; i++ {
		if ok, err := store.Verify([]byte("wrong password"), "192.0.2.50"); err != nil || ok {
			t.Fatalf("failed login %d = %v, %v; want false, nil", i, ok, err)
		}
	}
	var originalHash string
	if err := store.db.QueryRow("SELECT password_hash FROM admin WHERE id = 1").Scan(&originalHash); err != nil {
		t.Fatalf("read original hash: %v", err)
	}
	if got := countRows(t, store, "SELECT COUNT(*) FROM login_throttle"); got != 1 {
		t.Fatalf("throttle rows before injected failure = %d, want 1", got)
	}

	injected := errors.New("simulated interruption before commit")
	store.afterPasswordMutation = func() error { return injected }

	if err := store.ChangePassword(oldPassword, newPassword); !errorsIs(err, injected) {
		t.Fatalf("ChangePassword error = %v, want injected error", err)
	}
	if _, _, ok := store.LookupSession(token); !ok {
		t.Fatal("session revoked by interrupted password change")
	}
	var hashAfterChange string
	if err := store.db.QueryRow("SELECT password_hash FROM admin WHERE id = 1").Scan(&hashAfterChange); err != nil {
		t.Fatalf("read hash after interrupted change: %v", err)
	}
	if hashAfterChange != originalHash {
		t.Fatal("password hash changed by interrupted password change")
	}
	if got := countRows(t, store, "SELECT COUNT(*) FROM login_throttle"); got != 1 {
		t.Fatalf("throttle rows after interrupted change = %d, want 1", got)
	}

	if err := store.ResetPassword(newPassword); !errorsIs(err, injected) {
		t.Fatalf("ResetPassword error = %v, want injected error", err)
	}
	if _, _, ok := store.LookupSession(token); !ok {
		t.Fatal("session revoked by interrupted password reset")
	}
	var hashAfterReset string
	if err := store.db.QueryRow("SELECT password_hash FROM admin WHERE id = 1").Scan(&hashAfterReset); err != nil {
		t.Fatalf("read hash after interrupted reset: %v", err)
	}
	if hashAfterReset != originalHash {
		t.Fatal("password hash changed by interrupted password reset")
	}
	if got := countRows(t, store, "SELECT COUNT(*) FROM login_throttle"); got != 1 {
		t.Fatalf("throttle rows after interrupted reset = %d, want 1", got)
	}
	if ok, err := store.Verify(oldPassword, "192.0.2.51"); err != nil || !ok {
		t.Fatalf("Verify(original after interrupted mutations) = %v, %v; want true, nil", ok, err)
	}
	if ok, err := store.Verify(newPassword, "192.0.2.52"); err != nil || ok {
		t.Fatalf("Verify(replacement after interrupted mutations) = %v, %v; want false, nil", ok, err)
	}

	store.afterPasswordMutation = nil
	if err := store.ChangePassword(oldPassword, newPassword); err != nil {
		t.Fatalf("ChangePassword after clearing hook: %v", err)
	}
	if ok, err := store.Verify(newPassword, "192.0.2.53"); err != nil || !ok {
		t.Fatalf("Verify(new after successful change) = %v, %v; want true, nil", ok, err)
	}
}

func TestPasswordChangeAndResetClearThrottle(t *testing.T) {
	store := openTestStore(t)
	clock := time.Unix(1_800_000_000, 0)
	setFakeClock(store, &clock)
	oldPassword := []byte("old clearance password")
	newPassword := []byte("new clearance password")
	finalPassword := []byte("final clearance password")
	if err := store.Bootstrap(oldPassword); err != nil {
		t.Fatalf("Bootstrap: %v", err)
	}
	if _, err := store.CreateSession(1); err != nil {
		t.Fatalf("CreateSession: %v", err)
	}
	for _, peer := range []string{"198.51.100.20", "198.51.100.21"} {
		if ok, err := store.Verify([]byte("wrong password"), peer); err != nil || ok {
			t.Fatalf("failed login for %s = %v, %v; want false, nil", peer, ok, err)
		}
	}
	if got := countRows(t, store, "SELECT COUNT(*) FROM login_throttle"); got != 2 {
		t.Fatalf("throttle rows before change = %d, want 2", got)
	}
	if err := store.ChangePassword(oldPassword, newPassword); err != nil {
		t.Fatalf("ChangePassword: %v", err)
	}
	if got := countRows(t, store, "SELECT COUNT(*) FROM login_throttle"); got != 0 {
		t.Fatalf("throttle rows after change = %d, want 0", got)
	}
	if got := countRows(t, store, "SELECT COUNT(*) FROM sessions"); got != 0 {
		t.Fatalf("session rows after change = %d, want 0", got)
	}

	if _, err := store.CreateSession(1); err != nil {
		t.Fatalf("CreateSession after change: %v", err)
	}
	for _, peer := range []string{"198.51.100.22", "198.51.100.23"} {
		if ok, err := store.Verify([]byte("wrong password"), peer); err != nil || ok {
			t.Fatalf("failed login for %s = %v, %v; want false, nil", peer, ok, err)
		}
	}
	if got := countRows(t, store, "SELECT COUNT(*) FROM login_throttle"); got != 2 {
		t.Fatalf("throttle rows before reset = %d, want 2", got)
	}
	if err := store.ResetPassword(finalPassword); err != nil {
		t.Fatalf("ResetPassword: %v", err)
	}
	if got := countRows(t, store, "SELECT COUNT(*) FROM login_throttle"); got != 0 {
		t.Fatalf("throttle rows after reset = %d, want 0", got)
	}
	if got := countRows(t, store, "SELECT COUNT(*) FROM sessions"); got != 0 {
		t.Fatalf("session rows after reset = %d, want 0", got)
	}
}

func TestThrottleWindowResetsFailuresWithoutLockout(t *testing.T) {
	store := openTestStore(t)
	clock := time.Unix(1_800_000_000, 0)
	setFakeClock(store, &clock)
	password := []byte("window reset password")
	if err := store.Bootstrap(password); err != nil {
		t.Fatalf("Bootstrap: %v", err)
	}
	peer := "203.0.113.44"
	for i := 0; i < maxLoginFailures-1; i++ {
		if ok, err := store.Verify([]byte("wrong password"), peer); err != nil || ok {
			t.Fatalf("failed login %d = %v, %v; want false, nil", i, ok, err)
		}
	}
	var failures int
	var lockedUntil int64
	if err := store.db.QueryRow(
		"SELECT failures, locked_until FROM login_throttle WHERE account_id = 1 AND peer = ?", peer,
	).Scan(&failures, &lockedUntil); err != nil {
		t.Fatalf("read throttle: %v", err)
	}
	if failures != maxLoginFailures-1 || lockedUntil != 0 {
		t.Fatalf("throttle before window = failures %d, locked_until %d; want %d, 0", failures, lockedUntil, maxLoginFailures-1)
	}

	// After the 15-minute window elapses, the next failure starts a fresh
	// window instead of triggering a lockout.
	clock = clock.Add(loginFailureWindow)
	if ok, err := store.Verify([]byte("wrong password"), peer); err != nil || ok {
		t.Fatalf("failed login after window = %v, %v; want false, nil", ok, err)
	}
	if err := store.db.QueryRow(
		"SELECT failures, locked_until FROM login_throttle WHERE account_id = 1 AND peer = ?", peer,
	).Scan(&failures, &lockedUntil); err != nil {
		t.Fatalf("read throttle after window: %v", err)
	}
	if failures != 1 || lockedUntil != 0 {
		t.Fatalf("throttle after window = failures %d, locked_until %d; want 1, 0", failures, lockedUntil)
	}
	for i := 0; i < maxLoginFailures-2; i++ {
		if ok, err := store.Verify([]byte("wrong password"), peer); err != nil || ok {
			t.Fatalf("failed login in new window %d = %v, %v; want false, nil", i, ok, err)
		}
	}
	if err := store.db.QueryRow(
		"SELECT failures, locked_until FROM login_throttle WHERE account_id = 1 AND peer = ?", peer,
	).Scan(&failures, &lockedUntil); err != nil {
		t.Fatalf("read throttle in new window: %v", err)
	}
	if failures != maxLoginFailures-1 || lockedUntil != 0 {
		t.Fatalf("throttle in new window = failures %d, locked_until %d; want %d, 0", failures, lockedUntil, maxLoginFailures-1)
	}
	if ok, err := store.Verify(password, peer); err != nil || !ok {
		t.Fatalf("Verify(correct after window reset) = %v, %v; want true, nil", ok, err)
	}
}

func TestStaleThrottleRowsArePruned(t *testing.T) {
	store := openTestStore(t)
	clock := time.Unix(1_800_000_000, 0)
	setFakeClock(store, &clock)
	if err := store.Bootstrap([]byte("stale throttle password")); err != nil {
		t.Fatalf("Bootstrap: %v", err)
	}
	lockedPeer := "203.0.113.70"
	partialPeer := "203.0.113.71"
	activePeer := "203.0.113.72"
	newPeer := "203.0.113.73"
	for i := 0; i < maxLoginFailures; i++ {
		if ok, err := store.Verify([]byte("wrong password"), lockedPeer); err != nil || ok {
			t.Fatalf("locked peer failure %d = %v, %v; want false, nil", i, ok, err)
		}
	}
	for i := 0; i < 2; i++ {
		if ok, err := store.Verify([]byte("wrong password"), partialPeer); err != nil || ok {
			t.Fatalf("partial peer failure %d = %v, %v; want false, nil", i, ok, err)
		}
	}

	// One second before expiry nothing is stale yet; activePeer creates a
	// row that must survive the later prune.
	clock = clock.Add(loginLockout - time.Second)
	if ok, err := store.Verify([]byte("wrong password"), activePeer); err != nil || ok {
		t.Fatalf("active peer failure = %v, %v; want false, nil", ok, err)
	}
	if got := countRows(t, store, "SELECT COUNT(*) FROM login_throttle"); got != 3 {
		t.Fatalf("throttle rows before expiry = %d, want 3", got)
	}

	// Once the lockout and failure window have expired, unrelated Verify
	// calls prune the stale peers while keeping the active window row.
	clock = clock.Add(2 * time.Second)
	if ok, err := store.Verify([]byte("wrong password"), newPeer); err != nil || ok {
		t.Fatalf("new peer failure = %v, %v; want false, nil", ok, err)
	}
	for _, peer := range []string{lockedPeer, partialPeer} {
		if got := countRows(t, store, "SELECT COUNT(*) FROM login_throttle WHERE peer = ?", peer); got != 0 {
			t.Fatalf("stale throttle rows for %s = %d, want 0", peer, got)
		}
	}
	for _, peer := range []string{activePeer, newPeer} {
		if got := countRows(t, store, "SELECT COUNT(*) FROM login_throttle WHERE peer = ?", peer); got != 1 {
			t.Fatalf("active throttle rows for %s = %d, want 1", peer, got)
		}
	}
}

func TestInterruptedBootstrapLeavesNoHalfAdmin(t *testing.T) {
	store := openTestStore(t)
	injected := errors.New("simulated interruption before commit")
	store.afterBootstrapInsert = func() error { return injected }
	if err := store.Bootstrap([]byte("bootstrap password")); !errorsIs(err, injected) {
		t.Fatalf("Bootstrap error = %v, want injected error", err)
	}
	if got := adminCount(t, store); got != 0 {
		t.Fatalf("admin rows after interrupted bootstrap = %d, want 0", got)
	}
	if got := countRows(t, store, "SELECT COUNT(*) FROM sessions"); got != 0 {
		t.Fatalf("session rows after interrupted bootstrap = %d, want 0", got)
	}
	if ok, err := store.Verify([]byte("bootstrap password"), "198.51.100.4"); err != nil || ok {
		t.Fatalf("Verify after interrupted bootstrap = %v, %v; want false, nil", ok, err)
	}

	store.afterBootstrapInsert = nil
	if err := store.Bootstrap([]byte("bootstrap password")); err != nil {
		t.Fatalf("Bootstrap retry: %v", err)
	}
	if got := adminCount(t, store); got != 1 {
		t.Fatalf("admin rows after retry = %d, want 1", got)
	}
	if ok, err := store.Verify([]byte("bootstrap password"), "198.51.100.4"); err != nil || !ok {
		t.Fatalf("Verify after retry = %v, %v; want true, nil", ok, err)
	}
}

func TestRevokeSessionDeletesOnlyPresentedSession(t *testing.T) {
	store := openTestStore(t)
	if err := store.Bootstrap([]byte("revoke session password")); err != nil {
		t.Fatalf("Bootstrap: %v", err)
	}
	first, err := store.CreateSession(1)
	if err != nil {
		t.Fatalf("CreateSession(first): %v", err)
	}
	second, err := store.CreateSession(1)
	if err != nil {
		t.Fatalf("CreateSession(second): %v", err)
	}
	if _, _, ok := store.LookupSession(first); !ok {
		t.Fatal("first session not active before revoke")
	}
	if err := store.RevokeSession(first); err != nil {
		t.Fatalf("RevokeSession(first): %v", err)
	}
	if _, _, ok := store.LookupSession(first); ok {
		t.Fatal("first session still active after revoke")
	}
	if _, _, ok := store.LookupSession(second); !ok {
		t.Fatal("second session was revoked with first")
	}
	// Revoking an unknown, empty or oversized token is a no-op and reveals nothing.
	for _, token := range []string{"", "unknown-token", strings.Repeat("x", maxTokenLength+10)} {
		if err := store.RevokeSession(token); err != nil {
			t.Fatalf("RevokeSession(%q) = %v, want nil", token[:min(len(token), 16)], err)
		}
	}
	if _, _, ok := store.LookupSession(second); !ok {
		t.Fatal("unrelated session revoked by unknown token")
	}
	// Revoking the same session twice stays harmless.
	if err := store.RevokeSession(first); err != nil {
		t.Fatalf("RevokeSession(first, second call): %v", err)
	}
}
