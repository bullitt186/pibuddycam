# Development

How to work on PiBuddyCam: repository layout, tests, CI, building images and testing on hardware.
Contribution rules (commits, PRs, what must never be committed) are in
[CONTRIBUTING.md](../CONTRIBUTING.md). How the pieces fit together is in
[architecture](architecture.md).

## Repository layout

| Path | Contents |
|---|---|
| `app/` | The appliance runtime (Python), its systemd units (`app/systemd/`) and the web console (`app/web/`). See [app/README.md](../app/README.md) |
| `image/` | The SD-card image build (rpi-image-gen layer, installer, validator, release scripts). See [image/README.md](../image/README.md) |
| `tests/` | `app/`, `image/` and `docs/` unit tests; `e2e/` Playwright console tests |
| `docs/` | Documentation. `reverse-engineering/` holds the protocol knowledge, `adr/` the architecture decisions |
| `research/` | Firmware-analysis helpers (Ghidra scripts) |
| `.github/workflows/` | CI and the release pipeline |
| `_archive/` | Historical material. Not maintained |

## Runtime stack

| Component | Used for |
|---|---|
| Python 3.13 (Debian trixie), stdlib-first | All application code. Third-party wheels are pinned with hashes in `image/requirements.lock`: aiohttp, python-socketio, paho-mqtt |
| GStreamer + PyGObject | RTSP servers (`gst-rtsp-server`), WebRTC (`webrtcbin`, needs `gstreamer1.0-nice`), JPEG capture |
| rpicam-apps / libcamera | Camera capture (`rpicam-vid`, `libcamerasrc`) |
| NetworkManager | Wi-Fi station and the setup hotspot |
| rpi-image-gen (pinned) | Building the image |
| minisign | Signing and verifying releases |

## Tests

The unit tests need only the Python standard library. PyYAML, `minisign`, `mtools` and
`dosfstools` are optional; without them a few image and signature tests are skipped.

```sh
python3 -m unittest discover -s tests -t .      # all unit tests
python3 -m unittest tests.app.test_rotation -v   # one module
python3 -m compileall -q app tests               # byte-compile
for f in image/scripts/*.sh app/*.sh image/assets/*.sh image/assets/pibuddycam-priv \
         image/assets/networkmanager/dispatcher.d/*; do bash -n "$f"; done   # shell syntax
python3 scripts/check_lint.py                    # ruff lint, ruff format (changed lines), shellcheck
npm ci && npm run lint                           # ESLint for app/web/
mypy                                             # type check of app/ (mypy.ini)
scripts/mutate.sh                                # mutation testing of the changed app modules
```

The lint tools are pinned in `requirements-dev.txt` (ruff) and `package.json` / `package-lock.json`
(ESLint); nothing of them ships on the device. shellcheck comes from the system package manager.

The web console has an offline end-to-end suite that drives Chromium against a fake runtime:

```sh
npm install -g playwright && npx playwright install chromium   # once
NODE_PATH="$(npm root -g)" tests/e2e/run.sh
```

CI runs it in the `console-e2e` job (with `E2E_REQUIRED=1`, so a missing browser fails instead of
skipping) on release pull requests (head branch `release/…`) and nightly, not on every pull request
(repo-kit ADR-0012). Run it locally when you change `app/web/` or the admin HTTP API.

The local WebRTC scenarios run against a second server, `tests/e2e/webrtc_server.py`, which needs
aiohttp (`python3 -m pip install --require-hashes -r image/requirements.lock`). It serves the real
aiohttp adapter and `local_webrtc.py` with a fake GStreamer (`tests/fake_gi.py`), and the browser
connects ICE to it over the machine's default-route address. It does not cover real GStreamer,
DTLS, media or H.264 negotiation (Playwright's Chromium has no H.264, so the fake offer lists VP8
too); check those on a Pi.

