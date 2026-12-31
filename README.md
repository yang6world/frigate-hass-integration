<!-- markdownlint-disable first-line-heading -->
<!-- markdownlint-disable no-inline-html -->

<img src="https://raw.githubusercontent.com/blakeblackshear/frigate-hass-integration/master/images/frigate.png"
     alt="Frigate icon"
     width="35%"
     align="right"
     style="float: right; margin: 10px 0px 20px 20px;" />

[![GitHub Release](https://img.shields.io/github/release/blakeblackshear/frigate-hass-integration.svg?style=flat-square)](https://github.com/blakeblackshear/frigate-hass-integration/releases)
[![Build Status](https://img.shields.io/github/actions/workflow/status/blakeblackshear/frigate-hass-integration/build.yaml?branch=master&style=flat-square)](https://github.com/blakeblackshear/frigate-hass-integration/actions/workflows/build.yaml)
[![Test Coverage](https://img.shields.io/codecov/c/gh/blakeblackshear/frigate-hass-integration?style=flat-square)](https://app.codecov.io/gh/blakeblackshear/frigate-hass-integration/)
[![License](https://img.shields.io/github/license/blakeblackshear/frigate-hass-integration.svg?style=flat-square)](LICENSE)
[![hacs](https://img.shields.io/badge/HACS-default-orange.svg?style=flat-square)](https://hacs.xyz)

# Frigate Home Assistant Integration

Provides the following:

- Rich media browser with thumbnails and navigation
- Sensor entities (Camera FPS, Detection FPS, Process FPS, Skipped FPS, Objects detected)
- Binary Sensor entities (Object motion)
- Camera entities (Live view, Object detected snapshot)
- Switch entities (Recording, Detection, Snapshots, Improve Contrast)
- Services to control camera (manual events, PTZ control)
- Support for multiple Frigate instances.

## Camera speakers

An audio backchannel on a Frigate go2rtc stream enables a
`media_player.<camera>_speaker` entity. It supports HA audio media sources,
TTS, direct HTTP(S) audio URLs and `media_player.media_stop`. It does not
interrupt an active announcement. Use a WebRTC-compatible return codec
such as PCMA, PCMU or Opus. HA needs FFmpeg on its PATH and network
access to Frigate's WebRTC candidates, normally port 8555/UDP. HA reads the
audio and sends it over WebRTC. The camera does not need the media URL.

For a camera with `live.mode: on_demand`, HA registers the speaker from
the configured go2rtc streams without connecting to the camera. You can
play a notification before opening the live view. HA checks for an audio
backchannel when playback is requested and reports an error if none of the
configured streams support it. Playback may start video on the camera.
Finishing or stopping playback closes the speaker session and leaves other
viewers connected. On-demand playback uses native go2rtc backchannels only.

Enable the integration's WebRTC option on Home Assistant 2026.11 or later
for the native camera microphone. For HCNetSDK speakers use a Frigate build
with the SDK backchannel, configure a dedicated go2rtc live stream, set
`camera_events.source: hcnetsdk` and `camera_events.talk: true`, and restart
Frigate. Remove any previous external speaker bridge for that stream.

```yaml
action: media_player.play_media
target:
  entity_id: media_player.entrance_speaker
data:
  media_content_id: media-source://media_source/local/doorbell.mp3
  media_content_type: music
```

```yaml
action: tts.speak
target:
  entity_id: tts.piper
data:
  media_player_entity_id: media_player.entrance_speaker
  message: "Someone is at the door."
```

## Installation

Easiest install is via [HACS](https://hacs.xyz/):

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=blakeblackshear&repository=frigate-hass-integration&category=integration)

`HACS -> Integrations -> Explore & Add Repositories -> Frigate`

Notes:

- HACS does not "configure" the integration for you. You must go to `Configuration > Integrations` and add Frigate after installing via HACS.
- The `mqtt` integration must be installed and configured in order for the Frigate integration to work. As manual configuration is required for the `mqtt` setup, this cannot happen automatically.

For manual installation for advanced users, copy `custom_components/frigate` to
your `custom_components` folder in Home Assistant.

Please visit the [main Frigate
documentation](https://docs.frigate.video/integrations/home-assistant/)
for full installation instructions of this integration.

### Media Browsing

You will also need [media_source](https://www.home-assistant.io/integrations/media_source/) enabled in your Home Assistant configuration for the Media Browser to appear.

### Lovelace Card

There is also a [companion Lovelace card](https://github.com/dermotduffy/frigate-hass-card) for use with this integration.

<img src="https://raw.githubusercontent.com/blakeblackshear/frigate-hass-integration/master/images/lovelace-card.png">

## Documentation

For full usage instructions, please see the [central Frigate documentation](https://docs.frigate.video/integrations/home-assistant/).

## Maintainers

- [Blake Blackshear](https://github.com/blakeblackshear/)
- [Dermot Duffy](https://github.com/dermotduffy/)
- [Nick Mowan](https://github.com/NickM-27)
