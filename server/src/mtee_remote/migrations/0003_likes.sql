-- MTEE Remote, likes (plan 143): one liked-items set per user, with a revision that counts the
-- changes of the set. The like time keeps the first like; a second like of the same item keeps it.

CREATE TABLE record_likes (
    user_id TEXT NOT NULL REFERENCES users ON DELETE CASCADE,
    item_id TEXT NOT NULL,
    liked_at_utc TEXT NOT NULL,
    PRIMARY KEY(user_id, item_id)
);

CREATE TABLE record_likes_revision (
    user_id TEXT PRIMARY KEY REFERENCES users ON DELETE CASCADE,
    revision INTEGER NOT NULL
);
