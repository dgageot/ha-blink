# Blink for Home Assistant (auth and arm state fixes)

Drop-in replacement for the built-in `blink` integration, fixing two bugs that
are present in Home Assistant core up to and including 2026.8.

It keeps the `blink` domain, so it overrides the built-in integration and your
existing config entry, devices and entity IDs keep working. Nothing to re-add.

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

## Requirements

Home Assistant 2026.2 or newer.

## Install

Via HACS, add this repository as a custom repository of type *Integration*,
install, and restart Home Assistant.

Manually, copy `custom_components/blink` into your `<config>/custom_components/`
and restart Home Assistant.

Expect **one** re-authentication prompt on first start, because the hardware ID
changes to a stable UUID. It should not ask again after that.

## Reverting

Remove `<config>/custom_components/blink` and restart. The built-in integration
takes over again.

## Tests

```bash
pip install -r requirements-test.txt
pytest tests/ -q
```

## License

Apache-2.0, derived from
[home-assistant/core](https://github.com/home-assistant/core).
