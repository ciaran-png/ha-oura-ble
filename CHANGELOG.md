# Changelog

## 0.1.2, 2026-12-31

- When Home Assistant cannot write to its storage folder, a ring can still be reloaded, disabled and removed without a restart. Home Assistant 2027.1 raises this error; earlier releases only log it.
- README: what a first try with one Oura Ring 4 showed. It was paired through an ESP32, with its own key, and its phone found it again afterwards. While Home Assistant had the ring, the Oura app could not connect. A whole reading has not been seen yet.
- The tests also pass on the beta of Home Assistant 2027.1.

## 0.1.1, 2026-12-29

Repairs found by trying to break the first release with a simulated ring. It has still not been tried with a real one.

- **Nights:** a short awakening no longer cuts a night in two, and a nap no longer takes the place of the night before it. A night or an hour that the ring has partly overwritten is not shown as if it were whole.
- **Reading:** a visit always ends, also if the ring stops answering halfway. Damaged or restarted counters, records that arrive out of turn and answers that come late no longer lose or block what is behind them.
- **Time:** nothing is written into the statistics while it is not certain when it was measured.
- **On charger** no longer flickers to unknown.
- **Setting up:** a ring that announces itself in a form that nobody has written down yet, maybe a Gen 3, is no longer turned away. If the signal is too weak for regular readings, the setup says so. With several rings around, each card shows the signal and the adapter. A ring that was reset takes over its new key when you set it up again, and the request for a new key goes away once the ring accepts it.
- The debug log says what happened during a visit, without the key, addresses or values.
- The key finder says when it had to skip a backup.
- The README says why a night may appear only after the Oura app has connected to the ring, how close the charger has to be, how often the ring has to be on its charger, and that its values become unavailable after three days without a reading.

## 0.1.0, 2026-12-29

First release. It has not been tried with a real ring yet.

- Finds an Oura Ring by itself, asks for its key once, pairs with it, and saves nothing before the ring has accepted the key.
- Reads the ring about once an hour while it is on its charger: battery, heart rate, heart rate variability, skin temperature, blood oxygen, respiratory rate, and when you slept. Sleep stages, blood oxygen and respiratory rate appear only for rings that store them.
- Files every measurement under the hour or the night in which it was measured, in Home Assistant's long-term statistics.
- Sends five kinds of requests, all of them for reading. Everything else is refused before it is sent.
- Comes with a tool that finds the key of your own ring in a backup of your own iPhone.
