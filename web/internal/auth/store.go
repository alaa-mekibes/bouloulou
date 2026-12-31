package auth

import (
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"time"

	_ "modernc.org/sqlite"
)

const schemaVersion = 1

// Store owns the SQLite administrator, session and login-throttle state.
// All timestamps are persisted so expiry and throttle survive restarts.
type Store struct {
	db   *sql.DB
	path string
	now  func() time.Time

	// afterBootstrapInsert is a test seam invoked inside the bootstrap
	// transaction before commit to simulate an interruption.
	afterBootstrapInsert func() error
	// afterPasswordMutation is a test seam invoked inside the password change
	// and reset transactions before commit to simulate an interruption.
	afterPasswordMutation func() error
}

const schemaSQL = `
CREATE TABLE admin (
	id INTEGER PRIMARY KEY CHECK (id = 1),
	password_hash TEXT NOT NULL,
	password_changed_at INTEGER NOT NULL
);
CREATE TABLE sessions (
	token_hash TEXT PRIMARY KEY,
	admin_id INTEGER NOT NULL REFERENCES admin(id) ON DELETE CASCADE,
	csrf_token TEXT NOT NULL,
	created_at INTEGER NOT NULL,
	expires_at INTEGER NOT NULL
);
CREATE TABLE login_throttle (
	account_id INTEGER NOT NULL,
	peer TEXT NOT NULL,
	failures INTEGER NOT NULL,
	window_start INTEGER NOT NULL,
	locked_until INTEGER NOT NULL,
	PRIMARY KEY (account_id, peer)
);
`

var expectedTables = map[string][]string{
	"admin":          {"id", "password_hash", "password_changed_at"},
	"sessions":       {"token_hash", "admin_id", "csrf_token", "created_at", "expires_at"},
	"login_throttle": {"account_id", "peer", "failures", "window_start", "locked_until"},
}

// sqliteDSNPragmas keeps connection-scoped settings on every connection the
// driver opens, including after database/sql recycles an idle connection.
const sqliteDSNPragmas = "?_pragma=busy_timeout(5000)&_pragma=foreign_keys(1)"

func sqliteDSN(path string) string {
	return path + sqliteDSNPragmas
}

// Open opens or creates the auth store at path, migrates a fresh database to
// schema version 1, and refuses corrupt, ambiguous or future-version databases.
// Validation runs before switching journal mode so a refused database file is
// left byte-for-byte untouched.
func Open(path string) (*Store, error) {
	if strings.TrimSpace(path) == "" {
		return nil, errors.New("auth: empty database path")
	}
	db, err := sql.Open("sqlite", sqliteDSN(path))
	if err != nil {
		return nil, fmt.Errorf("auth: open database: %w", err)
	}
	db.SetMaxOpenConns(1)
	db.SetMaxIdleConns(1)
	if err := db.Ping(); err != nil {
		_ = db.Close()
		return nil, fmt.Errorf("auth: open database: %w", err)
	}
	store := &Store{db: db, path: path, now: time.Now}
	if err := store.initialize(); err != nil {
		_ = db.Close()
		return nil, err
	}
	var journalMode string
	if err := db.QueryRow("PRAGMA journal_mode = WAL").Scan(&journalMode); err != nil {
		_ = db.Close()
		return nil, fmt.Errorf("auth: enable WAL: %w", err)
	}
	return store, nil
}

func (s *Store) Close() error {
	if s == nil || s.db == nil {
		return nil
	}
	return s.db.Close()
}

func (s *Store) initialize() error {
	var version int
	if err := s.db.QueryRow("PRAGMA user_version").Scan(&version); err != nil {
		return fmt.Errorf("auth: read schema version: %w", err)
	}
	switch version {
	case 0:
		var objects int
		if err := s.db.QueryRow(`SELECT COUNT(*) FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'`).Scan(&objects); err != nil {
			return fmt.Errorf("auth: inspect database: %w", err)
		}
		if objects != 0 {
			return fmt.Errorf("%w: unrecognized objects at schema version 0", ErrCorruptStore)
		}
		return s.migrateV1()
	case schemaVersion:
		return validateSchema(s.db)
	default:
		return fmt.Errorf("%w: unsupported schema version %d", ErrCorruptStore, version)
	}
}

