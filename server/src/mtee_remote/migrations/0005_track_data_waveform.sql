-- The track data layer `waveform` (plan 143 D): the layer check of 0002 lists the old layers only.
-- SQLite cannot change a CHECK constraint, so the table is rebuilt with the same columns and keys.
CREATE TABLE record_track_data_new (
    user_id TEXT NOT NULL REFERENCES users ON DELETE CASCADE,
    item_id TEXT NOT NULL,
    layer TEXT NOT NULL CHECK (layer IN ('analysis', 'loudness', 'corrections', 'waveform')),
    value_json TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL,
    PRIMARY KEY(user_id, item_id, layer)
);
INSERT INTO record_track_data_new (user_id, item_id, layer, value_json, updated_at_utc)
    SELECT user_id, item_id, layer, value_json, updated_at_utc FROM record_track_data;
DROP TABLE record_track_data;
ALTER TABLE record_track_data_new RENAME TO record_track_data;
