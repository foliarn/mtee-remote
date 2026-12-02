# Changelog

All notable changes to MTEE Remote (the plugin and the server) are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.1.0] - 2026-12-02

First public release. The plugin needs MTEE 0.3.1 or later.

### Plugin
- Connect MTEE to your server (address, user name, password asked once). The server's songs and
  folders appear at once and play by streaming, at the original quality or a converted level,
  with gapless playback, seeking and the next song prepared ahead.
- Backup is off until you choose it. Right after connecting, a dialog lists your library folders:
  each one ticked is backed up to its own collection on the server (`music/<folder name>`, a
  suffix for two folders with the same name). Before anything is sent, each folder shows what is
  already on the server and what will be sent. Songs already sitting loose at the root of `music`
  that match a folder move into its collection without being uploaded again.
- The Sync page (the Sync button of the Remote window): backed up folders (tick or untick),
  songs being sent with their progress, songs only on the server (download one, or a whole
  collection: a missing folder is created and added to the library), playlists and likes,
  conflicts, and Sync now.
- Sync runs on its own: new and changed songs are sent 10 seconds after their file stops
  changing; the header cloud shows the progress and the Remote window foot what is happening.
- Track lists show "All", "On this PC" and "Only on the server", with a cloud on server-only
  songs. Right-click a song to "Free up space (keep on server)" or "Download to this PC". Deleting
  a synced song asks "Delete from this PC" or "Delete everywhere".
- Playlists, likes, the profile avatar, settings and track data (analysis, loudness, waveforms)
  sync between devices. Conflicts are listed for you to decide.
- Tags of server songs can be edited and server songs renamed; the Info tab shows their tags,
  file details and dates.
- Database backups of the library on the server, on a schedule or by hand.

### Server
- Docker server (Python) that keeps each user's library, a change journal and the uploaded
  files; adopts an existing music folder in place; multi-user accounts with per-device tokens.
- Streams the original file or a transcode (cached, HTTP ranges, progressive for FLAC and Opus).
- Watches the music folder (Linux file events) so files added, moved or deleted by hand show up
  within seconds; analyses songs no device has analysed, at low priority.
- Trash that empties itself after 30 days.
- `mtee-remote-admin`, a terminal program to install, configure and update the server (usable,
  not finished: its next version comes with the next release). Admin commands include
  `reread-metadata` and `rehash-audio`.

### Fixed
- The audio hash of an MP3 covers its MPEG frames only, so editing an MP3's tags no longer stops
  a song from being recognised on the server (run `mtee-remote admin rehash-audio --mp3-only`
  once on a server installed before 0.1.0).
