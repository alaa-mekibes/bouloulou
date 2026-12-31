package auth

import (
	"database/sql"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func openTestStore(t *testing.T) *Store {
	t.Helper()
	store, err := Open(filepath.Join(t.TempDir(), "dashboard.db"))
	if err != nil {
		t.Fatalf("Open: %v", err)
	}
	t.Cleanup(func() { _ = store.Close() })
	return store
}

func countRows(t *testing.T, store *Store, query string, args ...any) int {
	t.Helper()
	var count int
	if err := store.db.QueryRow(query, args...).Scan(&count); err != nil {
		t.Fatalf("query %q: %v", query, err)
	}
	return count
}

func TestBootstrapSingleAdminAndCorruptDBFailsClosed(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "dashboard.db")
	store, err := Open(path)
	if err != nil {
		t.Fatalf("Open fresh: %v", err)
	}
	password := []byte("correct horse battery staple")
	if err := store.Bootstrap(password); err != nil {
		t.Fatalf("Bootstrap: %v", err)
	}
	if err := store.Bootstrap([]byte("another password")); !errors.Is(err, ErrAdminExists) {
		t.Fatalf("second Bootstrap error = %v, want ErrAdminExists", err)
	}
	if got := countRows(t, store, "SELECT COUNT(*) FROM admin"); got != 1 {
		t.Fatalf("admin count = %d, want 1", got)
	}
	if ok, err := store.Verify(password, "192.0.2.1"); err != nil || !ok {
		t.Fatalf("Verify original password after rejected bootstrap = %v, %v", ok, err)
	}

	// Reopening preserves the administrator and schema version.
	store.now = func() time.Time { return time.UnixMilli(1_000_000) }
	if ok, _ := store.Verify(password, "192.0.2.1"); !ok {
		t.Fatal("Verify failed before reopen")
	}
	if err := store.Close(); err != nil {
		t.Fatalf("Close: %v", err)
	}
	reopened, err := Open(path)
	if err != nil {
		t.Fatalf("reopen: %v", err)
	}
	defer reopened.Close()
	if ok, err := reopened.Verify(password, "192.0.2.1"); err != nil || !ok {
		t.Fatalf("Verify after reopen = %v, %v", ok, err)
	}

	// A non-SQLite file must fail closed and never be overwritten.
	corruptPath := filepath.Join(dir, "corrupt.db")
	garbage := []byte("this is not a sqlite database, just garbage bytes")
	if err := os.WriteFile(corruptPath, garbage, 0o600); err != nil {
		t.Fatalf("write corrupt db: %v", err)
	}
	if _, err := Open(corruptPath); err == nil {
		t.Fatal("Open(garbage) succeeded, want error")
	}
	after, err := os.ReadFile(corruptPath)
	if err != nil {
		t.Fatalf("read corrupt db: %v", err)
	}
	if string(after) != string(garbage) {
		t.Fatal("Open modified a corrupt database file")
	}

	// A database claiming schema version 1 but carrying two administrators
	// is ambiguous and must be refused.
	ambiguousPath := filepath.Join(dir, "ambiguous.db")
	raw, err := sql.Open("sqlite", ambiguousPath)
	if err != nil {
		t.Fatalf("open raw: %v", err)
	}
	createAmbiguous := `
		PRAGMA user_version = 1;
		CREATE TABLE admin (id INTEGER PRIMARY KEY, password_hash TEXT NOT NULL, password_changed_at INTEGER NOT NULL);
		CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, admin_id INTEGER NOT NULL, csrf_token TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL);
		CREATE TABLE login_throttle (account_id INTEGER NOT NULL, peer TEXT NOT NULL, failures INTEGER NOT NULL, window_start INTEGER NOT NULL, locked_until INTEGER NOT NULL, PRIMARY KEY (account_id, peer));
		INSERT INTO admin (id, password_hash, password_changed_at) VALUES (1, 'x', 0), (2, 'y', 0);
	`
	if _, err := raw.Exec(createAmbiguous); err != nil {
		raw.Close()
		t.Fatalf("create ambiguous db: %v", err)
	}
	if err := raw.Close(); err != nil {
		t.Fatalf("close raw: %v", err)
	}
	if _, err := Open(ambiguousPath); err == nil {
		t.Fatal("Open(ambiguous two-admin db) succeeded, want error")
	}

	// A database with an unexpected table at schema version 1 is not ours.
	foreignPath := filepath.Join(dir, "foreign.db")
	raw, err = sql.Open("sqlite", foreignPath)
	if err != nil {
		t.Fatalf("open raw foreign: %v", err)
	}
	if _, err := raw.Exec(`PRAGMA user_version = 1; CREATE TABLE notes (id INTEGER PRIMARY KEY);`); err != nil {
		raw.Close()
		t.Fatalf("create foreign db: %v", err)
	}
	raw.Close()
	if _, err := Open(foreignPath); err == nil {
		t.Fatal("Open(foreign schema v1 db) succeeded, want error")
	}

	// A future schema version must be refused rather than migrated.
	futurePath := filepath.Join(dir, "future.db")
	future, err := Open(futurePath)
	if err != nil {
		t.Fatalf("open future base: %v", err)
	}
	if err := future.Close(); err != nil {
		t.Fatalf("close future base: %v", err)
	}
	raw, err = sql.Open("sqlite", futurePath)
	if err != nil {
		t.Fatalf("open future raw: %v", err)
	}
	if _, err := raw.Exec("PRAGMA user_version = 2"); err != nil {
		raw.Close()
		t.Fatalf("bump user_version: %v", err)
	}
	raw.Close()
	if _, err := Open(futurePath); err == nil {
		t.Fatal("Open(schema version 2) succeeded, want error")
	}
}