The console script is split into ES modules under `app/web/` (`app.js` is the entry point). They
import each other with `?v=__ASSET_VERSION__`, which the server replaces with the content hash, so
every new module must also be added to `ASSET_ALLOWLIST` in `admin_http.py`.
The setup wizard is a separate page, `setup.html` with the self-contained `setup.js` (it imports
no console module, so the captive-portal page stays small). The E2E harness serves it with
`POST /__e2e/reset {"mode": "setup"}`; the harness has no `/data` mount, so the provisioning
state does not advance past `unclaimed` there.

The `tests/app` package redirects every path that points into `/data` to a throw-away directory
(`tests/app/__init__.py`); a test that needs a real path must inject it.

Lint rules are in `ruff.toml` and `eslint.config.mjs`. `ruff format` (quotes as written, lines up
to 100 characters) checks only the lines a change touches, so a small change never reformats a
whole module; format new code with `ruff format --range=<first>-<last> <file>` or format new files
completely. Existing app modules are exempt from the ruff rules they broke when lint was introduced
(per-file entries in `ruff.toml`); fix those findings when you change the module for its own reason
and delete its entry.

mypy checks `app/` strictly (`mypy.ini`; install `requirements-dev.txt` and the runtime lock so
aiohttp and paho-mqtt bring their types). The app was written without annotations, so each existing
module is relaxed only in the strict options it broke when the check was introduced. New modules
are fully strict. When you annotate a module, remove its relaxations; never add a module to a
section, and keep every module in one section only (a second section silently replaces the first;
`tests/tooling/test_mypy_config.py` checks this).

Coverage of a line says it ran, not that a test notices a wrong result. `scripts/mutate.sh` runs
mutmut (`requirements-dev.txt`) on the app modules changed against `origin/main`, against the tests
in `tests/app/`. It works in a staging copy, `.mutmut/`, because mutmut names mutants after the
file path while the tests import the app modules as top-level names. Tests that read or parse
files of `app/` instead of running the code (for example `ast.parse` of `main.py`, a unit file or
a web asset) are source-structure tests and live in `tests/app/test_<module>_structure.py`, next
to the behaviour tests in `tests/app/test_<module>.py`. The mutation run skips the structure files:
they would read the much larger mutated files, which takes minutes per test, and cannot kill a
mutant. `tests/tooling/test_structure_tests.py` fails when another test file reads app files.
Treat a surviving mutant in
code you changed as a missing or weak assertion: add a test that kills it, or say in the pull
request why the mutant is equivalent. `scripts/mutate.sh --results` lists the survivors;
`scripts/mutate.sh --all` mutates all of `app/` (about 40,000 mutants, hours). The weekly
`Mutation testing` workflow runs the full set, one job per module, and reports the score; it
never blocks a pull request.

## Continuous integration

`.github/workflows/ci.yml` runs on every push and pull request, on Python 3.12 and 3.13:
- the unit tests, with PyYAML, minisign, mtools and dosfstools installed, plus the hash-locked
  runtime dependencies so the aiohttp-based tests run (they skip without it);
- the console end-to-end suite (a separate `console-e2e` job, only on release pull requests and
  nightly);
- lint and format: `scripts/check_lint.py` and ESLint (a separate `lint` job);
- the type check: mypy over `app/` (a separate `typecheck` job);

`.github/workflows/mutation.yml` runs the full mutation test weekly and only reports the score.
- byte-compilation;
- `bash -n` on all scripts;
- a secret scan of the changed files (`image/scripts/scan-secrets.sh`);
- `git diff --check`.

The tests run on a fresh checkout. A file that exists only on your disk (for example, one excluded
by `.gitignore`) passes locally and fails in CI. The image tests check this for required files.

Keeping CI green:
- **Optional tools.** A test that needs one (PyYAML, minisign, openssl, sfdisk, …) uses
  `unittest.skipUnless`. Add the tool to the CI install step so the test really runs there.
- **Required files.** A file the build or tests need must be tracked, with a `.gitignore`
  negation if a pattern like `*.png` would exclude it. Add it to the required-files list in
  `tests/image/test_image_scaffolding.py`.
