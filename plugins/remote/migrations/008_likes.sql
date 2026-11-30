-- MTEE Remote, likes (plan 143 F): the server items that both sides agreed on at the last sync.
-- A like that differs from this set is sent (added or removed) on the next pass that sends.

CREATE TABLE remote_likes_synced (
    item_id TEXT PRIMARY KEY
);