func createRawV1WithAdmin(t *testing.T, path, hash string) {
	t.Helper()
	raw, err := sql.Open("sqlite", path)
	if err != nil {
		t.Fatalf("open raw db: %v", err)
	}
	if _, err := raw.Exec(schemaSQL); err != nil {
		raw.Close()
		t.Fatalf("create raw schema: %v", err)
	}
	if _, err := raw.Exec("PRAGMA user_version = 1"); err != nil {
		raw.Close()
		t.Fatalf("set schema version: %v", err)
	}
	if _, err := raw.Exec(
		`INSERT INTO admin (id, password_hash, password_changed_at) VALUES (1, ?, 0)`,
		hash,
	); err != nil {
		raw.Close()
		t.Fatalf("insert raw admin: %v", err)
	}
	if err := raw.Close(); err != nil {
		t.Fatalf("close raw db: %v", err)
	}
}

func assertRollbackJournalHeader(t *testing.T, data []byte) {
	t.Helper()
	if len(data) < 20 {
		t.Fatalf("database file too short: %d bytes", len(data))
	}
	if data[18] != 1 || data[19] != 1 {
		t.Fatalf("database header format bytes = %d, %d; want rollback journal 1, 1", data[18], data[19])
	}
}

func TestFailedOpenDoesNotModifyDatabase(t *testing.T) {
	dir := t.TempDir()

	// Ambiguous v1 database with two administrators in rollback-journal mode.
	ambiguousPath := filepath.Join(dir, "ambiguous.db")
	raw, err := sql.Open("sqlite", ambiguousPath)
	if err != nil {
		t.Fatalf("open raw ambiguous: %v", err)
	}
	createAmbiguous := `
		PRAGMA user_version = 1;
		CREATE TABLE admin (id INTEGER PRIMARY KEY, password_hash TEXT NOT NULL, password_changed_at INTEGER NOT NULL);
		CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, admin_id INTEGER NOT NULL, csrf_token TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL);
		CREATE TABLE login_throttle (account_id INTEGER NOT NULL, peer TEXT NOT NULL, failures INTEGER NOT NULL, window_start INTEGER NOT NULL, locked_until INTEGER NOT NULL, PRIMARY KEY (account_id, peer));
		INSERT INTO admin (id, password_hash, password_changed_at) VALUES (1, 'x', 0), (2, 'y', 0);
	`
	if _, err := raw.Exec(createAmbiguous); err != nil {
		raw.Close()
		t.Fatalf("create ambiguous db: %v", err)
	}
	if err := raw.Close(); err != nil {
		t.Fatalf("close ambiguous raw: %v", err)
	}
	ambiguousBefore, err := os.ReadFile(ambiguousPath)
	if err != nil {
		t.Fatalf("read ambiguous before: %v", err)
	}
	assertRollbackJournalHeader(t, ambiguousBefore)
	if _, err := Open(ambiguousPath); !errors.Is(err, ErrCorruptStore) {
		t.Fatalf("Open(ambiguous) error = %v, want ErrCorruptStore", err)
	}
	ambiguousAfter, err := os.ReadFile(ambiguousPath)
	if err != nil {
		t.Fatalf("read ambiguous after: %v", err)
	}
	if string(ambiguousAfter) != string(ambiguousBefore) {
		t.Fatal("failed Open modified an ambiguous database file")
	}

	// Future-version database in rollback-journal mode.
	futurePath := filepath.Join(dir, "future.db")
	createRawV1WithAdmin(t, futurePath, dummyPasswordHash)
	raw, err = sql.Open("sqlite", futurePath)
	if err != nil {
		t.Fatalf("open raw future: %v", err)
	}
	if _, err := raw.Exec("PRAGMA user_version = 2"); err != nil {
		raw.Close()
		t.Fatalf("bump user_version: %v", err)
	}
	if err := raw.Close(); err != nil {
		t.Fatalf("close future raw: %v", err)
	}
	futureBefore, err := os.ReadFile(futurePath)
	if err != nil {
		t.Fatalf("read future before: %v", err)
	}
	assertRollbackJournalHeader(t, futureBefore)
	if _, err := Open(futurePath); !errors.Is(err, ErrCorruptStore) {
		t.Fatalf("Open(future) error = %v, want ErrCorruptStore", err)
	}
	futureAfter, err := os.ReadFile(futurePath)
	if err != nil {
		t.Fatalf("read future after: %v", err)
	}
	if string(futureAfter) != string(futureBefore) {
		t.Fatal("failed Open modified a future-version database file")
	}
}

