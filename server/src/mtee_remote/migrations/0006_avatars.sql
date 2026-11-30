-- The avatar of an account (plan 143 G): one picture per user, kept as its bytes. The server
-- checks the type and the size when it is written (see avatars.py); the sha256 is its ETag.
CREATE TABLE user_avatars (
    user_id TEXT PRIMARY KEY REFERENCES users ON DELETE CASCADE,
    sha256 TEXT NOT NULL,
    content_type TEXT NOT NULL CHECK (content_type IN ('image/png', 'image/jpeg', 'image/webp')),
    data BLOB NOT NULL,
    updated_at_utc TEXT NOT NULL
);
