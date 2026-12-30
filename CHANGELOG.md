# Changelog

## 0.1.0

First release. It has not been tried with a real ring yet.

- Finds an Oura Ring by itself, asks for its key once, pairs with it, and saves nothing before the ring has accepted the key.
- Reads the ring about once an hour while it is on its charger: battery, heart rate, heart rate variability, skin temperature, blood oxygen, respiratory rate, and when you slept. Sleep stages, blood oxygen and respiratory rate appear only for rings that store them.
- Files every measurement under the hour or the night in which it was measured, in Home Assistant's long-term statistics.
- Sends five kinds of requests, all of them for reading. Everything else is refused before it is sent.
- Comes with a tool that finds the key of your own ring in a backup of your own iPhone.
