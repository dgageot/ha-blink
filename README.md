# Blink for Home Assistant (Live View, auth and arm state fixes)

Drop-in replacement for the built-in `blink` integration, fixing two bugs that
are present in Home Assistant core 2026.8. Later core fixes are merged in as well, up to
2026.12.

It keeps the `blink` domain, so it overrides the built-in integration and your
existing config entry, devices and entity IDs keep working. Nothing to re-add.

## Live View

Open a camera in Home Assistant or Maison to request live video. BlinkPy opens
an `immis://` Live View session only when Home Assistant connects its decoder.
The built-in `stream` integration serves HLS to viewers, sharing one session
per camera. No extra add-on, public port or Blink credentials on the phone are
needed. Snapshots still come from Blink's cache.

The first image can take several seconds while the camera wakes and Home
Assistant prepares the playlist. Blink limits session length; a reconnect can
interrupt playback. Cameras or accounts that cannot open an IMMI Live View
can still use snapshots. Two-way talk is not supported.

Keep **Preload stream** off and avoid always-live dashboard cards on battery
cameras. Home Assistant keeps the stream open briefly after the last viewer
leaves. Maison only starts Blink video when you open the camera, not while
browsing the grid.

Live View targets two-second HLS segments for Blink only. No global `stream:`
configuration change is needed. The actual segment length depends on how often
the camera sends a keyframe. Low-latency parts last half a second, so players start
sooner and stay closer to live.

## What it fixes

**Authentication dropping out after a restart.** `blinkpy` 0.25.x requires
`hardware_id` to be a UUID and silently replaces an invalid value with a random
one *without persisting it*. Core passes the literal string `"Home Assistant"`,
so every restart logged in as a brand new device and Blink revoked the refresh
token, asking for 2FA again. A real UUID is now generated once and stored on the
config entry, and reused on reauth and reconfigure.

**Sync module reported as disarmed when the state was unknown.** `sync.arm`
returns `None` whenever `blinkpy` fails to read the network state, and `None`
was rendered as "disarmed" — claiming the system was off while it may have been
armed. It now reports unknown.

**Arm/disarm snapping back.** Blink acknowledges the command before the endpoint
that reports the state catches up, so the refresh right after the command read
back the previous value. The requested state is now shown until a confirmation
refresh a few seconds later, after which Blink is authoritative again.

The per-camera motion detection switch had the same two problems and got the
same treatment.

**Tokens lost on restart.** Only the first token refresh was saved. Every one is now,
including the one made while starting.

**Clips downloaded again on every poll.** Cached clips and thumbnails are only fetched
again when they change.

## Requirements

Home Assistant 2026.8 or newer.

## Install

Via HACS, add this repository as a custom repository of type *Integration*,
install, and restart Home Assistant.

Manually, copy `custom_components/blink` into your `<config>/custom_components/`
and restart Home Assistant.

Expect **one** re-authentication prompt on first start, because the hardware ID
changes to a stable UUID. It should not ask again after that.

## Reverting

Remove `<config>/custom_components/blink` and restart. The built-in integration
takes over again. Since version 0.26.2 the stored configuration uses the same version
number as Home Assistant 2026.10 and newer, so go back to one of those: older versions,
including older versions of this repository, refuse to load it.

## Tests

```bash
pip install -r requirements-test.txt
pytest tests/ -q
```

## License

Apache-2.0, derived from
[home-assistant/core](https://github.com/home-assistant/core).
