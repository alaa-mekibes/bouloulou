package auth

import (
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"database/sql"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"time"
)

const (
	sessionTTL         = 12 * time.Hour
	tokenLength        = 32
	csrfLength         = 32
	maxTokenLength     = 256
	maxPeerLength      = 256
	maxLoginFailures   = 5
	loginFailureWindow = 15 * time.Minute
	loginLockout       = 15 * time.Minute
	throttleAccountID  = 1
)

// Verify checks the administrator password for peer, applying a persistent
// per-account-and-peer throttle. It returns (false, nil) for wrong passwords,
// locked peers, and a missing administrator alike so account absence and
// throttle state are not revealed through this API.
func (s *Store) Verify(password []byte, peer string) (bool, error) {
	if err := validatePassword(password); err != nil {
		return false, err
	}
	if len(peer) > maxPeerLength {
		return false, errors.New("auth: peer address too long")
	}
	tx, err := s.db.Begin()
	if err != nil {
		return false, fmt.Errorf("auth: begin verification: %w", err)
	}
	defer tx.Rollback()
	now := s.now().UnixMilli()
	if _, err := tx.Exec(
		`DELETE FROM login_throttle WHERE locked_until <= ? AND (window_start <= 0 OR window_start > ? OR window_start <= ?)`,
		now, now, now-loginFailureWindow.Milliseconds(),
	); err != nil {
		return false, fmt.Errorf("auth: prune login throttle: %w", err)
	}

	var failures int
	var windowStart, lockedUntil int64
	err = tx.QueryRow(
		`SELECT failures, window_start, locked_until FROM login_throttle WHERE account_id = ? AND peer = ?`,
		throttleAccountID, peer,
	).Scan(&failures, &windowStart, &lockedUntil)
	hasThrottle := err == nil
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return false, fmt.Errorf("auth: read login throttle: %w", err)
	}
	if hasThrottle {
		if lockedUntil > now {
			return false, nil
		}
		if windowStart <= 0 || now < windowStart || now-windowStart >= loginFailureWindow.Milliseconds() {
			failures = 0
			windowStart = now
			lockedUntil = 0
		}
	} else {
		windowStart = now
	}

	var encoded string
	err = tx.QueryRow(`SELECT password_hash FROM admin WHERE id = 1`).Scan(&encoded)
	adminMissing := errors.Is(err, sql.ErrNoRows)
	if err != nil && !adminMissing {
		return false, fmt.Errorf("auth: read administrator: %w", err)
	}

	verified := false
	if adminMissing {
		// Keep the cost comparable to a real password check and do not
		// distinguish account absence from a wrong password.
		_, _ = verifyPassword(password, dummyPasswordHash)
	} else {
		ok, err := verifyPassword(password, encoded)
		if err != nil {
			return false, err
		}
		verified = ok
	}

	if verified {
		if _, err := tx.Exec(`DELETE FROM login_throttle WHERE account_id = ? AND peer = ?`, throttleAccountID, peer); err != nil {
			return false, fmt.Errorf("auth: clear login throttle: %w", err)
		}
		if err := tx.Commit(); err != nil {
			return false, fmt.Errorf("auth: commit verification: %w", err)
		}
		return true, nil
	}

	failures++
	if failures >= maxLoginFailures {
		windowStart = now
		lockedUntil = now + loginLockout.Milliseconds()
	}
	if _, err := tx.Exec(
		`INSERT INTO login_throttle (account_id, peer, failures, window_start, locked_until)
		 VALUES (?, ?, ?, ?, ?)
		 ON CONFLICT(account_id, peer) DO UPDATE SET
		   failures = excluded.failures,
		   window_start = excluded.window_start,
		   locked_until = excluded.locked_until`,
		throttleAccountID, peer, failures, windowStart, lockedUntil,
	); err != nil {
		return false, fmt.Errorf("auth: persist login failure: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return false, fmt.Errorf("auth: commit login failure: %w", err)
	}
	return false, nil
}

