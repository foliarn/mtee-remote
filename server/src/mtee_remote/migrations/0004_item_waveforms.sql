-- The waveform of an item, computed on the server (plan 143 D). One row per item: a new revision of
-- the item replaces it, and a row of another revision or algorithm version is computed again.
CREATE TABLE item_waveforms (
    item_id TEXT PRIMARY KEY REFERENCES items(item_id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    duration_us INTEGER NOT NULL,
    algorithm_version INTEGER NOT NULL,
    points BLOB NOT NULL,
    computed_at_utc TEXT NOT NULL
);