func (s *Store) migrateV1() error {
	tx, err := s.db.Begin()
	if err != nil {
		return fmt.Errorf("auth: begin migration: %w", err)
	}
	defer tx.Rollback()
	if _, err := tx.Exec(schemaSQL); err != nil {
		return fmt.Errorf("auth: migrate schema: %w", err)
	}
	if _, err := tx.Exec(fmt.Sprintf("PRAGMA user_version = %d", schemaVersion)); err != nil {
		return fmt.Errorf("auth: record schema version: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("auth: commit migration: %w", err)
	}
	return validateSchema(s.db)
}

func validateSchema(db *sql.DB) error {
	rows, err := db.Query("PRAGMA quick_check")
	if err != nil {
		return fmt.Errorf("auth: integrity check: %w", err)
	}
	integrityOK := false
	for rows.Next() {
		var result string
		if err := rows.Scan(&result); err != nil {
			rows.Close()
			return fmt.Errorf("auth: integrity check: %w", err)
		}
		if result != "ok" {
			rows.Close()
			return fmt.Errorf("%w: integrity check failed", ErrCorruptStore)
		}
		integrityOK = true
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return fmt.Errorf("auth: integrity check: %w", err)
	}
	rows.Close()
	if !integrityOK {
		return fmt.Errorf("%w: integrity check produced no result", ErrCorruptStore)
	}

	objects, err := db.Query(`SELECT name, type FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'`)
	if err != nil {
		return fmt.Errorf("auth: inspect schema: %w", err)
	}
	seen := make(map[string]bool)
	for objects.Next() {
		var name, objectType string
		if err := objects.Scan(&name, &objectType); err != nil {
			objects.Close()
			return fmt.Errorf("auth: inspect schema: %w", err)
		}
		if objectType != "table" {
			objects.Close()
			return fmt.Errorf("%w: unexpected schema object %q", ErrCorruptStore, name)
		}
		if _, ok := expectedTables[name]; !ok {
			objects.Close()
			return fmt.Errorf("%w: unexpected table %q", ErrCorruptStore, name)
		}
		if seen[name] {
			objects.Close()
			return fmt.Errorf("%w: duplicate table %q", ErrCorruptStore, name)
		}
		seen[name] = true
	}
	if err := objects.Err(); err != nil {
		objects.Close()
		return fmt.Errorf("auth: inspect schema: %w", err)
	}
	objects.Close()
	if len(seen) != len(expectedTables) {
		return fmt.Errorf("%w: expected tables are missing", ErrCorruptStore)
	}

	for table, expectedColumns := range expectedTables {
		info, err := db.Query("PRAGMA table_info(" + table + ")")
		if err != nil {
			return fmt.Errorf("auth: inspect %s: %w", table, err)
		}
		var columns []string
		for info.Next() {
			var cid, notNull, primaryKey int
			var name, columnType string
			var defaultValue sql.NullString
			if err := info.Scan(&cid, &name, &columnType, &notNull, &defaultValue, &primaryKey); err != nil {
				info.Close()
				return fmt.Errorf("auth: inspect %s: %w", table, err)
			}
			columns = append(columns, name)
		}
		if err := info.Err(); err != nil {
			info.Close()
			return fmt.Errorf("auth: inspect %s: %w", table, err)
		}
		info.Close()
		if strings.Join(columns, ",") != strings.Join(expectedColumns, ",") {
			return fmt.Errorf("%w: table %s columns do not match schema version %d", ErrCorruptStore, table, schemaVersion)
		}
	}

	if err := checkForeignKeys(db); err != nil {
		return err
	}

	var adminCount int
	if err := db.QueryRow("SELECT COUNT(*) FROM admin").Scan(&adminCount); err != nil {
		return fmt.Errorf("auth: inspect admin: %w", err)
	}
	if adminCount > 1 {
		return fmt.Errorf("%w: ambiguous administrator rows", ErrCorruptStore)
	}
	if adminCount == 1 {
		var id int64
		var hash string
		if err := db.QueryRow("SELECT id, password_hash FROM admin").Scan(&id, &hash); err != nil {
			return fmt.Errorf("auth: inspect admin: %w", err)
		}
		if id != 1 {
			return fmt.Errorf("%w: invalid administrator row", ErrCorruptStore)
		}
		if err := validateStoredPasswordHash(hash); err != nil {
			return fmt.Errorf("%w: invalid administrator password hash", ErrCorruptStore)
		}
	}
	var orphanSessions int
	if err := db.QueryRow(
		`SELECT COUNT(*) FROM sessions s WHERE NOT EXISTS (SELECT 1 FROM admin a WHERE a.id = s.admin_id)`,
	).Scan(&orphanSessions); err != nil {
		return fmt.Errorf("auth: inspect sessions: %w", err)
	}
	if orphanSessions != 0 {
		return fmt.Errorf("%w: session rows without an administrator", ErrCorruptStore)
	}
	return nil
}

func checkForeignKeys(db *sql.DB) error {
	rows, err := db.Query("PRAGMA foreign_key_check")
	if err != nil {
		return fmt.Errorf("auth: foreign key check: %w", err)
	}
	defer rows.Close()
	if rows.Next() {
		return fmt.Errorf("%w: foreign key check failed", ErrCorruptStore)
	}
	if err := rows.Err(); err != nil {
		return fmt.Errorf("auth: foreign key check: %w", err)
	}
	return nil
}

// Bootstrap inserts the single administrator if none exists. It never
// overwrites an existing administrator.
func (s *Store) Bootstrap(password []byte) error {
	if err := validatePassword(password); err != nil {
		return err
	}
	encoded, err := hashPassword(password)
	if err != nil {
		return err
	}
	tx, err := s.db.Begin()
	if err != nil {
		return fmt.Errorf("auth: begin bootstrap: %w", err)
	}
	defer tx.Rollback()
	result, err := tx.Exec(
		`INSERT INTO admin (id, password_hash, password_changed_at) VALUES (1, ?, ?) ON CONFLICT(id) DO NOTHING`,
		encoded, s.now().UnixMilli(),
	)
	if err != nil {
		return fmt.Errorf("auth: bootstrap administrator: %w", err)
	}
	affected, err := result.RowsAffected()
	if err != nil {
		return fmt.Errorf("auth: bootstrap administrator: %w", err)
	}
	if affected != 1 {
		return ErrAdminExists
	}
	if _, err := tx.Exec(`DELETE FROM login_throttle`); err != nil {
		return fmt.Errorf("auth: clear login throttle: %w", err)
	}
	if s.afterBootstrapInsert != nil {
		if err := s.afterBootstrapInsert(); err != nil {
			return err
		}
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("auth: commit bootstrap: %w", err)
	}
	return nil
}