func TestOpenRejectsInvalidStoredPasswordHash(t *testing.T) {
	cases := map[string]string{
		"malformed":  "not-a-valid-phc-string",
		"huge cost":  "$argon2id$v=19$m=1048576,t=10,p=8$AAECAwQFBgcICQoLDA0ODw$2P8LcwZPCEBrwQwBjtELjguYkAxtLwES1xBNJCtnXq8",
		"other cost": "$argon2id$v=19$m=65536,t=2,p=4$AAECAwQFBgcICQoLDA0ODw$2P8LcwZPCEBrwQwBjtELjguYkAxtLwES1xBNJCtnXq8",
		"short salt": "$argon2id$v=19$m=65536,t=2,p=2$AAECAwQFBgcICQoLDA0O$2P8LcwZPCEBrwQwBjtELjguYkAxtLwES1xBNJCtnXq8",
		"short key":  "$argon2id$v=19$m=65536,t=2,p=2$AAECAwQFBgcICQoLDA0ODw$2P8LcwZPCEBrwQwBjtELjguYkAxtLwES1xBNJCtn",
		"empty":      " ",
	}
	for name, hash := range cases {
		t.Run(name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "dashboard.db")
			createRawV1WithAdmin(t, path, hash)
			before, err := os.ReadFile(path)
			if err != nil {
				t.Fatalf("read before: %v", err)
			}
			if _, err := Open(path); !errors.Is(err, ErrCorruptStore) {
				t.Fatalf("Open(%s hash) error = %v, want ErrCorruptStore", name, err)
			}
			after, err := os.ReadFile(path)
			if err != nil {
				t.Fatalf("read after: %v", err)
			}
			if string(after) != string(before) {
				t.Fatal("failed Open modified database with invalid hash")
			}
		})
	}
}

