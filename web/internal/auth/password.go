package auth

import (
	"crypto/rand"
	"crypto/subtle"
	"encoding/base64"
	"errors"
	"fmt"
	"strconv"
	"strings"

	"golang.org/x/crypto/argon2"
)

// Argon2id parameters for M1.
//
// Memory: 64 MiB (64*1024 KiB), iterations: 2, parallelism: 2, key length: 32
// bytes, per-password random salt: 16 bytes. These values bound the work an
// unauthenticated request can cause while remaining a standard Argon2id PHC
// encoding: $argon2id$v=19$m=65536,t=2,p=2$<salt>$<hash>.
//
// Stored hashes are verified with constant-time comparison. Passwords are
// never logged and are bounded to maxPasswordLength bytes.
//
// Test vector (salt = bytes 0x00..0x0f, password = "bouloulou-dashboard-vector"):
//
//	$argon2id$v=19$m=65536,t=2,p=2$AAECAwQFBgcICQoLDA0ODw$2P8LcwZPCEBrwQwBjtELjguYkAxtLwES1xBNJCtnXq8
//
// The vector is asserted by TestArgon2idDocumentedVector.
const (
	argon2Time      uint32 = 2
	argon2Memory    uint32 = 64 * 1024
	argon2Threads   uint8  = 2
	argon2KeyLength uint32 = 32
	saltLength             = 16

	maxPasswordLength = 1024
	hashPrefix        = "$argon2id$v=19$m=65536,t=2,p=2$"
)

var (
	// ErrInvalidPassword means a password was empty or too long, or a stored
	// hash was malformed. It never contains password material.
	ErrInvalidPassword = errors.New("invalid administrator password")
	// ErrAdminExists is returned when Bootstrap finds an existing administrator.
	ErrAdminExists = errors.New("administrator already exists")
	// ErrNoAdmin is returned when an operation requires a bootstrapped administrator.
	ErrNoAdmin = errors.New("administrator does not exist")
	// ErrInvalidCredentials is returned for a wrong current password.
	ErrInvalidCredentials = errors.New("invalid credentials")
	// ErrCorruptStore is returned when persisted auth state fails validation.
	ErrCorruptStore = errors.New("corrupt authentication store")
)

// dummyPasswordHash is used to keep unknown-account verification work comparable
// to a real hash check. Its verification result is discarded when no
// administrator exists, so a password matching the vector cannot authenticate.
const dummyPasswordHash = "$argon2id$v=19$m=65536,t=2,p=2$AAECAwQFBgcICQoLDA0ODw$2P8LcwZPCEBrwQwBjtELjguYkAxtLwES1xBNJCtnXq8"

func validatePassword(password []byte) error {
	if len(password) == 0 || len(password) > maxPasswordLength {
		return ErrInvalidPassword
	}
	return nil
}

func encodeB64(data []byte) string {
	return base64.RawStdEncoding.EncodeToString(data)
}

func decodeB64(value string) ([]byte, error) {
	return base64.RawStdEncoding.DecodeString(value)
}

func deriveKey(password, salt []byte, timeCost, memoryCost uint32, threads uint8, keyLen uint32) ([]byte, error) {
	if len(salt) != saltLength {
		return nil, ErrInvalidPassword
	}
	if timeCost == 0 || memoryCost < 8*1024 || threads == 0 || keyLen < 16 || keyLen > 64 {
		return nil, ErrInvalidPassword
	}
	return argon2.IDKey(password, salt, timeCost, memoryCost, threads, keyLen), nil
}

// hashPassword hashes password with a fresh random salt and returns the PHC string.
func hashPassword(password []byte) (string, error) {
	if err := validatePassword(password); err != nil {
		return "", err
	}
	salt := make([]byte, saltLength)
	if _, err := rand.Read(salt); err != nil {
		return "", fmt.Errorf("generate password salt: %w", err)
	}
	key, err := deriveKey(password, salt, argon2Time, argon2Memory, argon2Threads, argon2KeyLength)
	if err != nil {
		return "", err
	}
	return encodePasswordHash(salt, key), nil
}

func encodePasswordHash(salt, key []byte) string {
	return fmt.Sprintf("%s%s$%s", hashPrefix, encodeB64(salt), encodeB64(key))
}

// validateStoredPasswordHash checks the exact PHC shape, calibrated Argon2id
// parameters, 16-byte salt and 32-byte key used by this store.
func validateStoredPasswordHash(encoded string) error {
	parts := strings.Split(encoded, "$")
	if len(parts) != 6 || parts[0] != "" || parts[1] != "argon2id" || parts[2] != "v=19" {
		return ErrCorruptStore
	}
	if _, _, _, err := parseArgon2Params(parts[3]); err != nil {
		return ErrCorruptStore
	}
	salt, err := decodeB64(parts[4])
	if err != nil || len(salt) != saltLength {
		return ErrCorruptStore
	}
	key, err := decodeB64(parts[5])
	if err != nil || len(key) != int(argon2KeyLength) {
		return ErrCorruptStore
	}
	return nil
}

// verifyPassword parses a bounded PHC string, derives the key and compares in
// constant time. A malformed stored hash is reported as ErrCorruptStore.
func verifyPassword(password []byte, encoded string) (bool, error) {
	if err := validatePassword(password); err != nil {
		return false, err
	}
	parts := strings.Split(encoded, "$")
	if len(parts) != 6 || parts[0] != "" || parts[1] != "argon2id" || parts[2] != "v=19" {
		return false, ErrCorruptStore
	}
	memoryCost, timeCost, threads, err := parseArgon2Params(parts[3])
	if err != nil {
		return false, ErrCorruptStore
	}
	salt, err := decodeB64(parts[4])
	if err != nil || len(salt) != saltLength {
		return false, ErrCorruptStore
	}
	expected, err := decodeB64(parts[5])
	if err != nil || len(expected) != int(argon2KeyLength) {
		return false, ErrCorruptStore
	}
	derived, err := deriveKey(password, salt, timeCost, memoryCost, threads, uint32(len(expected)))
	if err != nil {
		return false, ErrCorruptStore
	}
	return subtle.ConstantTimeCompare(derived, expected) == 1, nil
}

// parseArgon2Params accepts only the documented calibrated parameters so a
// corrupt or hostile DB row cannot force excessive CPU or memory use.
func parseArgon2Params(value string) (memoryCost, timeCost uint32, threads uint8, err error) {
	fields := strings.Split(value, ",")
	if len(fields) != 3 {
		return 0, 0, 0, ErrCorruptStore
	}
	parse := func(field, prefix string) (uint64, error) {
		if !strings.HasPrefix(field, prefix) {
			return 0, ErrCorruptStore
		}
		return strconv.ParseUint(strings.TrimPrefix(field, prefix), 10, 32)
	}
	memory, err := parse(fields[0], "m=")
	if err != nil {
		return 0, 0, 0, ErrCorruptStore
	}
	timeValue, err := parse(fields[1], "t=")
	if err != nil {
		return 0, 0, 0, ErrCorruptStore
	}
	parallelism, err := parse(fields[2], "p=")
	if err != nil {
		return 0, 0, 0, ErrCorruptStore
	}
	if memory != uint64(argon2Memory) || timeValue != uint64(argon2Time) || parallelism != uint64(argon2Threads) {
		return 0, 0, 0, ErrCorruptStore
	}
	return uint32(memory), uint32(timeValue), uint8(parallelism), nil
}