- **Secret scan.** The scan uses source mode for `.py`/`.rs`/`.proto` files and artifact mode for
  everything else. Test directories, fixtures and docs (including `_archive/docs/`) are excluded. Names like `token=…` or `password=…` in
  shell or YAML trip it, so pick neutral variable names. Placeholders use `<PLACEHOLDER>` form.

Two shared workflows from [repo-kit](https://github.com/bullitt186/repo-kit) run as well:
`.github/workflows/security.yml` (gitleaks secret scan and dependency review on every pull
request, a full-history secret scan weekly) and `.github/workflows/pr-hygiene.yml` (`PR hygiene`:
code changes come with a test change and a `CHANGELOG.md` entry, ADRs are well-formed, Markdown
links resolve; see [CONTRIBUTING.md](../CONTRIBUTING.md#definition-of-done)). Dependabot proposes
GitHub Actions updates weekly.

Releases are built by `.github/workflows/release.yml` on a native arm64 runner. See
[releasing](releasing.md).

## Building an image

Images are built natively on arm64 Debian trixie, for example on a Raspberry Pi 5. Foreign-architecture
builds are refused.

```sh
git clone --branch v2.8.0 --depth 1 https://github.com/raspberrypi/rpi-image-gen /path/to/rpi-image-gen
RPI_IMAGE_GEN_DIR=/path/to/rpi-image-gen image/scripts/build-image.sh
```

The pinned revision, layout, validation (`validate-image.sh`) and release assembly are described
in [image/README.md](../image/README.md).

## Testing on hardware

- **Application changes:** build a signed bundle with `image/scripts/make-app-release.sh` (see
  [releasing](releasing.md#manual-fallback-application-bundle-only)). Serve it with a manifest,
  point the device's `/etc/pibuddycam-updater.conf` at it, and install from the console.
  Don't copy files onto a running device. `/opt/pibuddycam` is only the factory fallback.
- **Image changes** (units, packages, helpers, boot configuration): build and flash a new image.
  For a quick experiment you can remount `ROOT` read-write and install the exact file from the
  repository. That write **persists**, so remount read-only afterwards and commit the identical
  change to `image/`.
- **Configuration files** must stay owned by `pibuddycam`: `device.toml` `0640`, `secrets.toml`
  `0600`. A root-owned `secrets.toml` makes the app send an empty token.
- **Developer image.** `image/scripts/build-image.sh --dev` builds an image with SSH on, for
  debugging. Point `PIBUDDYCAM_DEV_SSH_PUBKEY_FILE` at an SSH **public** key. The image has a
  `pibuddydev` login (key only, no password, no root login) with passwordless `sudo`, so you can
  remount `ROOT` read-write and edit `/opt/pibuddycam` or `/data/pibuddycam`. The build records
  `channel: dev` in `build-info.json`. `ROOT` is read-only, so the SSH host key is created once on
  `/data/pibuddycam/ssh` and survives reboots. A dev image also serves the unclaimed setup wizard on
  every interface (Ethernet included, `http://<ip>/`), so anyone on the LAN can claim an unclaimed
  dev camera; release images keep it on the setup hotspot only. **Never publish a dev image**: `release.yml` always builds
  the `release` channel, and `validate-image.sh` fails a release image that carries dev SSH material.
- A diagnostic card with SSH enabled (Raspberry Pi Imager can do this) and a USB Ethernet adapter
  (`[pi02] dtoverlay=dwc2,dr_mode=host`) make on-device iteration much faster.

The [field notes](hardware.md#field-notes-from-hardware-bring-up) list defects that only showed up
on real hardware. Read them before changing the image, units or camera path.

## Protocol work

Changes to how PiBuddyCam talks to Prusa Connect start from the
[reverse-engineering docs](reverse-engineering/README.md). Every protocol change names a `GAP-*`
item in the [gap tracker](reverse-engineering/gap-tracker.md), is backed by firmware or capture
evidence, and adds decoded or golden-byte tests. Never infer a field number or enum value.