func TestOpenRejectsReferentialInconsistency(t *testing.T) {
	dir := t.TempDir()

	// Sessions cannot exist without an administrator, even if the schema
	// lacks a foreign key constraint.
	orphanPath := filepath.Join(dir, "orphan.db")
	raw, err := sql.Open("sqlite", orphanPath)
	if err != nil {
		t.Fatalf("open raw orphan: %v", err)
	}
	if _, err := raw.Exec(schemaSQL); err != nil {
		raw.Close()
		t.Fatalf("create orphan schema: %v", err)
	}
	if _, err := raw.Exec("PRAGMA user_version = 1"); err != nil {
		raw.Close()
		t.Fatalf("set orphan version: %v", err)
	}
	if _, err := raw.Exec(
		`INSERT INTO sessions (token_hash, admin_id, csrf_token, created_at, expires_at) VALUES ('h', 1, 'c', 0, 9999999999999)`,
	); err != nil {
		raw.Close()
		t.Fatalf("insert orphan session: %v", err)
	}
	if err := raw.Close(); err != nil {
		t.Fatalf("close orphan raw: %v", err)
	}
	if _, err := Open(orphanPath); !errors.Is(err, ErrCorruptStore) {
		t.Fatalf("Open(orphan session) error = %v, want ErrCorruptStore", err)
	}

	// A foreign-key violation (session referencing a missing admin id) is
	// refused during validation.
	fkPath := filepath.Join(dir, "fk.db")
	createRawV1WithAdmin(t, fkPath, dummyPasswordHash)
	raw, err = sql.Open("sqlite", fkPath)
	if err != nil {
		t.Fatalf("open raw fk: %v", err)
	}
	if _, err := raw.Exec(
		`INSERT INTO sessions (token_hash, admin_id, csrf_token, created_at, expires_at) VALUES ('h', 2, 'c', 0, 9999999999999)`,
	); err != nil {
		raw.Close()
		t.Fatalf("insert fk-violating session: %v", err)
	}
	if err := raw.Close(); err != nil {
		t.Fatalf("close fk raw: %v", err)
	}
	if _, err := Open(fkPath); !errors.Is(err, ErrCorruptStore) {
		t.Fatalf("Open(foreign key violation) error = %v, want ErrCorruptStore", err)
	}

	// A clean database with the same shape still opens.
	validPath := filepath.Join(dir, "valid.db")
	createRawV1WithAdmin(t, validPath, dummyPasswordHash)
	store, err := Open(validPath)
	if err != nil {
		t.Fatalf("Open(valid raw db): %v", err)
	}
	if err := store.Close(); err != nil {
		t.Fatalf("close valid: %v", err)
	}
}

func TestSQLitePragmasApplyToRecycledConnections(t *testing.T) {
	store := openTestStore(t)
	// Force every query to use a fresh connection so pragmas in the DSN must
	// be applied by the driver rather than once by Open.
	store.db.SetMaxIdleConns(0)
	for i := 0; i < 2; i++ {
		var foreignKeys, busyTimeout int
		if err := store.db.QueryRow("PRAGMA foreign_keys").Scan(&foreignKeys); err != nil {
			t.Fatalf("read foreign_keys: %v", err)
		}
		if foreignKeys != 1 {
			t.Fatalf("foreign_keys = %d, want 1", foreignKeys)
		}
		if err := store.db.QueryRow("PRAGMA busy_timeout").Scan(&busyTimeout); err != nil {
			t.Fatalf("read busy_timeout: %v", err)
		}
		if busyTimeout != 5000 {
			t.Fatalf("busy_timeout = %d, want 5000", busyTimeout)
		}
		var mode string
		if err := store.db.QueryRow("PRAGMA journal_mode").Scan(&mode); err != nil {
			t.Fatalf("read journal_mode: %v", err)
		}
		if mode != "wal" {
			t.Fatalf("journal_mode = %q, want wal", mode)
		}
	}
}
