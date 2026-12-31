package auth

import (
	"bytes"
	"strings"
	"testing"
)

func TestArgon2idSaltAndWrongPassword(t *testing.T) {
	store := openTestStore(t)
	password := []byte("a long enough administrator password")
	if err := store.Bootstrap(password); err != nil {
		t.Fatalf("Bootstrap: %v", err)
	}
	if ok, err := store.Verify(password, "198.51.100.10"); err != nil || !ok {
		t.Fatalf("Verify(correct) = %v, %v; want true, nil", ok, err)
	}
	if ok, err := store.Verify([]byte("wrong password"), "198.51.100.10"); err != nil || ok {
		t.Fatalf("Verify(wrong) = %v, %v; want false, nil", ok, err)
	}

	var encoded string
	if err := store.db.QueryRow("SELECT password_hash FROM admin WHERE id = 1").Scan(&encoded); err != nil {
		t.Fatalf("read hash: %v", err)
	}
	if !strings.HasPrefix(encoded, "$argon2id$v=19$m=65536,t=2,p=2$") {
		t.Fatalf("stored hash %q lacks documented Argon2id parameters", encoded)
	}
	parts := strings.Split(encoded, "$")
	if len(parts) != 6 {
		t.Fatalf("stored hash %q is not PHC format", encoded)
	}
	salt, err := decodeB64(parts[4])
	if err != nil {
		t.Fatalf("decode salt: %v", err)
	}
	hash, err := decodeB64(parts[5])
	if err != nil {
		t.Fatalf("decode hash: %v", err)
	}
	if len(salt) != saltLength {
		t.Fatalf("salt length = %d, want %d", len(salt), saltLength)
	}
	if len(hash) != int(argon2KeyLength) {
		t.Fatalf("hash length = %d, want %d", len(hash), argon2KeyLength)
	}
	if bytes.Contains([]byte(encoded), password) {
		t.Fatal("stored hash contains the plaintext password")
	}

	// The same password must hash differently on another database because
	// every password gets a fresh random salt.
	other := openTestStore(t)
	if err := other.Bootstrap(password); err != nil {
		t.Fatalf("Bootstrap other: %v", err)
	}
	var otherEncoded string
	if err := other.db.QueryRow("SELECT password_hash FROM admin WHERE id = 1").Scan(&otherEncoded); err != nil {
		t.Fatalf("read other hash: %v", err)
	}
	if otherEncoded == encoded {
		t.Fatal("two databases reused the same salt/hash for the same password")
	}

	// Bounded input lengths are rejected before hashing.
	oversized := bytes.Repeat([]byte("a"), maxPasswordLength+1)
	if err := store.Bootstrap(oversized); !errorsIs(err, ErrInvalidPassword) {
		t.Fatalf("Bootstrap(oversized) error = %v, want ErrInvalidPassword", err)
	}
	if ok, err := store.Verify(oversized, "198.51.100.10"); ok || !errorsIs(err, ErrInvalidPassword) {
		t.Fatalf("Verify(oversized) = %v, %v; want false, ErrInvalidPassword", ok, err)
	}
	if err := store.Bootstrap(nil); !errorsIs(err, ErrInvalidPassword) {
		t.Fatalf("Bootstrap(empty) error = %v, want ErrInvalidPassword", err)
	}
	// Exactly the maximum length is accepted.
	maxPassword := bytes.Repeat([]byte("b"), maxPasswordLength)
	fresh := openTestStore(t)
	if err := fresh.Bootstrap(maxPassword); err != nil {
		t.Fatalf("Bootstrap(max length): %v", err)
	}
	if ok, err := fresh.Verify(maxPassword, "198.51.100.10"); err != nil || !ok {
		t.Fatalf("Verify(max length) = %v, %v", ok, err)
	}
}

func TestArgon2idDocumentedVector(t *testing.T) {
	// Documented test vector for the fixed parameters in password.go.
	// Salt is bytes 0x00..0x0f; password is "bouloulou-dashboard-vector".
	password := []byte("bouloulou-dashboard-vector")
	salt := make([]byte, saltLength)
	for i := range salt {
		salt[i] = byte(i)
	}
	derived, err := deriveKey(password, salt, argon2Time, argon2Memory, argon2Threads, argon2KeyLength)
	if err != nil {
		t.Fatalf("deriveKey: %v", err)
	}
	want := "2P8LcwZPCEBrwQwBjtELjguYkAxtLwES1xBNJCtnXq8"
	if got := encodeB64(derived); got != want {
		t.Fatalf("Argon2id vector = %s, want %s", got, want)
	}
}

func TestPasswordHashingGeneratesFreshSalt(t *testing.T) {
	password := []byte("random salt password")
	first, err := hashPassword(password)
	if err != nil {
		t.Fatalf("hashPassword first: %v", err)
	}
	second, err := hashPassword(password)
	if err != nil {
		t.Fatalf("hashPassword second: %v", err)
	}
	if first == second {
		t.Fatal("hashPassword reused salt/hash for the same password")
	}
	firstSalt := strings.Split(first, "$")[4]
	secondSalt := strings.Split(second, "$")[4]
	if firstSalt == secondSalt {
		t.Fatal("duplicate random salt generated")
	}
	if ok, err := verifyPassword(password, first); err != nil || !ok {
		t.Fatalf("verify first = %v, %v", ok, err)
	}
	if ok, err := verifyPassword(password, second); err != nil || !ok {
		t.Fatalf("verify second = %v, %v", ok, err)
	}
}
