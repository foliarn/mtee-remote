-- MTEE Remote: the audio hash of an MP3 is now the SHA-256 of its MPEG frames only (mpeg_audio.py),
-- no longer ffmpeg's streamhash, which also covered tag bytes appended after the last frame.
-- The cached MP3 hashes are dropped so the next pass hashes those files again; the server items'
-- new values arrive with the `metadata` entries of the server's rehash.

DELETE FROM remote_hash_cache WHERE lower(path) LIKE '%.mp3';