// CreateSession creates a session for adminID. Only the SHA-256 digest of the
// random bearer token is stored; LookupSession accepts the raw token. The CSRF
// token is random per session.
func (s *Store) CreateSession(adminID int64) (string, error) {
	tokenBytes := make([]byte, tokenLength)
	if _, err := rand.Read(tokenBytes); err != nil {
		return "", fmt.Errorf("auth: generate session token: %w", err)
	}
	csrfBytes := make([]byte, csrfLength)
	if _, err := rand.Read(csrfBytes); err != nil {
		return "", fmt.Errorf("auth: generate csrf token: %w", err)
	}
	rawToken := base64.RawURLEncoding.EncodeToString(tokenBytes)
	csrfToken := base64.RawURLEncoding.EncodeToString(csrfBytes)
	digest := sessionDigest(rawToken)
	nowTime := s.now()
	now := nowTime.UnixMilli()
	expires := nowTime.Add(sessionTTL).UnixMilli()
	tx, err := s.db.Begin()
	if err != nil {
		return "", fmt.Errorf("auth: begin session: %w", err)
	}
	defer tx.Rollback()
	if _, err := tx.Exec(`DELETE FROM sessions WHERE expires_at <= ?`, now); err != nil {
		return "", fmt.Errorf("auth: prune sessions: %w", err)
	}
	if _, err := tx.Exec(
		`INSERT INTO sessions (token_hash, admin_id, csrf_token, created_at, expires_at) VALUES (?, ?, ?, ?, ?)`,
		digest, adminID, csrfToken, now, expires,
	); err != nil {
		return "", fmt.Errorf("auth: create session: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return "", fmt.Errorf("auth: commit session: %w", err)
	}
	return rawToken, nil
}

// RevokeSession deletes the session identified by a raw bearer token, if it
// exists. Empty, malformed or unknown tokens are a no-op. It is used for
// explicit logout and session rotation on login; password changes and resets
// revoke every session atomically inside their transactions.
func (s *Store) RevokeSession(rawToken string) error {
	if len(rawToken) == 0 || len(rawToken) > maxTokenLength {
		return nil
	}
	if _, err := s.db.Exec(`DELETE FROM sessions WHERE token_hash = ?`, sessionDigest(rawToken)); err != nil {
		return fmt.Errorf("auth: revoke session: %w", err)
	}
	return nil
}

// LookupSession validates a raw session token and returns the bound account,
// CSRF token and whether the session is active. Any storage error fails closed.
func (s *Store) LookupSession(rawToken string) (int64, string, bool) {
	if len(rawToken) == 0 || len(rawToken) > maxTokenLength {
		return 0, "", false
	}
	digest := sessionDigest(rawToken)
	var adminID int64
	var csrfToken, storedDigest string
	var expiresAt int64
	err := s.db.QueryRow(
		`SELECT s.admin_id, s.csrf_token, s.expires_at, s.token_hash
		 FROM sessions s JOIN admin a ON a.id = s.admin_id
		 WHERE s.token_hash = ? AND a.id = 1`,
		digest,
	).Scan(&adminID, &csrfToken, &expiresAt, &storedDigest)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			// Keep comparison work for unknown tokens without revealing a result.
			subtle.ConstantTimeCompare([]byte(digest), []byte(digest))
			return 0, "", false
		}
		return 0, "", false
	}
	if subtle.ConstantTimeCompare([]byte(storedDigest), []byte(digest)) != 1 {
		return 0, "", false
	}
	if adminID != 1 || csrfToken == "" {
		return 0, "", false
	}
	if expiresAt <= s.now().UnixMilli() {
		_, _ = s.db.Exec(`DELETE FROM sessions WHERE token_hash = ?`, digest)
		return 0, "", false
	}
	return adminID, csrfToken, true
}

// ChangePassword verifies old, stores the new hash and revokes all sessions in
// one transaction. A rejected change leaves sessions and password untouched.
func (s *Store) ChangePassword(old, newPassword []byte) error {
	if err := validatePassword(newPassword); err != nil {
		return err
	}
	if err := validatePassword(old); err != nil {
		return ErrInvalidCredentials
	}
	tx, err := s.db.Begin()
	if err != nil {
		return fmt.Errorf("auth: begin password change: %w", err)
	}
	defer tx.Rollback()
	var encoded string
	if err := tx.QueryRow(`SELECT password_hash FROM admin WHERE id = 1`).Scan(&encoded); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ErrNoAdmin
		}
		return fmt.Errorf("auth: read administrator: %w", err)
	}
	ok, err := verifyPassword(old, encoded)
	if err != nil {
		return err
	}
	if !ok {
		return ErrInvalidCredentials
	}
	newEncoded, err := hashPassword(newPassword)
	if err != nil {
		return err
	}
	if _, err := tx.Exec(`UPDATE admin SET password_hash = ?, password_changed_at = ? WHERE id = 1`, newEncoded, s.now().UnixMilli()); err != nil {
		return fmt.Errorf("auth: update password: %w", err)
	}
	if _, err := tx.Exec(`DELETE FROM sessions`); err != nil {
		return fmt.Errorf("auth: revoke sessions: %w", err)
	}
	if _, err := tx.Exec(`DELETE FROM login_throttle`); err != nil {
		return fmt.Errorf("auth: clear login throttle: %w", err)
	}
	if s.afterPasswordMutation != nil {
		if err := s.afterPasswordMutation(); err != nil {
			return err
		}
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("auth: commit password change: %w", err)
	}
	return nil
}

// ResetPassword replaces the administrator hash and revokes all sessions
// atomically without requiring the previous password.
func (s *Store) ResetPassword(newPassword []byte) error {
	if err := validatePassword(newPassword); err != nil {
		return err
	}
	newEncoded, err := hashPassword(newPassword)
	if err != nil {
		return err
	}
	tx, err := s.db.Begin()
	if err != nil {
		return fmt.Errorf("auth: begin password reset: %w", err)
	}
	defer tx.Rollback()
	var id int64
	if err := tx.QueryRow(`SELECT id FROM admin WHERE id = 1`).Scan(&id); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ErrNoAdmin
		}
		return fmt.Errorf("auth: read administrator: %w", err)
	}
	if _, err := tx.Exec(`UPDATE admin SET password_hash = ?, password_changed_at = ? WHERE id = 1`, newEncoded, s.now().UnixMilli()); err != nil {
		return fmt.Errorf("auth: update password: %w", err)
	}
	if _, err := tx.Exec(`DELETE FROM sessions`); err != nil {
		return fmt.Errorf("auth: revoke sessions: %w", err)
	}
	if _, err := tx.Exec(`DELETE FROM login_throttle`); err != nil {
		return fmt.Errorf("auth: clear login throttle: %w", err)
	}
	if s.afterPasswordMutation != nil {
		if err := s.afterPasswordMutation(); err != nil {
			return err
		}
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("auth: commit password reset: %w", err)
	}
	return nil
}

func sessionDigest(rawToken string) string {
	sum := sha256.Sum256([]byte(rawToken))
	return hex.EncodeToString(sum[:])
}
