# Changelog

Notable changes to PiBuddyCam. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow [Semantic Versioning](https://semver.org/). "Needs a new image" means the change
only reaches a device by reflashing; everything else arrives as an OTA update.

## [Unreleased]

### Changed
- Log lines and update messages now hide secrets in one shared way. Before, the Connect log, the
  signaling log and the updater each had their own redaction, so a secret held under a key such as
  `password` could slip through in one of them. A hidden value now reads `<redacted>` everywhere,
  without the former length hint (#2).
- The image build check now also fails when the console's session module (`admin_auth.py`) or the
  local WebRTC modules are missing from the image, so a packaging mistake is caught at build time
  and not on a camera (#3).
- For contributors: the console's local WebRTC live video is now tested through the real signaling
  endpoint, and the browser tests need aiohttp installed. Nothing changes on a camera.

### Fixed
- A timelapse that had to wait for another build is no longer sometimes built twice, which left a
  second copy of the same video in the list and on the storage.
- Where the log named only the type of an error (setup, Wi-Fi, hotspot, MQTT, console, settings,
  update download and install, and the rest), it now also says why. These lines appear at the
  normal log level. Passwords, keys, tokens and credentials or query strings in URLs that went into
  the failed step are hidden. Two diagnostics collection errors still log the type alone, because
  their message can quote the journal, and the update status messages in the console and Home
  Assistant are unchanged (#6).
- When the signaling link to Prusa Connect drops, the camera now stops the old connection's
  background tasks before it opens a new one. Before, a failing disconnect could leave them running,
  one set per reconnect. Whether this also explains the repeated drops is not confirmed (#4).
- The web console now stops its 1 fps snapshot refresh while the live video (WebRTC) is connected and
  starts it again when the video ends. Before, both ran at once and cost the camera CPU and Wi-Fi
  bandwidth for a lower-quality duplicate (#5).
- The setup wizard now asks for an optional TLS CA file for MQTT, as the web console already does.
  Before, a broker with a private CA could only be set up in the console after the wizard, and the
  wizard's *Test connection* always checked against the system trust store.

## [1.5.1]: 2026-11-25 (needs a new image)

### Removed
- The archived Rust cloud proxy (`_archive/proxy/`) is deleted from the repository, so its outdated
  dependencies no longer raise security alerts. It was not part of the camera app or the image;
  nothing changes for users. The last version is in tag `v1.5.0`.

### Security
- The internal H.264 stream (ports 8888 and 8889) now listens on `127.0.0.1` only, as documented.
  Before, anyone on the LAN could read the raw camera stream without a password. RTSP, ONVIF,
  snapshots and WebRTC are unchanged (#24).
- ONVIF and WS-Discovery requests with a document type declaration are rejected, so an XML
  entity expansion in a request can no longer cost memory or CPU.
- The MQTT connection test refuses TLS 1.0 and 1.1 explicitly.
- aiohttp, which serves the web console and the camera's local HTTP endpoints, is updated from
  3.14.3 to 3.14.5. This fixes 17 published advisories against 3.14.3 (PYSEC-2026-4365 to
  PYSEC-2026-4400), 11 of them rated high (#27). The library ships in the application bundle,
  not in the image's Debian packages.

### Changed
- Contributing: tests that read or parse `app/` files (source-structure checks) moved to
  `tests/app/test_<module>_structure.py`; mutation testing skips only those files and now counts
  the behaviour tests of every module (#33). Nothing changes on the device.
- Contributing: one setup for people and coding agents from
  [repo-kit](https://github.com/bullitt186/repo-kit). `CONTRIBUTING.md` has the Definition of
  Done every pull request is reviewed against, `docs/SCOPE.md` says what belongs in the project,
  architecture decisions live in `docs/adr/`, and feature work starts from an issue the maintainer
  has labelled `accepted`. New checks on pull requests: `PR hygiene`, a gitleaks secret scan and
  dependency review. No change for users of the camera.
- Contributing: CI lints the code. ruff checks Python and formats the lines a change touches,
  shellcheck checks the shell scripts, and ESLint checks the web console. The existing runtime code
  is not changed (baseline in `ruff.toml`). No change for users of the camera.
- Contributing: CI type-checks `app/` with mypy. New modules are strict, and existing modules keep
  the relaxations listed in `mypy.ini` until they are annotated. No change for users of the camera.
- Contributing: mutation testing with mutmut, `scripts/mutate.sh` for the changed modules and a
  weekly full run that reports the score without blocking pull requests. No change for users of
  the camera.

### Fixed
- The service that installs a signed update sets its file-creation mask (`UMask=0022`) itself, so
  installed release directories stay readable for the camera application whatever the system
  default is (#13). Needs a new image.

### Upgrade notes
- **Flash the 1.5.1 image.** The release workflow sets the bundle's `min_image_version` to 1.5.1,
  so a camera on an older image refuses this update over the air.
- **OTA-deliverable in principle:** the loopback-only internal stream, the ONVIF and MQTT hardening and the
  aiohttp update.
- **Needs a new image:** the `UMask` of the update install service. On an older image the service
  keeps the system default, as in 1.5.0.
- If you read the raw H.264 stream from another machine on ports 8888 or 8889, switch to RTSP
  (`rtsp://<device>:8554/live`) or ONVIF; those ports now answer only on the camera itself.

## [1.5.0]: 2026-10-11 (needs a new image)

A real setup wizard, network, time-zone and timelapse-trigger settings in the console, the
Connect snapshot and live stream working again, and a steadier, lighter video stream. Several
features need a new image; see *Upgrade notes*.

### Added
- Setup wizard: **Later** for the Prusa Connect token, the fingerprint and MQTT. Only Wi-Fi and the
  administrator password are required, so you can set up Wi-Fi first, switch your phone back to
  your normal network and add the token afterwards in the console. A banner reminds you until a
  token is saved, and saving it restarts the camera application. Without a token the camera makes
  no Prusa Connect requests. The restart verb is image-owned: needs a new image (an older image
  keeps saying a restart is required).
- Developer images: `image/scripts/build-image.sh --dev` builds an image with key-only SSH
  (`pibuddydev`, passwordless `sudo`) for debugging. Release images are unchanged and still ship
  with SSH off; the channel is recorded in `build-info.json`. Dev images also serve the setup
  wizard on every interface, Ethernet included. Needs a new image.
- A real setup wizard in the browser, in the look of the web console: start check, Wi-Fi scan
  list or manual network, Prusa Connect token, admin password, optional MQTT (with connection
  test) and fingerprint, a review with *Change* links, and a final page that says where to find
  the camera once the setup network is gone. It resumes after a reload. It replaces the
  placeholder page that only said "Submit this step through the setup API".
- The setup page opens by itself after joining `PiBuddyCam-Setup-<id>` (captive portal), on
  iPhone, Android, macOS and Windows. Needs a new image for the DNS part, see below.
- Network settings in the console (System, Network). Changes need a new image, see below.
  - Change Wi-Fi network and password, DHCP or a static IPv4 address, DNS servers, and the
    hostname, and scan for networks.
  - A change that does not come up within about a minute is reverted automatically; as a last
    resort the setup hotspot starts.
  - Time servers (up to three; blank means DHCP, then the Debian pool) and a clock status.
- Timelapse GPIO trigger for the Prusa GPIO Hackerboard (Camera, Timelapse trigger).
  - A layer pulse captures a frame taken after the pulse.
  - An optional recording pin creates one session folder per print and builds its video
    automatically.
  - The Timelapses view has a print-session picker and a warning while the clock is unsynchronized.
  - Wiring and printer G-code are shown in the console and in the [user guide](docs/user-guide.md).
- `http://<address>` now redirects to the HTTPS console instead of showing plain text.

- Home Assistant gets two optional entities for the GPIO trigger (recording, pulse-to-frame
  time); the MQTT state document gains `timelapse_recording` and `timelapse_trigger_latency_s`.
- Finished print sessions can be deleted from the Timelapses view (frames, optionally the built
  video), after an acknowledgement and your password. Loose frames and videos still cannot.
- Time zone setting (System, Network): the camera's own zone, applied now and after every reboot.
  Needs a new image (new helper verb).
- Network watchdog: a claimed camera with no usable Wi-Fi for 10 minutes starts the setup hotspot
  and retries its network every 10 minutes (disable with `PIBUDDYCAM_NETWORK_WATCHDOG_MINUTES=0`).
  Needs a new image. The hotspot is open, so its login page is reachable in range while it runs.

### Fixed
- At 180° the picture is no longer sometimes upside down with red and blue swapped. `rpicam-vid --rotation 180` relied on sensor flips that did not always reach the OV5647; the camera now flips in the Pi's ISP. 1080p runs at 25 fps. App change, no new image.
- Video readers no longer freeze at random. When a snapshot or other reader disconnected, the stream multiplexer could remove a *different* reader's queue (empty queues compare equal), so RTSP, WebRTC or the monitor stopped getting frames while their connection stayed open, and the dropped queue's memory and polling thread leaked. The multiplexer also forwarded the stream in 64 KB batches, so frames arrived in bursts with 0.2–0.4 s pauses; it now forwards each write of the encoder right away. Arrives with the application update and takes effect the next time the camera source restarts (for example a reboot or a quality change).
- Saving MQTT settings in the console restarts the camera application, so MQTT connects right away. It used to need a manual restart: the MQTT service is only built when the application starts, and the console just said a restart was required. Saving without a change restarts nothing.
- The console's local monitor shows a picture again. The admin service lacked `XDG_CACHE_HOME`, so every capture rescanned the GStreamer plugins (about 12 s on a Zero 2 W) and hit the 10 s limit before the first frame. Needs a new image.
- The setup wizard no longer drops the Wi-Fi it just joined when the camera target is slow to start. It waited only about 3 s for `pibuddycam.target`, which stays `inactive` until the setup service has stopped, then treated that as a failure and restarted the hotspot over the live station link. It now waits up to 20 s and counts a queued start job as coming up. Needs a new image.
- The status message tells Prusa Connect when snapshot upload is switched off (`camera_status` tag
  5: `1` uploading, `2` disabled) instead of always saying it is on. All four fields of
  `camera_status` are now recovered and documented; the lamp brightness slider in the Prusa app
  does not come from them.
- Connect shows the camera's snapshot again ("The snapshot is not available" is gone). Prusa
  moved the camera API: `webcam.connect.prusa3d.com` now answers every upload with a `301`, which
  the camera does not follow, and the redirect target has no camera API. The default server is
  now `connect.prusa3d.com`, and the old values in a stored configuration are mapped to it. The
  console restarts the camera application after a server, fingerprint or token change. Needs a
  new image for the default; the stored value is migrated when the configuration is read.
- The live stream in Prusa Connect works again. The camera's offer named its media section
  `video0`, but Connect hands every camera ICE candidate to the browser with `sdpMid` `"0"`.
  Chrome rejected each of them ("Error processing ICE candidate"), so the browser knew no
  candidate of the camera and the connection never came up. The offer now leaves with media
  id `0`, and the viewer's answer is mapped back for the camera's own pipeline.
- The setup wizard no longer tears down the Wi-Fi it just joined. Starting `pibuddycam.target`
  makes systemd stop the wizard's own service and cut off the running `sudo` helper, so the start
  was reported as failed ("camera target failed to start; device stayed in setup") although the
  camera was starting. The wizard then restarted the setup hotspot, which dropped the new Wi-Fi
  connection. A failed helper call now only counts as a failure when the target is not coming
  up either.

### Changed
- The video stream uses a fixed encoder bitrate by quality: about 1.5 Mbit/s (SD), 3 Mbit/s (HD) and 4 Mbit/s (FHD). Without `--bitrate` rpicam-vid used its default of about 10 Mbit/s. This also lowers the load on the snapshot decoder and the Wi-Fi link. The values are **[assumption]** for a still scene, so check picture quality on your device. App change, no new image.
- The stream multiplexer uses about half the CPU (7.6–7.7% of a core instead of 14.8–15.9% under the same load): each reader now sleeps until new video arrives instead of checking its queue 200 times a second. Takes effect the next time the camera source restarts.
- A snapshot and the console's local monitor return as soon as the first frame is decoded, not after a fixed 10 s run: the monitor refreshes every few seconds instead of every ~10 s. The 10 s stay as the upper limit.
- When a claimed camera falls back to the setup hotspot, the phone's sign-in window shows how to
  reach the console (`https://192.168.4.1/admin`) instead of "404: Not Found".
- MQTT now defaults to plain `mqtt://` (port 1883) instead of `mqtts://`. The console shows both schemes, and a failed TLS handshake tells you to use `mqtt://` for a broker without TLS. A stored `mqtts://` URI is unchanged.
- The setup wizard's Wi-Fi scan uses the root `wifi-scan` verb.
- Setup requests (`/setup/step/<n>`, `/setup/finish`, `/setup/wifi/scan`) must be JSON and are
  refused for a foreign `Host`; new read route `GET /setup/state`.
- `pibuddycam-priv` gains the verbs `network-apply`, `hostname-apply`, `wifi-scan` and `ntp-apply`.

### Upgrade notes
- **OTA-deliverable:** the HTTP redirect, the Network and timelapse UI, the API, the settings and
  the session storage and builds.
- **OTA-deliverable:** the setup wizard page and the captive-portal redirects in the setup server.
- **OTA-deliverable:** the hotspot info page of the camera's port-80 server.
- **Needs a new image:** the captive-portal DNS of the setup network
  (`/etc/NetworkManager/dnsmasq-shared.d/50-pibuddycam-captive.conf`). Without it the wizard
  still works at `http://192.168.4.1`, it just doesn't open by itself.
- **Needs a new image:** applying network changes, the hostname, Wi-Fi scanning (root helper verbs,
  the `pibuddycam-network-apply` unit), access to the GPIO chip (the `gpio` group and udev rule),
  and the persistent clock and DHCP time servers (the NetworkManager dispatcher script and the
  state-directory mount). On an older image the UI degrades: the Network card reports *needs a
  newer image*, and the GPIO status shows *permission denied*.
- The image installer now creates missing device groups (`gpio` among them) and no longer ignores
  a failing group assignment.

## [1.4.0]: 2026-09-28 (needs a new image)

The project is now **PiBuddyCam** and is prepared for open source. This is the first image with
the new names, the built-in update source and the new signing key.

### Changed
- The project, repository (`bullitt186/pibuddycam`) and runtime are renamed:
  - service account and directories `pibuddycam` (`/data`, `/etc`, `/opt`, `/usr/share`);
  - units `pibuddycam*.service` and `pibuddycam.target`;
  - helper `pibuddycam-priv`;
  - updater config `/etc/pibuddycam-updater.conf` and `PIBUDDYCAM_*` variables;
  - hostname `pibuddycam`, setup network `PiBuddyCam-Setup-<id>`;
  - image and bundle files `pibuddycam-*`.
- The MQTT prefix and Home Assistant discovery IDs are now `pibuddycam`. Home Assistant creates a
  new device; delete the old `buddy3d_*` one.
- The repository is reorganised for contributors:
  - new user and contributor documentation;
  - `app/` (formerly `pi-impersonator/`), with tests grouped by area;
  - historical material moved to `_archive/`.

### Added
- New images check this project's GitHub releases for updates by default. You still approve every
  install.
- The updater enforces a release's minimum image version, using the image's own build info.
- A release refuses to start on a pre-rename image, so the old updater rolls back instead of
  leaving the device broken.

### Security
- The release-signing key is rotated (new key ID `704A1F5710E6EA94`). Images from 1.4.0 on trust
  only the new key.

### Removed
- The legacy `config.ini` developer install and its importer. The flashable image is the only
  supported install path.
- The Rust cloud proxy, now archived and unmaintained.

### Upgrade notes
- Reflash with the 1.4.0 image and run the setup wizard again. An OTA update from 1.3.x rolls
  back, and 1.3.x images can't verify releases signed with the new key.

## [1.3.1]: 2026-09-27

### Added
- The first release built by the arm64 release pipeline, including a flashable image with the
  rotation-capable camera service.

### Fixed
- CI works on fresh checkouts (a missing icon, a test without its PyYAML guard), and the
  signature and image tests really run.

## [1.3.0]: 2026-09-27

### Added
- A camera image rotation setting (0°/90°/180°/270°) in the web console, applied to every stream
  and still and kept across reboots. **Needs a new image**, which 1.3.1 provides.
- Configuration load errors are logged loudly instead of silently running with an empty token.

### Changed
- MQTT commands run on the runtime's event loop.
- The default rotation is 0°. Before this release 180° was hard-coded, so select 180° once if
  your camera is mounted upside down.

[Unreleased]: https://github.com/bullitt186/pibuddycam/compare/v1.5.1...HEAD
[1.5.1]: https://github.com/bullitt186/pibuddycam/compare/v1.5.0...v1.5.1
[1.5.0]: https://github.com/bullitt186/pibuddycam/compare/v1.4.0...v1.5.0
[1.4.0]: https://github.com/bullitt186/pibuddycam/compare/v1.3.1...v1.4.0
[1.3.1]: https://github.com/bullitt186/pibuddycam/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/bullitt186/pibuddycam/releases/tag/v1.3.0
