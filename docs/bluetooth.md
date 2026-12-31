# Bluetooth and pairing

## Which adapter

The ring's signal is weak, and away from its charger the ring is mostly silent.
What counts is an adapter or a proxy right next to the charger. By itself, Home
Assistant reads the ring only if its signal is -85 dBm or closer to 0. The setup
shows the signal. Two or three feet can already be too far: another project
[measured](https://github.com/skontzias1/oura-ring-local-home-assistant/blob/main/docs/setup.md)
-90 to -94 dBm there with an ESP32 whose antenna is printed on the board, and
-66 dBm right next to it.

| | |
| --- | --- |
| Bluetooth adapter in the Home Assistant machine | Not tested yet |
| ESP32 as an ESPHome Bluetooth proxy | Another project [reads a Gen 3 this way](https://github.com/skontzias1/oura-ring-local-home-assistant). With this integration, one Oura Ring 4 was paired this way; a whole reading has not been seen yet |
| Proxy that only listens | Does not work: Home Assistant has to connect to the ring |

That project found out what it takes with an ESP32:

- A ring that was reset first, and is no longer used with the Oura app. An Oura
  Ring 4 that was in use with the app paired with an ESP32 without a reset. Do not
  reset yours for this integration: it needs the key that the app made.
- A classic ESP32. An ESP32-C3 paired with the ring and never connected to it
  again.
- ESPHome 2026.11 or newer. ESPHome 2026.10 forgets a pairing once the ring has
  connected again.
- The project's add-on for ESPHome, `oura_bond`. Without it, a pairing can also
  be forgotten after a connection that failed.

Its [setup page](https://github.com/skontzias1/oura-ring-local-home-assistant/blob/main/docs/setup.md#1-prepare-the-esp32) shows how to
prepare a board, and how to add this to a proxy that you already have. Two
things to know:

- The button **Forget ring pairing** in its example removes every pairing on
  that board, also those of other devices.
- A proxy has three connections by default. If other devices hold them all, the
  ring is heard but cannot be read.

## What pairing means

- The ring talks only over an encrypted link, so it has to be paired. The
  pairing is between the ring and one adapter or proxy. Home Assistant remembers
  which one, and never reads the ring through another.
- Home Assistant pairs in the setup, with the ring that you choose there and with
  no other. An ESPHome proxy does not say when it has forgotten a pairing. It may
  then ask the same ring for a new one at the next reading.
- **It is not known yet what this means for the phone.** Most reports say that a
  ring that is in use with a phone turns other devices away. One says that a
  ring keeps only one pairing at a time. If the app matters to you, wait until
  this has been tested.

If the app no longer finds the ring afterward, go to **Settings > Devices &
services > Oura Ring BLE**, choose **Disable** in the menu of the ring, put the
ring on its charger and open the app. Do not remove the ring in the phone's
Bluetooth settings: it may not pair with the phone again.

**Do not reset the ring to make pairing work.** A reset deletes its key, its
pairings and all measurements that are still on it.

## If the ring does not pair

Turn Bluetooth off on the phone, in **Settings**: the button in Control Center
only pauses it. Then try again. The log of Home Assistant says more:

| In the log | What it means |
| --- | --- |
| `Pairing failed due to error: 85` | The ring refuses. It may be in use with a phone. Or it knows this proxy already, and the proxy has forgotten the pairing: restart the proxy once and try again, since the pairing is often still stored on it. If that does not help, use another proxy or adapter |
| `Pairing failed due to error: 102` or `99` | The link was too weak or too slow. Move the ring closer |
| `the adapter has no free connection` | Other devices hold all connections of this proxy |

If a ring that was paired refuses later, Home Assistant stops trying and tells
you so on the **Settings** page.

## Another place, another adapter

Choose **Reconfigure** in the menu of the ring. Home Assistant looks for the
ring, and pairs with it through the adapter or proxy that hears it best at that
moment. The measurements stay.
