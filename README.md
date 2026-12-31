# Oura Ring BLE for Home Assistant

[![HACS: custom repository](https://img.shields.io/badge/HACS-custom%20repository-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories/)
[![Validate](https://github.com/ciaran-png/ha-oura-ble/actions/workflows/validate.yml/badge.svg)](https://github.com/ciaran-png/ha-oura-ble/actions/workflows/validate.yml)
[![Tests](https://github.com/ciaran-png/ha-oura-ble/actions/workflows/ci.yml/badge.svg)](https://github.com/ciaran-png/ha-oura-ble/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Reads an Oura Ring over Bluetooth and shows it in Home Assistant: when you
slept, heart rate, heart rate variability, skin temperature, blood oxygen,
respiratory rate and battery. You enter the ring's key once. From then on Home
Assistant reads the ring by itself while it is on its charger, and files every
measurement under the hour in which it was made.

<p align="center">
  <img src="docs/images/dashboard.png" alt="A Home Assistant dashboard for an Oura Ring: the figures of last night, sleep and sleeping heart rate over two weeks, heart rate and skin temperature hour by hour" width="860">
  <br>
  <sub>All pictures show a simulated ring with made-up values.</sub>
</p>

## How well is it tested?

**No real ring has been read to the end yet.** One Oura Ring 4 was paired, the
rest of the table is open. The integration is built on what other
projects found out about the ring, see [Credits](#credits). The tests run it
against a simulated ring, on Home Assistant 2026.10.4 and 2026.12.3.

| With a real ring | Result |
| --- | --- |
| Oura Ring Gen 3 | Not tested yet |
| Oura Ring 4 | Paired with its own key, on one ring. A whole reading has not been seen yet |
| Oura Ring 5 | Not tested yet |
| Next to the Oura app | They take turns: while Home Assistant had the ring, the app could not connect. After Home Assistant let go, the app connected again without a new setup |
| A night that the Oura app has not synced | Not tested yet |
| Through an ESPHome Bluetooth proxy | Pairing worked with the ring next to the ESP32, and not from about 1.5 m (5 ft) away |
| Through a Bluetooth adapter in the Home Assistant machine | Not tested yet |
| Key finder, with a real backup | Not tested yet |

A [report](https://github.com/ciaran-png/ha-oura-ble/issues/new/choose) is
welcome, whether it works or not.

## Before you start

- **The ring has to be paired with Home Assistant.** A ring that is in use with
  the Oura app may refuse that, and the phone may lose its own pairing. On the
  one ring tried so far the phone kept it. If the app matters to you, wait until
  more is known. More about it is in
  [Bluetooth and pairing](docs/bluetooth.md).
- **The ring talks to one device at a time.** The phone and Home Assistant take
  turns.

## What you need

- An Oura Ring Gen 3, Oura Ring 4 or Oura Ring 5 that was set up with the Oura
  app.
- Home Assistant 2026.10 or newer.
- Bluetooth right next to the ring's charger: an adapter in the Home Assistant
  machine, or an ESP32 as an ESPHome Bluetooth proxy.
  [Which ones](docs/bluetooth.md#which-adapter)
- The ring's key. To get it you need, once, the iPhone with the Oura app and a
  Mac or a Windows computer. [How to find the key](docs/key.md)

## What you get

| Sensor | What it shows |
| --- | --- |
| Heart rate | The newest one that the ring has stored. The attribute `measured_at` says from when |
| Sleep start, Sleep end, Time in bed | The longest sleep of the last night, as the ring noticed it. Being awake for less than an hour does not end it. Less than three hours does not count as a night |
| Average sleeping heart rate, Lowest sleeping heart rate | Of the ring's five-minute averages |
| Heart rate variability | The average of the night, in milliseconds (RMSSD) |
| Skin temperature | The median of the night, at the finger. It is not body temperature, and not the difference from your usual temperature that the app shows |
| Blood oxygen | The average of the night |
| Respiratory rate | The average while asleep |
| Time asleep, Deep sleep, Light sleep, REM sleep, Awake | As the ring itself sorted the night |
| Battery | The charge when the ring was last read |
| On charger | Whether the ring is on its charger. Unknown while the ring is silent, or if it does not say so |
| Last read, Newest measurement | When the ring was last read to the end, and how recent its data is |

The button **Read now** reads the ring without waiting for the next turn.

The sensors for a night have the attribute `night`: the day on which you woke
up.

Blood oxygen, respiratory rate and the sleep stages, from **Time asleep** to
**Awake**, only appear once the ring has sent them. Not every ring does.
According to other projects, a Gen 3 with firmware 3.7.2 stores neither a
respiratory rate nor stages, and stages were only seen from an older Gen 3
firmware. A Ring 5 stores blood oxygen in a form that this integration cannot
read yet.

### How often the ring has to be on its charger

Home Assistant reads the ring about once an hour while it is on its charger near
the adapter or proxy. Put it there every day or two: according to other
projects, a Ring 4 or Ring 5 remembers up to about three days, and a Gen 3 about
a week.

If the ring was not read to the end for three days, its values become unavailable
until it is, and a notice appears on the **Settings** page.

According to another project, a Ring 4 announces whether it is on its charger. A
ring that does not is read whenever it is heard.

### Graphs with the right times

All values arrive late. In the long-term statistics each one is filed under the
hour or the night in which it was measured, also those from before you set up
the ring, as far as it still remembers them.

To see them, add a **Statistics graph** card and search for the name of the
ring:

- By the hour: heart rate, heart rate variability, skin temperature, blood
  oxygen, respiratory rate.
- By the night: average and lowest sleeping heart rate, heart rate variability,
  skin temperature, blood oxygen, respiratory rate, time in bed, time asleep,
  deep, light and REM sleep, and awake in bed. Their names end in "per night".
  Choose **Day** as the period. Sleep start and sleep end are only shown as
  sensors.

Temperatures are in °C there, also if your Home Assistant uses °F. The history
of the sensors themselves only shows when a value was read.

The Oura app sets the clock of the ring when it connects. After its battery was
empty, the ring may not know the time until then. Home Assistant then goes by
the time of its own visits, and the graphs wait until two of them agree.

## What it does not do

- **No scores.** The Oura app works out Readiness, Sleep and Activity. The ring
  does not send them.
- **Not the app's numbers.** The app works out averages and sleep stages of its
  own. They can differ from what the ring has stored.
- **No steps and no calories.** The ring stores movement. How to turn that into
  steps is not known well enough to show a number.
- **No replacement for the app.** Setting up the ring, its updates and its
  settings stay with the app.
- **Nothing medical.** The values are not meant for diagnosis or treatment.

## Installation

### Marketplace or HACS

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ciaran-png&repository=ha-oura-ble&category=integration)

On Home Assistant 2026.11 and newer, with the built-in Marketplace:

1. Go to **Settings > Marketplace**, choose **Add from link** and enter
   `https://github.com/ciaran-png/ha-oura-ble`. Home Assistant asks you to
   connect a GitHub account for repositories outside the catalog.
2. Install **Oura Ring BLE**. If Home Assistant asks for a restart, restart it.

On Home Assistant 2026.10, with HACS:

1. In HACS, open the menu, choose **Custom repositories** and add
   `https://github.com/ciaran-png/ha-oura-ble` as an **Integration**.
2. Open **Oura Ring BLE**, choose **Download** and restart Home Assistant.

### Manual

Copy `custom_components/oura_ble` into the `custom_components` folder of your
Home Assistant configuration and restart Home Assistant.

## Setup

1. [Find the key](docs/key.md) of your ring.
2. Open the Oura app and let it sync. Then turn Bluetooth off on the phone. On
   an iPhone do this in **Settings**: the button in Control Center only pauses
   it.
3. Put the ring on its charger, close to the Bluetooth adapter or proxy.
4. In Home Assistant, go to **Settings > Devices & services**. The ring shows up
   under **Discovered**: choose **Add**. If it does not, choose **Add
   integration** and search for **Oura Ring BLE**.
5. Enter the key, and choose your ring. Home Assistant pairs with it and checks
   the key before it saves anything.
6. Leave the ring on its charger. The first read brings what the ring still has
   of the last days. Another project needed about 15 minutes for each night
   through an ESP32.
7. Turn Bluetooth on the phone back on.

<p align="center">
  <img src="docs/images/setup.png" alt="The step of the setup that asks for the key of the ring" width="480">
</p>

Rings of other people can show up under **Discovered** too. Each card says how
strong the signal is, and which adapter hears it: the closer to 0, the nearer.
Choose **Ignore** for those that are not yours.

A second ring of your own may not show up by itself. Choose **Add integration**
for it. Then give each ring a name on its device page, such as that of its
wearer: the graphs take it over at the next read.

There are no options. **Reconfigure** in the menu of the ring pairs it again,
after you moved the charger or changed the adapter, and takes a new key.

## Next to the Oura app

- Home Assistant reads for about five minutes at most, and then leaves the ring
  alone: for a minute if there is more to read, otherwise for an hour. If the
  ring does not answer, it waits for 15 minutes, then longer, up to four hours.
- As far as other projects know, reading removes nothing from the ring. One of
  them has [read the same night twice](https://github.com/skontzias1/oura-ring-local-home-assistant/blob/main/docs/lessons-learned.md#reading-the-data)
  from a Gen 3.
- If the app no longer finds the ring, see
  [what pairing means](docs/bluetooth.md#what-pairing-means), and please report
  it.
- If you reset the ring or set it up again, it gets a new key. Home Assistant
  then asks for the key, or says that the ring has to be paired again. In that
  case choose **Reconfigure** in the menu of the ring and enter the new key
  there.

For a Gen 3 that is to be used without the Oura app, look at
[oura-ring-local-home-assistant](https://github.com/skontzias1/oura-ring-local-home-assistant).

## What is sent to the ring

| Purpose | Bytes | When |
| --- | --- | --- |
| Ask for the firmware version and for the number that tells this ring from others | `08 03 00 00 00` | First, at every connection |
| Ask for a challenge | `2f 01 2b` | At every connection, if it is the right ring |
| Answer it, which proves that Home Assistant has the key | `2f 11 2d` and 16 bytes | Once at every connection |
| Ask for the battery | `0c 00` | At every reading. Again if records are late: when the answer comes, no more of them are on the way |
| Ask for stored records | `10 09`, where to start, how many, `ff ff ff ff` | At every reading, until all are read |

Nothing else can be sent: every request is compared with this list first. Home
Assistant does not set the ring's clock, change its settings, start
measurements or delete records.

Other projects also send `28 01 00` before they read. It has the ring work out
when you slept and record that night. This integration leaves it out, because it
only reads. So a night may appear only after the Oura app has connected to the
ring.

## Privacy

- The integration talks to the ring over Bluetooth and to nothing else.
- The key is kept in Home Assistant's own storage, like the passwords of other
  integrations. It is therefore also in your backups.
- Everybody who can open your Home Assistant can see the measurements. If
  somebody else wears the ring, ask them first.
- The diagnostics download contains neither the key nor the ring's address, and
  no measurements.

## Help

| What you see | What to do |
| --- | --- |
| The ring is not found | Put it on its charger next to the adapter or proxy, and turn Bluetooth off on the phone for a few minutes. A proxy needs `active: true` |
| The ring does not pair | See [If the ring does not pair](docs/bluetooth.md#if-the-ring-does-not-pair). Do not reset the ring |
| The ring does not accept the key | Use a backup that was made after the ring was last set up. If there are other Oura rings nearby, leave only yours on its charger |
| Values are old or unavailable | Look at **Last read**. The ring is read while it is on its charger, and only by the adapter that it is paired with. Its signal has to be -85 dBm or closer to 0. **Read now** also works off the charger and with a weaker signal, if the ring was heard in the last half minute |
| A value stays unknown | The figures of a night appear after a whole night has been read, and maybe only after the Oura app has connected to the ring ([why](#what-is-sent-to-the-ring)). If one never appears, your ring may not store it |

If that does not help, please open an
[issue](https://github.com/ciaran-png/ha-oura-ble/issues/new/choose):

1. Go to **Settings > Devices & services > Oura Ring BLE** and choose **Enable
   debug logging** in the menu.
2. Do what goes wrong, then turn debug logging off and download the log.
3. On the ring's device page, choose **Download diagnostics**.

The diagnostics are fit to be attached. The log can hold Bluetooth addresses and
measurements, so only copy the lines that matter. The key is in neither.

## Remove

Go to **Settings > Devices & services > Oura Ring BLE** and choose **Delete** in
the menu of the ring. The measurements stay in the long-term statistics. To
delete them too, go to **Settings > Tools > Statistics** and search for the name
of the ring.

## Development

This needs Python 3.14.2 or newer.

```
pip install -r requirements_test.txt
pytest
python dev/demo.py 8765
```

The last line starts a throwaway Home Assistant with two simulated rings on your
own computer. It uses no Bluetooth and leaves nothing behind. If the frontend of
Home Assistant is missing, it says which version to install.

## Credits

Other people worked out how the ring talks, and shared it. Thank you.

- [sbilling/cracked-oura](https://github.com/sbilling/cracked-oura) by Sawyer
  Billings (MIT). The code here that reads the ring's records began as a
  translation of its decoder.
- [Th0rgal/open_oura](https://github.com/Th0rgal/open_oura) by Thomas Marchand
  (MIT). The requests and the layout of the records, worked out on a Gen 3, a
  Ring 4 and a Ring 5.
- [danmazzella/open_health](https://github.com/danmazzella/open_health) (MIT),
  which builds on open_oura. How to notice that the ring's counter has started
  again, and that a ring may end a night at a short awakening.
- [skontzias1/oura-ring-local-home-assistant](https://github.com/skontzias1/oura-ring-local-home-assistant)
  (MIT). What it takes to read a Gen 3 through a Bluetooth proxy without losing
  anything.
- [stanica/open-oura](https://github.com/stanica/open-oura) by Robert S (MIT).
  Notes on the ring's clock and its temperature sensors.
- [TactlessAutist/oura-ring-ble](https://github.com/TactlessAutist/oura-ring-ble)
  (MIT). Showed that an iPhone backup holds the key.

## License

MIT, see [LICENSE](LICENSE). Copyright (c) 2026 Ciarán Trevino. The notices of
the projects whose work is included are in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Independent project, not affiliated with Oura Health. Oura is a trademark of
its owner and is used here only to say which rings this is made for.
